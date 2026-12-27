"""No external endpoints: verify compatibility and replay boundaries at HTTP dispatch."""

import asyncio
import json
import time
from email.utils import formatdate

import httpx
import pytest
from pydantic import BaseModel

from hive.provider import ModelProvider, ProviderError


class Reply(BaseModel):
    answer: str


CONFIG = {"base_url": "https://model.invalid", "model": "private/selected-version"}
CONTENT = '{"answer":"完成"}'


@pytest.fixture
def transport(monkeypatch):
    client = httpx.AsyncClient
    calls = []

    def install(response):
        async def handle(request):
            calls.append(request)
            if isinstance(response, httpx.Response):
                return response
            return await response(request)

        monkeypatch.setattr(
            httpx, "AsyncClient", lambda **options: client(transport=httpx.MockTransport(handle), **options)
        )
        return calls

    return install


def chat(content=CONTENT, **message):
    return {"choices": [{"message": {"content": content, **message}, "finish_reason": "stop"}]}


async def complete(**options):
    return await ModelProvider().complete({**CONFIG, **options}, "service-secret", "JSON", {}, Reply)


@pytest.mark.parametrize("status", [404, 405])
async def test_route_discovery_retains_selected_model_and_wire_parameters(transport, status):
    async def route(request):
        if request.url.path == "/chat/completions":
            return httpx.Response(status, json={"detail": "Not Found"})
        return httpx.Response(
            200,
            json={
                **chat([{"type": "text", "text": CONTENT[:4]}, {"type": "text", "text": CONTENT[4:]}]),
                "usage": {
                    "input_tokens": True,
                    "prompt_tokens": 20,
                    "completion_tokens": 10,
                    "total_tokens": 4,
                    "completion_tokens_details": {"reasoning_tokens": 8},
                },
            },
        )

    calls = transport(route)
    result = await complete(output_token_parameter="max_completion_tokens", reasoning_effort="medium")
    assert result.decision.answer == "完成" and result.tokens == 30
    assert result.resolved_base_url == CONFIG["base_url"] + "/v1"
    assert [request.url.path for request in calls] == ["/chat/completions", "/v1/chat/completions"]
    assert calls[0].content == calls[1].content
    data = json.loads(calls[0].content)
    assert data["model"] == CONFIG["model"] and data["reasoning_effort"] == "medium"
    assert data["max_completion_tokens"] == 4096 and "max_tokens" not in data


@pytest.mark.parametrize(
    "status,body,charge,transient",
    [
        (404, {"error": {"code": "model_not_found"}}, 0, False),
        (405, {"error": {"code": "refusal"}, "usage": {"total_tokens": 18}}, 18, False),
        (408, {}, None, True),
        (503, {}, None, True),
        (200, {"error": {"code": "invalid_request"}, **chat()}, None, False),
        (200, {"error": {"type": "rate_limit_error"}}, 0, True),
        (200, {"error": {"code": "rate_limit_exceeded"}, "usage": {"total_tokens": 6}}, 6, True),
        (429, {"usage": {"total_tokens": 23}}, 23, True),
    ],
)
async def test_explicit_error_or_unknown_submission_is_not_replayed(
    transport, status, body, charge, transient
):
    calls = transport(httpx.Response(status, headers={"Retry-After-Ms": "12500"}, json=body))
    with pytest.raises(ProviderError) as caught:
        await complete()
    error = caught.value
    assert error.code == ("upstream_unavailable" if transient else "request_rejected")
    assert error.transient is transient and error.status_code == status
    assert error.billable_tokens == charge and len(calls) == 1
    assert error.retry_after == (12.5 if transient else 0)


@pytest.mark.parametrize(
    "value,expected",
    [("0", 1), ("1.5", 1.5), ("99999", 3600), ("nan", 30), ("Infinity", 30), ("invalid date", 30)],
)
async def test_feedback_seconds_are_finite_and_bounded(transport, value, expected):
    transport(httpx.Response(429, headers={"Retry-After": value}, json={}))
    with pytest.raises(ProviderError) as caught:
        await complete()
    assert caught.value.retry_after == expected


