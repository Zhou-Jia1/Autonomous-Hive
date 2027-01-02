"""One conversational generation. Only a validated, argument-free delegation is routable."""

import asyncio
import json
from dataclasses import dataclass, field

import httpx

from hive.provider import ProviderError, api_bases
from hive.store import AccessError, ConflictError
from hive.assistant.task_protocols import result

DELEGATE = "ask_hive"
OBJECT = {"type": "object", "properties": {}, "additionalProperties": False}
HELP = (
    "Request the native hive for research, tools, parallel work, or independent verification. "
    "The hive receives the original user request. Never use for greetings or questions about capabilities."
)


def failure(code="invalid_reply", status=None):
    return ProviderError("The provider did not finish a valid reply.", code=code, status_code=status)


def _call(name, arguments):
    if name != DELEGATE or not isinstance(arguments, dict) or arguments:
        raise failure("invalid_delegation")


@dataclass
class Reply:
    text: str = ""
    delegate: bool = False
    raw: dict = field(default_factory=dict)
    request_id: str | None = None

    def metadata(self, body):
        for key in ("id", "model", "usage"):
            if body.get(key) is not None:
                self.raw[key] = body[key]

    def parse(self, body, provider, auto):
        self.metadata(body)
        fmt = provider.get("api_format", "openai")
        if auto and fmt == "openai":
            choices = body.get("choices", [])
            if len(choices) == 1 and choices[0].get("finish_reason") == "tool_calls":
                (call,) = choices[0]["message"]["tool_calls"]
                _call(call["function"]["name"], json.loads(call["function"]["arguments"]))
                self.delegate = True
                return
        if auto and fmt == "anthropic" and body.get("stop_reason") == "tool_use":
            (call,) = [x for x in body["content"] if x["type"] == "tool_use"]
            _call(call["name"], call["input"])
            self.delegate = True
            return
        if auto and fmt == "openai-responses" and body.get("status") == "completed":
            calls = [x for x in body["output"] if x["type"] == "function_call"]
            if calls:
                (call,) = calls
                if call.get("status", "completed") != "completed":
                    raise failure()
                _call(call["name"], json.loads(call["arguments"]))
                self.delegate = True
                return
        self.text, _ = result(body, provider)
        if not self.text.strip() or len(self.text) > 500_000:
            raise failure()


def payload(provider, messages, auto):
    maximum = provider["max_output_tokens"]
    fmt, effort = provider.get("api_format", "openai"), provider.get("reasoning_effort")
    data = {"model": provider["model"]}
    tool = {"name": DELEGATE, "description": HELP, "parameters": OBJECT}
    if fmt == "openai-responses":
        data.update(
            instructions=messages[0]["content"], input=messages[1:], store=False, max_output_tokens=maximum
        )
        if auto:
            data["tools"] = [{"type": "function", **tool}]
        if effort:
            data["reasoning"] = {"effort": effort}
        return "responses", data
    if fmt == "anthropic":
        data.update(system=messages[0]["content"], messages=messages[1:], max_tokens=maximum)
        if auto:
            data["tools"] = [{"name": DELEGATE, "description": HELP, "input_schema": OBJECT}]
        if effort:
            data["output_config"] = {"effort": effort}
        return "messages", data
    if fmt != "openai":
        raise failure("format")
    data.update(messages=messages, stream=True, stream_options={"include_usage": True})
    data[provider.get("output_token_parameter", "max_tokens")] = maximum
    if auto:
        data["tools"] = [{"type": "function", "function": tool}]
    if effort:
        data["reasoning_effort"] = effort
    return "chat/completions", data


async def _sse(response, reply, auto, publish):
    name, arguments, finish, size = "", "", None, 0
    async for line in response.aiter_lines():
        size += len(line)
        if size > 8_000_000:
            raise failure("too_long")
        if not line.startswith("data:"):
            continue
        value = line[5:].strip()
        if value == "[DONE]":
            break
        event = json.loads(value)
        if event.get("error"):
            raise failure("upstream")
        reply.metadata(event)
        for choice in event.get("choices", []):
            if choice.get("index", 0) != 0 or finish is not None:
                raise failure()
            delta = choice.get("delta") or {}
            piece = delta.get("content") or delta.get("refusal")
            if piece:
                if not isinstance(piece, str) or len(reply.text) + len(piece) > 500_000:
                    raise failure("too_long")
                reply.text += piece
                await publish(reply.text)
            for part in delta.get("tool_calls") or []:
                if not auto or part.get("index") != 0:
                    raise failure("invalid_delegation")
                fragment = part.get("function") or {}
                name += fragment.get("name") or ""
                arguments += fragment.get("arguments") or ""
                if len(arguments) > 1024 or len(name) > 128:
                    raise failure("invalid_delegation")
            finish = choice.get("finish_reason")
    if finish == "tool_calls" and auto:
        _call(name, json.loads(arguments))
        reply.delegate = True
    elif finish != "stop" or name or arguments or not reply.text.strip():
        raise failure("length" if finish == "length" else "interrupted")


async def generate(adapter, provider, key, messages, auto, publish, recheck):
    reply = Reply()
    try:
        resource, request = payload(provider, messages, auto)
        if resource != "chat/completions":
            response, _ = await adapter.request(provider, key, resource, request)
            reply.request_id = response.headers.get("x-request-id")
            reply.parse(response.json(), provider, auto)
            return reply
        headers = {"Accept": "text/event-stream", **({"Authorization": "Bearer " + key} if key else {})}
        bases = api_bases(provider["base_url"])
        timeout = provider.get("timeout_seconds", 120)
        async with (
            asyncio.timeout(timeout),
            httpx.AsyncClient(
                trust_env=False,
                follow_redirects=False,
                timeout=timeout,
            ) as client,
        ):
            for i, base in enumerate(bases):
                await recheck()
                async with client.stream(
                    "POST", base + "/" + resource, headers=headers, json=request
                ) as response:
                    if response.status_code in (404, 405) and i + 1 < len(bases):
                        continue
                    if response.status_code != 200:
                        raise failure("http", response.status_code)
                    reply.request_id = response.headers.get("x-request-id")
                    if "text/event-stream" in response.headers.get("content-type", "").lower():
                        await _sse(response, reply, auto, publish)
                    else:
                        body = bytearray()
                        async for block in response.aiter_bytes():
                            body.extend(block)
                            if len(body) > 4_000_000:
                                raise failure("too_long")
                        reply.parse(json.loads(body), provider, auto)
                    return reply
        raise failure()
    except (TimeoutError, httpx.TimeoutException):
        raise failure("timeout") from None
    except httpx.HTTPError:
        raise failure("transport") from None
    except (AccessError, ConflictError):
        raise
    except (ValueError, KeyError, IndexError, TypeError, AttributeError, RecursionError):
        raise failure() from None
