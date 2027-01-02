"""Actual nonstream HTTP protocol decisions and bounded inline vision adapters."""
import asyncio
import base64
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from pydantic import BaseModel

from hive.assistant.gateway import AssistantGateway
from hive.provider import ModelProvider, ProviderError


class Answer(BaseModel):
    answer: str


@pytest.fixture
def wire():
    state = {"seen": [], "invalid": False, "incomplete": False}

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            state["seen"].append((self.path, dict(self.headers), body))
            text = "not json" if state["invalid"] else '{"answer":"真实回执"}'
            if self.path == "/v1/responses":
                result = {"status": "completed", "output": [{"type": "message", "content": [{"type": "output_text", "text": text}]}],
                    "usage": {"input_tokens": 11, "output_tokens": 4, "total_tokens": 15}}
            elif self.path == "/v1/messages":
                result = {"stop_reason": "end_turn", "content": [{"type": "text", "text": text}],
                    "usage": {"input_tokens": 11, "output_tokens": 4, "cache_read_input_tokens": 6}}
            else:
                result = {"choices": [{"message": {"content": text}, "finish_reason": "stop"}], "usage": {"total_tokens": 15}}
                if state.get("invalid_choice"):
                    result["choices"] = [[]]
            if state["incomplete"]:
                if self.path == "/v1/messages":
                    result["stop_reason"] = "max_tokens"
                elif self.path == "/v1/responses":
                    result["status"] = "incomplete"
                else:
                    result["choices"][0]["finish_reason"] = "length"
            raw = json.dumps(result).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def log_message(self, *_):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield "http://127.0.0.1:" + str(server.server_port) + "/v1", state
    server.shutdown()
    server.server_close()
    thread.join()


@pytest.mark.parametrize("format_name,resource,tokens", [("openai", "chat/completions", 15), ("openai-responses", "responses", 15), ("anthropic", "messages", 21)])
def test_nonstream_contract_and_headers_use_each_real_protocol(wire, format_name, resource, tokens):
    base, state = wire
    result = asyncio.run(ModelProvider().complete({"base_url": base + "/" + resource, "model": "selected-model", "api_format": format_name},
        "fixture-secret", "Return JSON", {"question": "hello"}, Answer))
    assert result.decision.answer == "真实回执" and result.tokens == tokens
    path, headers, payload = state["seen"][0]
    assert path == "/v1/" + resource and payload["model"] == "selected-model"
    if format_name == "anthropic":
        assert headers["x-api-key"] == "fixture-secret" and headers["anthropic-version"] == "2023-06-01"
        assert "Authorization" not in headers
        assert payload["output_config"]["format"]["schema"] == Answer.model_json_schema()
    else:
        assert headers["Authorization"] == "Bearer fixture-secret"
    if format_name == "openai-responses":
        assert payload["store"] is False and payload["text"]["format"]["type"] == "json_object"
    assert not any("reserv" in key or "budget" in key for key in payload)


@pytest.mark.parametrize("format_name", ["openai", "openai-responses", "anthropic"])
def test_invalid_contract_still_reports_billable_usage(wire, format_name):
    base, state = wire
    state["invalid"] = True
    with pytest.raises(ProviderError) as caught:
        asyncio.run(ModelProvider().complete({"base_url": base, "model": "m", "api_format": format_name}, "", "JSON", {}, Answer))
    assert caught.value.code == "decision_format"
    assert caught.value.billable_tokens == (21 if format_name == "anthropic" else 15)
    assert len(state["seen"]) == 1


@pytest.mark.parametrize("format_name", ["openai", "openai-responses", "anthropic"])
def test_incomplete_decision_retains_usage_without_repeating_request(wire, format_name):
    base, state = wire
    state["incomplete"] = True
    with pytest.raises(ProviderError) as caught:
        asyncio.run(ModelProvider().complete({"base_url": base, "model": "m", "api_format": format_name}, "", "JSON", {}, Answer))
    assert caught.value.billable_tokens == (21 if format_name == "anthropic" else 15)
    assert len(state["seen"]) == 1


