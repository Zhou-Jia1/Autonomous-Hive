"""Streaming model protocols with current authority and durable usage accounting.

Only provider identifiers and protocol metadata are accepted from the caller. URLs,
models and encrypted credentials are always reloaded from the visible store record.
This module never executes tools or retains raw upstream responses.
"""

from __future__ import annotations

import asyncio
import codecs
import contextlib
import json
import math
import re
import time
import uuid
from dataclasses import dataclass, field
from urllib.parse import urlsplit, urlunsplit

import httpx
from jsonschema import Draft202012Validator
from jsonschema.exceptions import SchemaError, ValidationError
from referencing.exceptions import Unresolvable

from hive.provider import ProviderError, api_bases
from hive.store import AccessError, ConflictError

from .media_inputs import normalize_content, protocol_content

MAX_CONTEXT_BYTES = 1024 * 1024
MAX_LINE_BYTES = 128 * 1024
MAX_EVENT_BYTES = 256 * 1024
MAX_ARGUMENT_BYTES = 64 * 1024
MAX_OUTPUT_BYTES = 4 * 1024 * 1024
MAX_STREAM_BYTES = 16 * 1024 * 1024
MAX_EVENTS = 100_000
FORMATS = {"openai", "openai-responses", "anthropic"}


def _error(message, code, *, transient=False, status_code=None):
    return ProviderError(message, code=code, transient=transient, status_code=status_code)


def _json(value):
    return json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":"))


def _loads(value):
    def reject_constant(_):
        raise ValueError("Nonfinite JSON number")

    def unique_pairs(pairs):
        result = {}
        for key, item in pairs:
            if key in result:
                raise ValueError("Duplicate JSON key")
            result[key] = item
        return result

    return json.loads(value, parse_constant=reject_constant, object_pairs_hook=unique_pairs)


def _count(value):
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else None


@dataclass
class _Attempt:
    provider_id: str
    reservation_id: str
    input_bytes: int
    estimate: int
    scenario: str = "chat"
    reserved: bool = False
    sent: bool = False
    rejected: bool = False
    terminal: bool = False
    output_bytes: int = 0
    input_tokens: int | None = None
    output_tokens: int | None = None
    total_tokens: int | None = None
    usage_complete: bool = False
    finish_reason: str | None = None
    calls: dict = field(default_factory=dict)
    charged_tokens: int | None = None
    cache_tokens: dict = field(default_factory=dict)
    dispatch_state: str = "PREPARED"

    def usage(self, raw, *, anthropic=False, complete=False):
        if not isinstance(raw, dict):
            return
        incoming = _count(raw.get("input_tokens", raw.get("prompt_tokens")))
        outgoing = _count(raw.get("output_tokens", raw.get("completion_tokens")))
        if incoming is not None:
            # Anthropic's input_tokens excludes separately billed cache reads/writes.
            if anthropic:
                for key in ("cache_creation_input_tokens", "cache_read_input_tokens"):
                    if _count(raw.get(key)) is not None:
                        self.cache_tokens[key] = raw[key]
                incoming += sum(self.cache_tokens.values())
            self.input_tokens = incoming
        if outgoing is not None:
            self.output_tokens = outgoing
        total = _count(raw.get("total_tokens"))
        if total is not None:
            if self.input_tokens is not None and self.output_tokens is not None:
                total = max(total, self.input_tokens + self.output_tokens)
            self.total_tokens = total
        elif self.input_tokens is not None and self.output_tokens is not None:
            self.total_tokens = self.input_tokens + self.output_tokens
        if complete and self.total_tokens is not None and (total is not None or outgoing is not None):
            self.usage_complete = True

    def accounting(self):
        if self.usage_complete:
            return self.total_tokens, False, "reported"
        if not self.sent or self.rejected:
            return 0, False, "reported"
        if self.terminal:
            # UTF-8 byte counts deliberately overestimate when no tokenizer/usage exists.
            return max(self.input_bytes + self.output_bytes, self.total_tokens or 0), True, "estimated"
        return (
            max(self.estimate, self.input_bytes + self.output_bytes, self.total_tokens or 0),
            True,
            "unknown",
        )

    def add_output(self, text):
        if not isinstance(text, str):
            raise _error("Model stream contains invalid text", "stream_format")
        self.output_bytes += len(text.encode("utf-8"))
        if self.output_bytes > MAX_OUTPUT_BYTES:
            raise _error("Model output exceeds the stream limit", "stream_limit")

    def call(self, key, *, identifier=None, name=None, arguments=None, replace=False):
        if key not in self.calls:
            if len(self.calls) >= 128:
                raise _error("Model stream contains too many tool calls", "stream_limit")
            self.calls[key] = {"id": "", "name": "", "arguments": ""}
        call = self.calls[key]
        for field_name, value in (("id", identifier), ("name", name)):
            if value is not None:
                if not isinstance(value, str) or len(value) > 256:
                    raise _error("Model tool identifier is invalid", "tool_format")
                if value:
                    if call[field_name] and call[field_name] != value:
                        raise _error("Model changed a tool identifier", "tool_format")
                    call[field_name] = value
        if arguments is not None:
            if not isinstance(arguments, str):
                raise _error("Model tool arguments are invalid", "tool_format")
            if replace:
                if call["arguments"] and call["arguments"] != arguments:
                    raise _error("Model changed completed tool arguments", "tool_format")
                if not call["arguments"]:
                    self.add_output(arguments)
                call["arguments"] = arguments
            else:
                call["arguments"] += arguments
                self.add_output(arguments)
            if len(call["arguments"].encode("utf-8")) > MAX_ARGUMENT_BYTES:
                raise _error("Tool arguments exceed the stream limit", "stream_limit")
        return call