async def test_http_date_takes_priority_over_millisecond_hint(transport, monkeypatch):
    epoch = 1800000000
    monkeypatch.setattr(time, "time", lambda: epoch)
    headers = {"Retry-After": formatdate(epoch + 146, usegmt=True), "Retry-After-Ms": "100"}
    transport(httpx.Response(429, headers=headers, json={}))
    with pytest.raises(ProviderError) as caught:
        await ModelProvider().list_models(CONFIG, "")
    assert caught.value.retry_after == 146


@pytest.mark.parametrize(
    "api_format,body",
    [
        ("openai", chat(refusal="private-refusal")),
        ("openai", chat(tool_calls=[{"id": "a"}])),
        ("openai", chat([{"type": "text", "text": CONTENT}, {"type": "refusal"}])),
        ("openai", chat(role="user")),
        ("openai", {"choices": chat()["choices"] * 2}),
        ("openai", chat('{"answer":"private-first","answer":"yes"}')),
        ("openai", chat('{"answer":"yes","extra":NaN}')),
        ("openai", chat('{"answer":"yes","extra":1e999}')),
        ("openai", chat('{"answer":{"key":"private-value"}}')),
        (
            "openai-responses",
            {
                "status": "completed",
                "output": [
                    {
                        "type": "message",
                        "status": "incomplete",
                        "content": [{"type": "output_text", "text": CONTENT}],
                    }
                ],
            },
        ),
        (
            "openai-responses",
            {
                "output": [
                    {
                        "type": "message",
                        "content": [{"type": "output_text", "text": CONTENT}, {"type": "refusal"}],
                    }
                ],
            },
        ),
        ("anthropic", {"content": [{"type": "text", "text": CONTENT}, {"type": "tool_use"}]}),
    ],
)
async def test_malformed_or_mixed_decisions_retain_usage_without_echo(transport, api_format, body):
    raw = {**body, "usage": {"input_tokens": 12, "output_tokens": 11}}
    calls = transport(httpx.Response(200, json=raw))
    with pytest.raises(ProviderError) as caught:
        await complete(api_format=api_format)
    error = caught.value
    assert error.code == "decision_format" and error.billable_tokens == 23 and not error.transient
    assert error.raw == raw and len(calls) == 1
    assert "private-" not in str(error) and "private-" not in repr(error.details)


@pytest.mark.parametrize("timeout", [True, 0, -1, "30", 601, float("nan"), float("inf")])
async def test_invalid_timeout_does_not_dispatch(transport, timeout):
    calls = transport(httpx.Response(200, json=chat()))
    with pytest.raises(ProviderError) as caught:
        await complete(timeout_seconds=timeout)
    assert caught.value.code == "provider_config" and caught.value.billable_tokens == 0 and not calls


async def test_slow_transport_has_one_deadline_across_route_correction(transport, monkeypatch):
    deadlines = []
    timeout = asyncio.timeout

    def track_timeout(delay):
        deadlines.append(delay)
        return timeout(delay)

    async def route(request):
        if request.url.path == "/chat/completions":
            return httpx.Response(404, json={})
        await asyncio.Event().wait()

    monkeypatch.setattr(asyncio, "timeout", track_timeout)
    calls = transport(route)
    with pytest.raises(ProviderError) as caught:
        await complete(timeout_seconds=0.1)
    assert deadlines == [0.1] and len(calls) == 2
    assert caught.value.code == "timeout" and caught.value.transient and caught.value.billable_tokens is None


async def test_network_interruption_after_dispatch_is_not_replayed(transport):
    async def disconnect(request):
        raise httpx.ReadError("disconnected", request=request)

    calls = transport(disconnect)
    with pytest.raises(ProviderError) as caught:
        await complete()
    assert len(calls) == 1 and caught.value.code == "transport" and caught.value.billable_tokens is None


async def test_external_cancellation_propagates_and_closes_dispatch(transport):
    started, closed = asyncio.Event(), asyncio.Event()

    async def wait(request):
        started.set()
        try:
            await asyncio.Event().wait()
        finally:
            closed.set()

    calls = transport(wait)
    task = asyncio.create_task(complete())
    await asyncio.wait_for(started.wait(), timeout=2)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert closed.is_set() and len(calls) == 1