def test_malformed_choice_shape_is_a_contract_failure_with_usage(wire):
    base, state = wire
    state["invalid_choice"] = True
    with pytest.raises(ProviderError) as caught:
        asyncio.run(ModelProvider().complete({"base_url": base, "model": "m"}, "", "JSON", {}, Answer))
    assert caught.value.code == "decision_format" and caught.value.billable_tokens == 15


PNG = base64.b64encode(b"\x89PNG\r\n\x1a\n" + b"fixture").decode()


@pytest.mark.parametrize("format_name", ["openai", "openai-responses", "anthropic"])
def test_inline_vision_is_translated_to_all_protocols(format_name):
    payload, _, _ = AssistantGateway._payload({"model": "vision", "api_format": format_name},
        [{"role": "user", "content": [{"type": "text", "text": "What is here?"},
            {"type": "image", "media_type": "image/png", "data": PNG, "detail": "low"}]}], [], "chat")
    if format_name == "openai":
        image = payload["messages"][0]["content"][1]
        assert image["image_url"]["url"] == "data:image/png;base64," + PNG
    elif format_name == "openai-responses":
        image = payload["input"][0]["content"][1]
        assert image["type"] == "input_image" and image["detail"] == "low"
    else:
        assert payload["messages"][0]["content"][1]["source"]["data"] == PNG


@pytest.mark.parametrize("block", [
    {"type": "image_url", "image_url": {"url": "https://untrusted.example/private"}},
    {"type": "image", "media_type": "image/png", "data": "not-base64"},
    {"type": "image", "media_type": "image/jpeg", "data": PNG},
    {"type": "image", "media_type": "image/svg+xml", "data": PNG},
    {"type": "image", "source": {"type": "url", "url": "http://127.0.0.1/private"}},
    {"type": "image", "media_type": "image/png", "data": "a" * 800000},
])
def test_untrusted_or_unbounded_images_fail_before_dispatch(block):
    with pytest.raises(ProviderError, match="modality"):
        AssistantGateway._payload({"model": "vision"}, [{"role": "user", "content": [block]}], [], "chat")


@pytest.mark.parametrize("format_name,field", [("openai", "reasoning_effort"), ("openai-responses", "reasoning"), ("anthropic", "output_config")])
def test_reasoning_effort_is_translated_explicitly(format_name, field):
    payload, _, _ = AssistantGateway._payload({"model": "m", "api_format": format_name, "reasoning_effort": "high"},
        [{"role": "user", "content": "hi"}], [], "chat")
    assert payload[field] == ("high" if field == "reasoning_effort" else {"effort": "high"})


def test_anthropic_rejects_untranslatable_reasoning():
    with pytest.raises(ProviderError, match="Anthropic"):
        AssistantGateway._payload({"model": "m", "api_format": "anthropic", "reasoning_effort": "xhigh"},
            [{"role": "user", "content": "hi"}], [], "chat")


def test_more_than_eight_fallback_refs_are_admitted_without_fixed_count(monkeypatch):
    class FakeStore:
        def get(self, kind, identifier, actor):
            if kind == "tasks":
                return {"id": "t", "status": "running", "provider_id": "p", "grant_id": None}
            return {"id": identifier, "enabled": True, "model": "m", "base_url": "https://local.invalid/v1", "version": 1, "api_key": ""}

    gateway = AssistantGateway(FakeStore(), type("Vault", (), {"open": lambda *a: ""})())
    calls = []

    async def reserve(actor, task, state, timeout):
        calls.append(state.provider_id)
        raise ProviderError("stop before HTTP", transient=True)

    monkeypatch.setattr(gateway, "_reserve", reserve)
    async def collect():
        async for _ in gateway.stream(None, {"id": "t", "provider_id": "p", "grant_id": None},
            {"id": "p", "fallbacks": [{"id": "p" + str(i)} for i in range(12)]}, [{"role": "user", "content": "hi"}]):
            pass
    with pytest.raises(ProviderError):
        asyncio.run(collect())
    assert len(calls) == 13