async def _sse(response):
    """Bound lines *before* decoding; aiter_lines alone can buffer an unbounded line."""
    decoder = codecs.getincrementaldecoder("utf-8")("strict")
    pending = ""
    data = []
    event = None
    event_bytes = 0
    stream_bytes = 0
    events = 0
    first_line = True
    skip_lf = False

    def line_value(line):
        nonlocal first_line, event, event_bytes
        if first_line:
            line = line.removeprefix("\ufeff")
            first_line = False
        if line.startswith(":"):
            return
        name, sep, value = line.partition(":")
        value = value.removeprefix(" ") if sep else ""
        if name == "data":
            data.append(value)
            event_bytes += len(value.encode("utf-8")) + 1
            if event_bytes > MAX_EVENT_BYTES:
                raise _error("Model event exceeds the stream limit", "stream_limit")
        elif name == "event":
            event = value

    try:
        async for chunk in response.aiter_bytes():
            stream_bytes += len(chunk)
            if stream_bytes > MAX_STREAM_BYTES:
                raise _error("Model stream exceeds the byte limit", "stream_limit")
            # Slice large transport chunks so even a malicious giant line is bounded.
            for offset in range(0, len(chunk), 4096):
                pending += decoder.decode(chunk[offset : offset + 4096])
                if skip_lf and pending:
                    pending = pending.removeprefix("\n")
                    skip_lf = False
                while True:
                    match = re.search(r"[\r\n]", pending)
                    if match is None:
                        break
                    end = match.start()
                    line = pending[:end]
                    carriage_return = pending[end] == "\r"
                    pending = pending[end + 1 :]
                    if carriage_return:
                        if pending:
                            pending = pending.removeprefix("\n")
                        else:
                            skip_lf = True
                    if len(line.encode("utf-8")) > MAX_LINE_BYTES:
                        raise _error("Model line exceeds the stream limit", "stream_limit")
                    if line:
                        line_value(line)
                    else:
                        if data:
                            events += 1
                            if events > MAX_EVENTS:
                                raise _error("Model stream contains too many events", "stream_limit")
                            yield event, "\n".join(data)
                        data, event, event_bytes = [], None, 0
                if len(pending.encode("utf-8")) > MAX_LINE_BYTES:
                    raise _error("Model line exceeds the stream limit", "stream_limit")
        pending += decoder.decode(b"", final=True)
        # SSE events require a blank line; an unfinished final event is not trusted.
        if pending or data:
            raise _error("Model stream ended inside an event", "stream_incomplete", transient=True)
    except UnicodeError:
        raise _error("Model stream is not valid UTF-8", "stream_format") from None


