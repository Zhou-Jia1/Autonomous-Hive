"""Nonstream JSON decisions; accounting belongs exclusively to the Runtime caller."""

from __future__ import annotations

import json
import math

from hive.provider import ProviderError


class DecisionFormatError(ValueError):
    """Only static, non-provider-controlled reasons may enter error summaries."""


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise DecisionFormatError("Duplicate JSON key")
        result[key] = value
    return result


def _finite_number(text):
    value = float(text)
    if not math.isfinite(value):
        raise DecisionFormatError("Non-finite JSON number")
    return value


def validate_decision(content, contract):
    """Reject ambiguous decisions before the schema parser can discard duplicate keys."""
    data = json.loads(
        content, object_pairs_hook=_unique_object, parse_constant=_finite_number, parse_float=_finite_number
    )
    if not isinstance(data, dict):
        raise DecisionFormatError("Decision must be a JSON object")
    return contract.model_validate(data)


def payload(configuration, system, context, contract):
    name = configuration.get("api_format", "openai")
    text = json.dumps(context, ensure_ascii=False, allow_nan=False)
    maximum = configuration.get("max_output_tokens", 4096)
    if isinstance(maximum, bool) or not isinstance(maximum, int) or not 1 <= maximum <= 65536:
        raise ProviderError("Model output token limit is invalid", code="provider_config")
    base = {"model": configuration["model"]}
    effort = configuration.get("reasoning_effort")
    if effort is not None:
        if effort not in {"minimal", "low", "medium", "high", "xhigh"}:
            raise ProviderError("Model reasoning effort is invalid", code="provider_config")
        if name == "anthropic" and effort not in {"low", "medium", "high"}:
            raise ProviderError(
                "Anthropic reasoning effort supports low, medium or high", code="capability_unsupported"
            )
        if name == "openai":
            base["reasoning_effort"] = effort
        elif name == "openai-responses":
            base["reasoning"] = {"effort": effort}
    if name == "openai":
        parameter = configuration.get("output_token_parameter", "max_tokens")
        if parameter not in {"max_tokens", "max_completion_tokens"}:
            raise ProviderError("Model token parameter is invalid", code="provider_config")
        return "chat/completions", {
            **base,
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": text}],
            "response_format": {"type": "json_object"},
            parameter: maximum,
        }
    if name == "openai-responses":
        return "responses", {
            **base,
            "instructions": system,
            "input": text,
            "store": False,
            "text": {"format": {"type": "json_object"}},
            "max_output_tokens": maximum,
        }
    if name == "anthropic":
        return "messages", {
            **base,
            "system": system,
            "messages": [{"role": "user", "content": text}],
            "max_tokens": maximum,
            "output_config": {
                **({"effort": effort} if effort else {}),
                "format": {"type": "json_schema", "schema": contract.model_json_schema()},
            },
        }
    raise ProviderError("Model API format is unsupported", code="capability_unsupported")


def usage_tokens(raw, configuration):
    """Usage survives a truncated/refused/malformed decision's contract failure."""
    if not isinstance(raw, dict):
        return None
    name = configuration.get("api_format", "openai")
    usage = raw.get("usage") or {}
    usage = usage if isinstance(usage, dict) else {}

    def count(value):
        return value if type(value) is int and value >= 0 else None

    tokens = count(usage.get("total_tokens"))
    incoming = count(usage.get("input_tokens"))
    outgoing = count(usage.get("output_tokens"))
    if incoming is None:
        incoming = count(usage.get("prompt_tokens"))
    if outgoing is None:
        outgoing = count(usage.get("completion_tokens"))
    if name == "anthropic" and incoming is not None:
        incoming += sum(
            count(usage.get(key)) or 0 for key in ("cache_creation_input_tokens", "cache_read_input_tokens")
        )
    if incoming is not None and outgoing is not None:
        tokens = max(tokens or 0, incoming + outgoing)
    elif tokens is not None:
        tokens = max(tokens, incoming or 0, outgoing or 0)
    return tokens


def _text_blocks(blocks, *, types, metadata=()):
    if not isinstance(blocks, list):
        raise DecisionFormatError("Invalid content block list")
    chunks = []
    for block in blocks:
        if not isinstance(block, dict):
            raise DecisionFormatError("Invalid content block")
        kind = block.get("type")
        if kind in metadata:
            continue
        if kind == "refusal" or block.get("refusal"):
            raise DecisionFormatError("Model declined the decision")
        if kind not in types or not isinstance(block.get("text"), str):
            raise DecisionFormatError("Unexpected non-text content in decision")
        chunks.append(block["text"])
    return "".join(chunks)


def result(raw, configuration):
    """Return output text and validated reported usage; reject incomplete responses."""
    if not isinstance(raw, dict):
        raise DecisionFormatError("Model response must be an object")
    name = configuration.get("api_format", "openai")
    tokens = usage_tokens(raw, configuration)
    if name == "openai":
        choices = raw.get("choices")
        if not isinstance(choices, list) or len(choices) != 1 or not isinstance(choices[0], dict):
            raise DecisionFormatError("Expected exactly one model choice")
        choice = choices[0]
        if choice.get("finish_reason") not in (None, "stop"):
            raise DecisionFormatError("Model decision did not complete")
        message = choice.get("message")
        if not isinstance(message, dict) or message.get("role") not in (None, "assistant"):
            raise DecisionFormatError("Missing assistant decision")
        if message.get("refusal"):
            raise DecisionFormatError("Model declined the decision")
        if message.get("tool_calls") or message.get("function_call"):
            raise DecisionFormatError("Unexpected native tool call in decision")
        text = message.get("content")
        if isinstance(text, list):
            text = _text_blocks(text, types=("text", "output_text"))
    elif name == "openai-responses":
        if raw.get("status") not in (None, "completed") or raw.get("incomplete_details"):
            raise DecisionFormatError("Model response did not complete")
        output = raw.get("output")
        if not isinstance(output, list):
            raise DecisionFormatError("Missing model output")
        text = None
        for item in output:
            if not isinstance(item, dict) or item.get("status") not in (None, "completed"):
                raise DecisionFormatError("Incomplete model output")
            if item.get("type") == "reasoning":
                continue
            if (
                text is not None
                or item.get("type") != "message"
                or item.get("role") not in (None, "assistant")
                or item.get("refusal")
            ):
                raise DecisionFormatError("Expected one assistant decision")
            text = _text_blocks(item.get("content"), types=("output_text",))
    elif name == "anthropic":
        if raw.get("stop_reason") not in (None, "end_turn") or raw.get("role") not in (None, "assistant"):
            raise DecisionFormatError("Model decision did not complete")
        text = _text_blocks(raw.get("content"), types=("text",), metadata=("thinking", "redacted_thinking"))
    else:
        raise DecisionFormatError("Unsupported protocol")
    if not isinstance(text, str) or not text.strip():
        raise DecisionFormatError("Model returned no decision text")
    return text, tokens