class AssistantGateway:
    def __init__(self, store, vault):
        self.store = store
        self.vault = vault

    def _admit(self, principal, task, provider_id, provider_version=None):
        """The same check is used before dispatch, during reads and before delivery."""
        current = self.store.get("tasks", task["id"], principal)
        if current.get("status") in {"paused", "cancelled", "failed", "completed"}:
            raise AccessError("Assistant task is no longer authorized to execute")
        for key in ("grant_id", "lease_epoch", "goal_version", "policy_version", "provider_id"):
            if current.get(key) != task.get(key):
                raise ConflictError("Assistant task execution context has changed")
        grant_id = current.get("grant_id")
        if grant_id:
            grant = self.store.get("grants", grant_id, principal)
            if grant.get("revoked") or (
                grant.get("expires_at") is not None and grant["expires_at"] <= time.time()
            ):
                raise AccessError("Assistant authorization grant is revoked or expired")
        provider = self.store.get("providers", provider_id, principal)
        if not provider.get("enabled", True):
            raise AccessError("Assistant model connection is disabled")
        if provider_version is not None and provider["version"] != provider_version:
            raise ConflictError("Assistant model connection has changed")
        return provider, current

    @staticmethod
    def _definitions(tools):
        if tools is None:
            return []
        if not isinstance(tools, list) or len(tools) > 128:
            raise _error("Assistant tool definitions are invalid", "tool_format")
        result = []
        names = set()
        for definition in tools:
            if not isinstance(definition, dict):
                raise _error("Assistant tool definition is invalid", "tool_format")
            function = definition.get("function", definition)
            if not isinstance(function, dict):
                raise _error("Assistant tool definition is invalid", "tool_format")
            name = function.get("name")
            schema = function.get("parameters", function.get("input_schema", {"type": "object"}))
            if not isinstance(name, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", name) or name in names:
                raise _error("Assistant tool name is invalid or duplicated", "tool_format")
            if not isinstance(schema, dict) or schema.get("type", "object") != "object":
                raise _error("Assistant tool requires an object schema", "tool_format")
            try:
                Draft202012Validator.check_schema(schema)
            except (SchemaError, RecursionError):
                raise _error("Assistant tool schema is invalid", "tool_format") from None
            pending = [schema]
            while pending:
                part = pending.pop()
                if isinstance(part, dict):
                    for keyword in ("$ref", "$dynamicRef", "$recursiveRef"):
                        reference = part.get(keyword)
                        if reference is not None and (
                            not isinstance(reference, str) or not reference.startswith("#")
                        ):
                            raise _error("Assistant tool schema references must be local", "tool_format")
                    if "$id" in part:
                        raise _error(
                            "Assistant tool schema cannot override its reference base", "tool_format"
                        )
                    pending.extend(part.values())
                elif isinstance(part, list):
                    pending.extend(part)
            names.add(name)
            result.append(
                {"name": name, "description": str(function.get("description", "")), "parameters": schema}
            )
        return result

    @staticmethod
    def _payload(provider, messages, tools, scenario):
        format_name = provider.get("api_format", "openai")
        if format_name not in FORMATS:
            raise _error("Assistant API format is unsupported", "capability_unsupported")
        capabilities = provider.get("capabilities", {})
        capabilities = capabilities if isinstance(capabilities, dict) else {}
        if capabilities.get("streaming", True) is False or (
            tools and capabilities.get("tools", True) is False
        ):
            raise _error(
                "Model connection does not support the requested capability", "capability_unsupported"
            )
        scenarios = capabilities.get("scenarios")
        if isinstance(scenarios, list) and scenario not in scenarios:
            raise _error("Model connection does not support this scenario", "capability_unsupported")
        if not isinstance(messages, list) or not messages or len(messages) > 256:
            raise _error("Assistant message context is invalid", "context_format")
        normalized = []
        for message in messages:
            if not isinstance(message, dict) or message.get("role") not in {
                "system",
                "developer",
                "user",
                "assistant",
                "tool",
            }:
                raise _error("Assistant message role is invalid", "context_format")
            try:
                content = normalize_content(message.get("content"), message["role"])
            except ValueError:
                raise _error("Assistant input modality is unsupported", "capability_unsupported") from None
            item = {"role": message["role"], "content": content}
            if message["role"] == "tool":
                if not isinstance(message.get("tool_call_id"), str):
                    raise _error("Tool result is missing its call identifier", "context_format")
                item["tool_call_id"] = message["tool_call_id"]
            if message.get("tool_calls"):
                if message["role"] != "assistant" or not isinstance(message["tool_calls"], list):
                    raise _error("Assistant tool history is invalid", "context_format")
                item["tool_calls"] = []
                for call in message["tool_calls"]:
                    if not isinstance(call, dict) or not isinstance(call.get("function"), dict):
                        raise _error("Assistant tool history is invalid", "context_format")
                    function = call["function"]
                    if not all(
                        isinstance(v, str)
                        for v in (call.get("id"), function.get("name"), function.get("arguments"))
                    ):
                        raise _error("Assistant tool history is invalid", "context_format")
                    try:
                        arguments = _loads(function["arguments"])
                    except (ValueError, RecursionError):
                        raise _error(
                            "Assistant tool history contains invalid JSON", "context_format"
                        ) from None
                    if not isinstance(arguments, dict):
                        raise _error("Assistant tool history requires object arguments", "context_format")
                    item["tool_calls"].append(
                        {
                            "id": call["id"],
                            "type": "function",
                            "function": {"name": function["name"], "arguments": function["arguments"]},
                        }
                    )
            normalized.append(item)
        if capabilities.get("vision", True) is False and any(
            isinstance(item["content"], list) for item in normalized
        ):
            raise _error("Model connection does not support image inputs", "capability_unsupported")
        maximum = provider.get("max_output_tokens", 4096)
        if isinstance(maximum, bool) or not isinstance(maximum, int) or not 1 <= maximum <= 65536:
            raise _error("Model output token limit is invalid", "provider_config")
        payload = {"model": provider.get("model"), "stream": True}
        if not isinstance(payload["model"], str) or not payload["model"]:
            raise _error("Model connection is missing its model", "provider_config")
        if format_name == "openai":
            parameter = provider.get("output_token_parameter", "max_tokens")
            if parameter not in {"max_tokens", "max_completion_tokens"}:
                raise _error("Model token parameter is invalid", "provider_config")
            payload.update(
                messages=[{**m, "content": protocol_content(m["content"], format_name)} for m in normalized],
                stream_options={"include_usage": True},
            )
            payload[parameter] = maximum
            if tools:
                payload["tools"] = [{"type": "function", "function": tool} for tool in tools]
        elif format_name == "openai-responses":
            inputs = []
            for message in normalized:
                if message["role"] == "tool":
                    inputs.append(
                        {
                            "type": "function_call_output",
                            "call_id": message["tool_call_id"],
                            "output": message["content"] or "",
                        }
                    )
                    continue
                if message["content"] is not None:
                    inputs.append(
                        {
                            "role": message["role"],
                            "content": protocol_content(message["content"], format_name),
                        }
                    )
                for call in message.get("tool_calls", []):
                    inputs.append({"type": "function_call", "call_id": call["id"], **call["function"]})
            payload.update(input=inputs, max_output_tokens=maximum, store=False)
            if tools:
                payload["tools"] = [{"type": "function", **tool} for tool in tools]
        else:
            system = []
            converted = []
            for message in normalized:
                if message["role"] in {"system", "developer"}:
                    system.append(message["content"] or "")
                    continue
                role = "user" if message["role"] == "tool" else message["role"]
                blocks = []
                if message["role"] == "tool":
                    blocks.append(
                        {
                            "type": "tool_result",
                            "tool_use_id": message["tool_call_id"],
                            "content": message["content"] or "",
                        }
                    )
                elif message["content"]:
                    if isinstance(message["content"], list):
                        blocks.extend(protocol_content(message["content"], format_name))
                    else:
                        blocks.append({"type": "text", "text": message["content"]})
                for call in message.get("tool_calls", []):
                    blocks.append(
                        {
                            "type": "tool_use",
                            "id": call["id"],
                            "name": call["function"]["name"],
                            "input": _loads(call["function"]["arguments"]),
                        }
                    )
                if blocks:
                    if converted and converted[-1]["role"] == role:
                        converted[-1]["content"].extend(blocks)
                    else:
                        converted.append({"role": role, "content": blocks})
            payload.update(messages=converted, max_tokens=maximum)
            if system:
                payload["system"] = "\n\n".join(system)
            if tools:
                payload["tools"] = [
                    {
                        "name": tool["name"],
                        "description": tool["description"],
                        "input_schema": tool["parameters"],
                    }
                    for tool in tools
                ]
        effort = provider.get("reasoning_effort")
        if effort is not None:
            if effort not in {"minimal", "low", "medium", "high", "xhigh"}:
                raise _error("Model reasoning effort is invalid", "provider_config")
            if format_name == "openai":
                payload["reasoning_effort"] = effort
            elif format_name == "openai-responses":
                payload["reasoning"] = {"effort": effort}
            elif effort in {"low", "medium", "high"}:
                payload["output_config"] = {"effort": effort}
            else:
                raise _error(
                    "Anthropic reasoning effort supports low, medium or high", "capability_unsupported"
                )
        return payload, format_name, maximum

    @staticmethod
    def _urls(provider, format_name):
        resource = {"openai": "chat/completions", "openai-responses": "responses", "anthropic": "messages"}[
            format_name
        ]
        base = provider.get("base_url")
        if not isinstance(base, str):
            raise _error("Model connection URL is invalid", "provider_config")
        try:
            parsed = urlsplit(base)
        except ValueError:
            raise _error("Model connection URL is invalid", "provider_config") from None
        path = parsed.path.rstrip("/")
        for suffix in ("/chat/completions", "/responses", "/messages"):
            if path.endswith(suffix):
                base = urlunsplit(
                    (parsed.scheme, parsed.netloc, path[: -len(suffix)], parsed.query, parsed.fragment)
                )
                break
        try:
            return [candidate + "/" + resource for candidate in api_bases(base)]
        except ValueError:
            raise _error("Model connection URL is invalid", "provider_config") from None

    async def _reserve(self, principal, task, state, timeout):
        operation = asyncio.create_task(asyncio.to_thread(self._prepare, principal, task, state, timeout))
        try:
            await asyncio.shield(operation)
        except asyncio.CancelledError:
            # A worker thread cannot be cancelled halfway through its durable commit.
            await operation
            raise

    def _prepare(self, principal, task, state, timeout):
        self.store.reserve_budget(
            principal,
            task["id"],
            task.get("grant_id"),
            state.reservation_id,
            state.estimate,
            time.time() + timeout + 120,
        )
        # Set this inside the durable worker, before metadata can fail or its await
        # can be cancelled, so the outer finally always reconciles the reservation.
        state.reserved = True
        self._record_dispatch(principal, state, "PREPARED")

    def _record_dispatch(self, principal, state, phase):
        """Durably identify an attempt before any HTTP side effect can occur."""
        from hive.identity import membership_guard

        with self.store._transaction() as connection:
            membership_guard(self.store, connection, principal.tenant_id)
            row = connection.execute(
                "SELECT * FROM documents WHERE kind='reservations' AND id=? AND tenant_id=?",
                (state.reservation_id, principal.tenant_id),
            ).fetchone()
            if row is None:
                raise AccessError("Model accounting reservation is unavailable")
            reservation = self.store._document(row)
            if not self.store._writable(reservation, principal):
                raise AccessError("Model accounting reservation is not owned by this principal")
            if reservation["status"] != "reserved" or reservation["lease_until"] <= time.time():
                raise ConflictError("Model accounting reservation is no longer live")
            self.store._update(
                connection,
                reservation,
                principal,
                {
                    "provider_id": state.provider_id,
                    "scenario": state.scenario,
                    "accounting_status": "unknown",
                    "estimated": True,
                    "dispatch_state": phase,
                    "request_sent": phase == "DISPATCHING",
                    "stream_completed": False,
                },
            )
        state.dispatch_state = phase

    async def _dispatch(self, principal, state):
        operation = asyncio.create_task(
            asyncio.to_thread(self._record_dispatch, principal, state, "DISPATCHING")
        )
        try:
            await asyncio.shield(operation)
        except asyncio.CancelledError:
            await operation
            raise

    async def _settle(self, principal, state):
        operation = asyncio.create_task(asyncio.to_thread(self._reconcile, principal, state))
        try:
            await asyncio.shield(operation)
        except asyncio.CancelledError:
            await operation
            raise

    def _reconcile(self, principal, state):
        """Store the final usage basis and debit in the same reconciliation commit."""
        actual, estimated, status = state.accounting()
        settled = self.store.settle_budget(
            principal,
            state.reservation_id,
            actual,
            receipt={
                "provider_id": state.provider_id,
                "scenario": state.scenario,
                "accounting_status": status,
                "estimated": estimated,
                "reported_input_tokens": state.input_tokens,
                "reported_output_tokens": state.output_tokens,
                "reported_total_tokens": state.total_tokens,
                "charged_tokens": actual,
                "request_sent": state.sent,
                "stream_completed": state.terminal,
                "dispatch_state": state.dispatch_state,
            },
        )
        state.charged_tokens = settled["actual_tokens"]

    async def _events(self, response, principal, task, provider, timeout):
        iterator = _sse(response).__aiter__()
        deadline = time.monotonic() + timeout
        pending = None
        try:
            while True:
                pending = asyncio.create_task(anext(iterator))
                while True:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        raise _error("Model stream exceeded its time limit", "timeout", transient=True)
                    ready, _ = await asyncio.wait({pending}, timeout=min(1, remaining))
                    if ready:
                        break
                    await asyncio.to_thread(self._admit, principal, task, provider["id"], provider["version"])
                try:
                    event = pending.result()
                except StopAsyncIteration:
                    break
                await asyncio.to_thread(self._admit, principal, task, provider["id"], provider["version"])
                yield event
        finally:
            if pending is not None and not pending.done():
                pending.cancel()
                with contextlib.suppress(BaseException):
                    await pending
            await iterator.aclose()

    @staticmethod
    def _decode(event_name, raw, format_name, state):
        if raw == "[DONE]":
            if format_name != "openai" or state.finish_reason is None:
                raise _error(
                    "Model stream completed without a finish reason", "stream_incomplete", transient=True
                )
            state.terminal = True
            return []
        try:
            data = _loads(raw)
        except (ValueError, RecursionError):
            raise _error("Model stream contains invalid JSON", "stream_format") from None
        if not isinstance(data, dict):
            raise _error("Model stream event must be an object", "stream_format")
        kind = data.get("type", event_name)
        if data.get("error") or kind in {"error", "response.failed"}:
            raise _error("Model service returned a streaming error", "upstream_error", transient=True)
        texts = []
        if format_name == "openai":
            choices = data.get("choices", [])
            if not isinstance(choices, list):
                raise _error("Model choices are invalid", "stream_format")
            for choice in choices:
                if not isinstance(choice, dict) or choice.get("index", 0) != 0:
                    continue
                delta = choice.get("delta", {})
                if not isinstance(delta, dict):
                    raise _error("Model delta is invalid", "stream_format")
                if delta.get("content"):
                    texts.append(delta["content"])
                if delta.get("refusal"):
                    texts.append(delta["refusal"])
                for call in delta.get("tool_calls", []):
                    if not isinstance(call, dict) or _count(call.get("index")) is None:
                        raise _error("Model tool delta is invalid", "tool_format")
                    function = call.get("function", {})
                    state.call(
                        call["index"],
                        identifier=call.get("id"),
                        name=function.get("name"),
                        arguments=function.get("arguments"),
                    )
                if choice.get("finish_reason") is not None:
                    reason = choice["finish_reason"]
                    if reason not in {"stop", "length", "tool_calls", "content_filter", "function_call"}:
                        raise _error("Model finish reason is invalid", "stream_format")
                    state.finish_reason = reason
            state.usage(data.get("usage"), complete=state.finish_reason is not None)
        elif format_name == "openai-responses":
            if kind in {"response.output_text.delta", "response.refusal.delta"}:
                texts.append(data.get("delta", ""))
            elif kind in {"response.output_item.added", "response.output_item.done"}:
                item = data.get("item", {})
                if item.get("type") == "function_call":
                    state.call(
                        item.get("id", data.get("output_index")),
                        identifier=item.get("call_id"),
                        name=item.get("name"),
                        arguments=item.get("arguments"),
                        replace=True,
                    )
            elif kind in {"response.function_call_arguments.delta", "response.function_call_arguments.done"}:
                state.call(
                    data.get("item_id", data.get("output_index")),
                    arguments=data.get("delta") if kind.endswith(".delta") else data.get("arguments"),
                    replace=kind.endswith(".done"),
                )
            elif kind in {"response.completed", "response.incomplete"}:
                response = data.get("response", {})
                state.usage(response.get("usage"), complete=True)
                state.finish_reason = (
                    "length" if kind == "response.incomplete" else ("tool_calls" if state.calls else "stop")
                )
                state.terminal = True
        else:
            if kind == "message_start":
                state.usage(data.get("message", {}).get("usage"), anthropic=True)
            elif kind == "content_block_start":
                block = data.get("content_block", {})
                if block.get("type") == "tool_use":
                    native_input = block.get("input")
                    if native_input is not None and not isinstance(native_input, dict):
                        raise _error("Model tool input must be an object", "tool_arguments")
                    arguments = _json(native_input) if native_input else ""
                    call = state.call(
                        data.get("index"),
                        identifier=block.get("id"),
                        name=block.get("name"),
                        arguments=arguments,
                    )
                    # Anthropic explicitly starts a no-argument tool with input={},
                    # then may replace that placeholder with partial_json deltas.
                    call["explicit_empty_input"] = native_input == {}
                elif block.get("type") == "text" and block.get("text"):
                    texts.append(block["text"])
            elif kind == "content_block_delta":
                delta = data.get("delta", {})
                if delta.get("type") == "text_delta":
                    texts.append(delta.get("text", ""))
                elif delta.get("type") == "input_json_delta":
                    state.call(data.get("index"), arguments=delta.get("partial_json", ""))
            elif kind == "message_delta":
                reason = data.get("delta", {}).get("stop_reason")
                if reason:
                    state.finish_reason = {
                        "end_turn": "stop",
                        "stop_sequence": "stop",
                        "tool_use": "tool_calls",
                        "max_tokens": "length",
                    }.get(reason, reason)
                state.usage(data.get("usage"), anthropic=True, complete=bool(reason))
            elif kind == "message_stop":
                if state.finish_reason is None:
                    raise _error("Model stream omitted its stop reason", "stream_incomplete", transient=True)
                state.terminal = True
        for text in texts:
            state.add_output(text)
        return [{"type": "text_delta", "text": text} for text in texts if text]

    @staticmethod
    def _tool_events(state, definitions):
        # A valid JSON prefix is still not an executable call when the model ran
        # out of tokens, was filtered, or otherwise stopped without handing off.
        if not state.terminal or state.finish_reason not in {"tool_calls", "function_call"}:
            return []
        schemas = {tool["name"]: tool["parameters"] for tool in definitions}
        events = []
        identifiers = set()
        for call in state.calls.values():
            if not call["id"] or call["id"] in identifiers or call["name"] not in schemas:
                raise _error("Model returned an unavailable or invalid tool call", "tool_format")
            try:
                raw_arguments = call["arguments"]
                if not raw_arguments and call.get("explicit_empty_input"):
                    raw_arguments = "{}"
                arguments = _loads(raw_arguments)
                if not isinstance(arguments, dict):
                    raise TypeError("Object required")
                Draft202012Validator(schemas[call["name"]]).validate(arguments)
            except (ValueError, TypeError, ValidationError, Unresolvable, RecursionError):
                raise _error(
                    "Model tool arguments do not satisfy the tool contract", "tool_arguments"
                ) from None
            identifiers.add(call["id"])
            events.append(
                {"type": "tool_call", "id": call["id"], "name": call["name"], "arguments": arguments}
            )
        return events

    async def _response_headers(self, client, request, principal, task, provider, deadline):
        """Poll authority while connect, upload and response-header reads are pending."""
        pending = asyncio.create_task(client.send(request, stream=True))
        delivered = False
        response = None
        try:
            while True:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise _error("Model response headers exceeded the time limit", "timeout", transient=True)
                ready, _ = await asyncio.wait({pending}, timeout=min(1, remaining))
                await asyncio.to_thread(self._admit, principal, task, provider["id"], provider["version"])
                if ready:
                    response = pending.result()
                    delivered = True
                    return response
        finally:
            if not delivered:
                if not pending.done():
                    pending.cancel()
                # An HTTP response can win the race with revocation/cancellation.
                # Retrieve and close that response as well as cancelling live I/O.
                with contextlib.suppress(BaseException):
                    response = await pending
                if response is not None:
                    await response.aclose()

    async def _request(self, principal, task, provider, payload, format_name, timeout, state):
        urls = self._urls(provider, format_name)
        key = self.vault.open(provider.get("api_key", ""))
        headers = {"Accept": "text/event-stream"}
        if format_name == "anthropic":
            headers.update({"x-api-key": key, "anthropic-version": "2023-06-01"})
        elif key:
            headers["Authorization"] = "Bearer " + key
        try:
            async with httpx.AsyncClient(timeout=timeout, follow_redirects=False, trust_env=False) as client:
                deadline = time.monotonic() + timeout
                for index, url in enumerate(urls):
                    await asyncio.to_thread(self._admit, principal, task, provider["id"], provider["version"])
                    await self._dispatch(principal, state)
                    await asyncio.to_thread(self._admit, principal, task, provider["id"], provider["version"])
                    state.sent, state.rejected = True, False
                    request = client.build_request("POST", url, json=payload, headers=headers)
                    response = await self._response_headers(
                        client, request, principal, task, provider, deadline
                    )
                    try:
                        if response.status_code in {404, 405} and index + 1 < len(urls):
                            state.rejected = True
                            continue
                        if response.status_code != 200:
                            status = response.status_code
                            state.rejected = 300 <= status < 500 and status != 408
                            raise _error(
                                f"Model service returned HTTP {status}",
                                "upstream_unavailable"
                                if status == 429 or status >= 500
                                else "request_rejected",
                                transient=status in {408, 429} or status >= 500,
                                status_code=status,
                            )
                        if "text/event-stream" not in response.headers.get("content-type", "").lower():
                            raise _error("Model service did not return an SSE stream", "stream_format")
                        events = self._events(
                            response, principal, task, provider, max(0, deadline - time.monotonic())
                        )
                        try:
                            async for event_name, raw in events:
                                try:
                                    decoded = self._decode(event_name, raw, format_name, state)
                                except (AttributeError, TypeError, KeyError, ValueError, RecursionError):
                                    raise _error(
                                        "Model stream event has an invalid shape", "stream_format"
                                    ) from None
                                for event in decoded:
                                    yield event
                                if state.terminal:
                                    break
                        finally:
                            await events.aclose()
                        if not state.terminal:
                            raise _error(
                                "Model stream ended before completion", "stream_incomplete", transient=True
                            )
                        return
                    finally:
                        await response.aclose()
        except httpx.HTTPError as exc:
            if isinstance(exc, (httpx.ConnectError, httpx.ConnectTimeout, httpx.UnsupportedProtocol)):
                state.rejected = True
            raise _error(
                "Model transport timed out"
                if isinstance(exc, httpx.TimeoutException)
                else "Model transport failed",
                "timeout" if isinstance(exc, httpx.TimeoutException) else
                "connect" if isinstance(exc, (httpx.ConnectError, httpx.UnsupportedProtocol)) else "transport",
                transient=True,
            ) from None

    async def stream(self, principal, task, provider, messages, tools=None, *, scenario="chat"):
        """Yield text immediately, complete tools, one usage receipt and terminal status.

        Failed attempts are always settled, including failures before a safe fallback.
        Unknown costs use the full conservative reservation, never a fabricated zero.
        Closing or cancelling this iterator closes the network and reconciles the bill.
        """
        if not isinstance(task, dict) or not isinstance(task.get("id"), str):
            raise _error("Assistant task is invalid", "context_format")
        if not isinstance(provider, dict) or not isinstance(provider.get("id"), str):
            raise _error("Assistant requires a stored model connection", "provider_config")
        if not isinstance(scenario, str) or len(scenario) > 100:
            raise _error("Assistant scenario is invalid", "context_format")
        try:
            if len(_json([messages, tools]).encode("utf-8")) > MAX_CONTEXT_BYTES:
                raise _error("Assistant context exceeds its byte limit", "context_limit")
        except (TypeError, ValueError, RecursionError):
            raise _error("Assistant context is not valid JSON", "context_format") from None
        definitions = self._definitions(tools)
        primary, _ = await asyncio.to_thread(self._admit, principal, task, provider["id"])
        # Core service may supply an assistant-specific protocol and already-resolved
        # fallback list. Only these metadata fields are overlaid, never URL/key/model.
        overlay = {
            key: provider[key] for key in ("api_format", "fallbacks", "reasoning_effort") if key in provider
        }
        primary = {**primary, **overlay}
        fallbacks = primary.get("fallbacks", [])
        try:
            fallback_bytes = len(_json(fallbacks).encode("utf-8"))
        except (ValueError, TypeError, RecursionError):
            raise _error("Assistant fallback configuration is invalid", "provider_config") from None
        if not isinstance(fallbacks, list) or fallback_bytes > MAX_CONTEXT_BYTES:
            raise _error("Assistant fallback configuration is invalid", "provider_config")
        candidates = [primary] + fallbacks
        seen = set()
        visible = False
        last_error = None
        for candidate in candidates:
            identifier = candidate.get("id") if isinstance(candidate, dict) else candidate
            if not isinstance(identifier, str) or identifier in seen:
                continue
            seen.add(identifier)
            configuration, current = await asyncio.to_thread(self._admit, principal, task, identifier)
            if isinstance(candidate, dict):
                configuration = {
                    **configuration,
                    **{key: candidate[key] for key in ("api_format", "reasoning_effort") if key in candidate},
                }
            payload, format_name, maximum = self._payload(configuration, messages, definitions, scenario)
            input_bytes = len(_json(payload).encode("utf-8"))
            if input_bytes > MAX_CONTEXT_BYTES:
                raise _error("Assistant context exceeds its byte limit", "context_limit")
            timeout = configuration.get("timeout_seconds", 120)
            if (
                isinstance(timeout, bool)
                or not isinstance(timeout, (int, float))
                or not math.isfinite(timeout)
                or not 0 < timeout <= 600
            ):
                raise _error("Model connection timeout is invalid", "provider_config")
            # URL validation and decryption precede the reservation and any dispatch.
            self._urls(configuration, format_name)
            self.vault.open(configuration.get("api_key", ""))
            state = _Attempt(identifier, uuid.uuid4().hex, input_bytes, input_bytes + maximum + 512, scenario)
            error = None
            try:
                await self._reserve(principal, current, state, timeout)
                request = self._request(principal, task, configuration, payload, format_name, timeout, state)
                try:
                    async for event in request:
                        # One SSE frame can contain multiple visible deltas. Each
                        # delivery is its own authority boundary after resumption.
                        await asyncio.to_thread(
                            self._admit, principal, task, identifier, configuration["version"]
                        )
                        visible = True
                        yield event
                finally:
                    await request.aclose()
                tool_events = self._tool_events(state, definitions)
                for event in tool_events:
                    await asyncio.to_thread(
                        self._admit, principal, task, identifier, configuration["version"]
                    )
                    visible = True
                    yield event
            except ProviderError as exc:
                error = exc
                last_error = exc
            finally:
                if state.reserved:
                    await self._settle(principal, state)
            actual, estimated, status = state.accounting()
            if error:
                error.billable_tokens = state.charged_tokens
                error.details = {
                    **error.details,
                    "provider_id": identifier,
                    "reservation_id": state.reservation_id,
                    "accounting_status": status,
                    "estimated": estimated,
                }
                if visible or not error.transient:
                    raise error
                continue
            await asyncio.to_thread(self._admit, principal, task, identifier, configuration["version"])
            yield {
                "type": "usage",
                "provider_id": identifier,
                "reservation_id": state.reservation_id,
                "input_tokens": state.input_tokens if not estimated else input_bytes,
                "output_tokens": state.output_tokens if not estimated else state.output_bytes,
                "total_tokens": actual,
                "charged_tokens": state.charged_tokens,
                "estimated": estimated,
                "accounting_status": status,
                "scenario": scenario,
            }
            await asyncio.to_thread(self._admit, principal, task, identifier, configuration["version"])
            yield {
                "type": "done",
                "finish_reason": state.finish_reason,
                "provider_id": identifier,
                "reservation_id": state.reservation_id,
            }
            return
        if last_error:
            raise last_error
        raise _error("No visible model connection is available", "provider_config")
