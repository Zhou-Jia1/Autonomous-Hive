"""Local httpx streams exercise protocol, authorization and durable model accounting."""

import asyncio
import importlib
import json
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest

from hive.auth import Auth, SecretVault
from hive.provider import ProviderError
from hive.store import AccessError, ConflictError, Store

try:
    gateway_module = importlib.import_module("hive.assistant.gateway")
except ModuleNotFoundError:
    gateway_module = None


class Wire(httpx.AsyncByteStream):
    def __init__(self, chunks, *, gate=None, failure=None):
        self.chunks = chunks
        self.gate = gate
        self.failure = failure
        self.closed = False
        self.tail_requested = False

    async def __aiter__(self):
        for index, chunk in enumerate(self.chunks):
            if index and self.gate:
                self.tail_requested = True
                await self.gate.wait()
            yield chunk
        if self.failure:
            raise self.failure

    async def aclose(self):
        self.closed = True


def sse(obj, event=None):
    return (
        (f"event: {event}\n" if event else "") + "data: " + json.dumps(obj, ensure_ascii=False) + "\n\n"
    ).encode()


def chat(text="你好", total=12):
    return [
        sse({"choices": [{"delta": {"content": text}, "finish_reason": None}]}),
        sse({"choices": [{"delta": {}, "finish_reason": "stop"}]}),
        sse(
            {
                "choices": [],
                "usage": {"prompt_tokens": 8, "completion_tokens": total - 8, "total_tokens": total},
            }
        ),
        b"data: [DONE]\n\n",
    ]


@pytest.fixture
def case(tmp_path):
    store = Store(tmp_path)
    auth = Auth(store)
    owner, _ = auth.register("gateway-owner@test.local", "gateway test password", "Owner")
    member, _ = auth.register(
        "gateway-member@test.local", "gateway test password", "Member", invite_token=auth.invite(owner)
    )
    vault = SecretVault(tmp_path)
    grant = store.create("grants", {"daily_tokens": None, "revoked": False, "tools": ["*"]}, member)
    provider = store.create(
        "providers",
        {
            "name": "Local only",
            "enabled": True,
            "model": "fixture-model",
            "api_key": vault.seal("fixture-secret"),
            "base_url": "http://127.0.0.1:9999/v1",
            "max_output_tokens": 128,
            "timeout_seconds": 5,
        },
        member,
    )
    task = store.create(
        "tasks",
        {
            "title": "Gateway test",
            "status": "running",
            "token_budget": None,
            "grant_id": grant["id"],
            "provider_id": provider["id"],
            "lease_epoch": 1,
        },
        member,
    )
    return SimpleNamespace(
        store=store,
        auth=auth,
        owner=owner,
        user=member,
        vault=vault,
        grant=grant,
        provider=provider,
        task=task,
        messages=[{"role": "user", "content": "你好"}],
    )


def gateway(c, monkeypatch, responses):
    assert gateway_module is not None, "Real streaming AssistantGateway has not been implemented"
    seen = []
    streams = []
    original = httpx.AsyncClient

    def handler(request):
        seen.append(request)
        response = responses[len(seen) - 1]
        status, stream = response if isinstance(response, tuple) else (200, response)
        streams.append(stream)
        return httpx.Response(
            status, stream=stream, headers={"content-type": "text/event-stream"}, request=request
        )

    monkeypatch.setattr(
        gateway_module.httpx,
        "AsyncClient",
        lambda **kwargs: original(transport=httpx.MockTransport(handler), **kwargs),
    )
    return gateway_module.AssistantGateway(c.store, c.vault), seen, streams


async def collect(g, c, **kwargs):
    return [event async for event in g.stream(c.user, c.task, c.provider, c.messages, **kwargs)]


def reservations(c):
    with c.store._connect() as connection:
        return [
            c.store._document(row)
            for row in connection.execute("SELECT * FROM documents WHERE kind='reservations'")
        ]


async def test_first_delta_arrives_before_completion_and_reported_usage_is_precise(case, monkeypatch):
    gate = asyncio.Event()
    wire = Wire(chat(), gate=gate)
    g, seen, _ = gateway(case, monkeypatch, [wire])
    stream = g.stream(case.user, case.task, case.provider, case.messages)
    first = await asyncio.wait_for(anext(stream), 1)
    assert first == {"type": "text_delta", "text": "你好"}
    assert not wire.tail_requested and not wire.closed
    assert case.store.get("tasks", case.task["id"], case.user)["tokens_reserved"] > 0
    gate.set()
    rest = [event async for event in stream]
    usage = next(e for e in rest if e["type"] == "usage")
    assert usage["input_tokens"] == 8 and usage["output_tokens"] == 4 and usage["total_tokens"] == 12
    assert usage["estimated"] is False and usage["accounting_status"] == "reported"
    assert rest[-1]["type"] == "done" and rest[-1]["finish_reason"] == "stop"
    assert usage["reservation_id"] == rest[-1]["reservation_id"]
    assert wire.closed and len(seen) == 1
    current = case.store.get("tasks", case.task["id"], case.user)
    grant = case.store.get("grants", case.grant["id"], case.user)
    assert current["tokens_used"] == grant["daily_used"] == 12
    assert current["tokens_reserved"] == grant["daily_reserved"] == 0
    assert current["token_budget"] is None and grant["daily_tokens"] is None


async def test_fragmented_utf8_multiline_sse_and_tool_arguments(case, monkeypatch):
    data = (
        b': heartbeat\r\n\r\ndata: {"choices": [\n'
        + b'data: {"delta": {"content": "'
        + "中".encode()
        + b'"}}]}\r\n\r\n'
    )
    data += sse(
        {
            "choices": [
                {
                    "delta": {
                        "tool_calls": [
                            {
                                "index": 0,
                                "id": "call-one",
                                "type": "function",
                                "function": {"name": "lookup", "arguments": '{"q":'},
                            }
                        ]
                    }
                }
            ]
        }
    )
    data += sse(
        {
            "choices": [
                {
                    "delta": {"tool_calls": [{"index": 0, "function": {"arguments": '"x"}'}}]},
                    "finish_reason": "tool_calls",
                }
            ]
        }
    )
    data += b"data: [DONE]\n\n"
    g, seen, _ = gateway(case, monkeypatch, [Wire([data[i : i + 3] for i in range(0, len(data), 3)])])
    events = await collect(
        g,
        case,
        tools=[{"type": "function", "function": {"name": "lookup", "parameters": {"type": "object"}}}],
    )
    assert events[0]["text"] == "中"
    assert next(e for e in events if e["type"] == "tool_call") == {
        "type": "tool_call",
        "id": "call-one",
        "name": "lookup",
        "arguments": {"q": "x"},
    }
    assert events[-1]["finish_reason"] == "tool_calls"
    payload = json.loads(seen[0].content)
    assert payload["stream"] is True and payload["stream_options"]["include_usage"] is True
    assert seen[0].headers["authorization"] == "Bearer fixture-secret"


@pytest.mark.parametrize("format", ["openai-responses", "anthropic"])
async def test_native_formats_convert_tools_history_and_usage(case, monkeypatch, format):
    case.provider = case.store.update("providers", case.provider["id"], case.user, {"api_format": format})
    case.messages = [
        {"role": "system", "content": "Be helpful"},
        {"role": "user", "content": "Look it up"},
        {
            "role": "assistant",
            "content": None,
            "tool_calls": [
                {"id": "old", "type": "function", "function": {"name": "lookup", "arguments": '{"q":"old"}'}}
            ],
        },
        {"role": "tool", "tool_call_id": "old", "content": "old result"},
    ]
    if format == "openai-responses":
        chunks = [
            sse({"type": "response.output_text.delta", "delta": "answer"}),
            sse(
                {
                    "type": "response.output_item.added",
                    "output_index": 1,
                    "item": {
                        "id": "item-1",
                        "type": "function_call",
                        "call_id": "new",
                        "name": "lookup",
                        "arguments": "",
                    },
                }
            ),
            sse(
                {
                    "type": "response.function_call_arguments.delta",
                    "item_id": "item-1",
                    "delta": '{"q":"new"}',
                }
            ),
            sse(
                {
                    "type": "response.output_item.done",
                    "output_index": 1,
                    "item": {
                        "id": "item-1",
                        "type": "function_call",
                        "call_id": "new",
                        "name": "lookup",
                        "arguments": '{"q":"new"}',
                    },
                }
            ),
            sse(
                {
                    "type": "response.completed",
                    "response": {
                        "status": "completed",
                        "usage": {"input_tokens": 10, "output_tokens": 5, "total_tokens": 15},
                    },
                }
            ),
        ]
    else:
        chunks = [
            sse(
                {
                    "type": "message_start",
                    "message": {
                        "usage": {
                            "input_tokens": 7,
                            "cache_creation_input_tokens": 2,
                            "cache_read_input_tokens": 1,
                            "output_tokens": 0,
                        }
                    },
                }
            ),
            sse(
                {"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": "answer"}}
            ),
            sse(
                {
                    "type": "content_block_start",
                    "index": 1,
                    "content_block": {"type": "tool_use", "id": "new", "name": "lookup", "input": {}},
                }
            ),
            sse(
                {
                    "type": "content_block_delta",
                    "index": 1,
                    "delta": {"type": "input_json_delta", "partial_json": '{"q":"new"}'},
                }
            ),
            sse({"type": "content_block_stop", "index": 1}),
            sse(
                {"type": "message_delta", "delta": {"stop_reason": "tool_use"}, "usage": {"output_tokens": 5}}
            ),
            sse({"type": "message_stop"}),
        ]
    g, seen, _ = gateway(case, monkeypatch, [Wire(chunks)])
    events = await collect(
        g, case, tools=[{"name": "lookup", "description": "Search", "input_schema": {"type": "object"}}]
    )
    assert events[0] == {"type": "text_delta", "text": "answer"}
    assert next(e for e in events if e["type"] == "tool_call")["arguments"] == {"q": "new"}
    usage = next(e for e in events if e["type"] == "usage")
    assert usage["total_tokens"] == 15 and usage["input_tokens"] == 10
    payload = json.loads(seen[0].content)
    assert seen[0].url.path == ("/v1/responses" if format == "openai-responses" else "/v1/messages")
    if format == "openai-responses":
        assert payload["tools"][0]["type"] == "function"
        assert any(item.get("type") == "function_call_output" for item in payload["input"])
    else:
        assert seen[0].headers["x-api-key"] == "fixture-secret"
        assert payload["system"] == "Be helpful"
        assert payload["messages"][-1]["content"][0]["type"] == "tool_result"


async def test_fallback_is_visible_stored_provider_and_each_attempt_is_settled(case, monkeypatch):
    fallback = case.store.create(
        "providers",
        {
            **{
                k: v
                for k, v in case.provider.items()
                if k
                not in {
                    "id",
                    "kind",
                    "tenant_id",
                    "owner_id",
                    "scope",
                    "task_id",
                    "version",
                    "created_at",
                    "updated_at",
                }
            },
            "name": "Fallback",
            "base_url": "http://127.0.0.1:9998/v1",
        },
        case.user,
    )
    case.provider = case.store.update(
        "providers", case.provider["id"], case.user, {"fallbacks": [fallback["id"]]}
    )
    g, seen, _ = gateway(
        case, monkeypatch, [(429, Wire([b"secret upstream error fixture-secret"])), Wire(chat())]
    )
    events = await collect(g, case)
    assert len(seen) == 2 and seen[1].url.port == 9998
    assert events[-1]["provider_id"] == fallback["id"]
    rows = reservations(case)
    assert len(rows) == 2 and all(row["status"] == "settled" for row in rows)
    assert sorted(row["actual_tokens"] for row in rows) == [0, 12]


async def test_failure_after_visible_delta_never_replays_on_fallback(case, monkeypatch):
    case.provider = case.store.update(
        "providers", case.provider["id"], case.user, {"fallbacks": [case.provider["id"]]}
    )
    g, seen, streams = gateway(
        case,
        monkeypatch,
        [Wire([chat()[0]], failure=httpx.ReadError("fixture-secret")), Wire(chat("duplicate"))],
    )
    stream = g.stream(case.user, case.task, case.provider, case.messages)
    assert (await anext(stream))["text"] == "你好"
    with pytest.raises(ProviderError) as raised:
        await anext(stream)
    assert "fixture-secret" not in str(raised.value) and len(seen) == 1 and streams[0].closed
    assert reservations(case)[0]["actual_tokens"] > 0


@pytest.mark.parametrize("mutation", ["grant", "suspend", "task", "provider"])
async def test_current_authority_is_rechecked_midstream_and_accounting_survives(case, monkeypatch, mutation):
    g, seen, streams = gateway(case, monkeypatch, [Wire(chat())])
    stream = g.stream(case.user, case.task, case.provider, case.messages)
    assert (await anext(stream))["type"] == "text_delta"
    if mutation == "grant":
        case.store.update("grants", case.grant["id"], case.user, {"revoked": True})
    elif mutation == "suspend":
        case.auth.set_member_status(
            case.owner,
            case.user.user_id,
            {"version": 0, "enabled": False, "reason": "Streaming revocation test"},
        )
    elif mutation == "task":
        case.store.update("tasks", case.task["id"], case.user, {"status": "cancelled"})
    else:
        case.store.update("providers", case.provider["id"], case.user, {"enabled": False})
    with pytest.raises((AccessError, ConflictError)):
        await anext(stream)
    assert len(seen) == 1 and streams[0].closed
    assert reservations(case)[0]["status"] == "settled"


async def test_cancellation_closes_network_and_settles_unknown_charge(case, monkeypatch):
    gate = asyncio.Event()
    wire = Wire(chat(), gate=gate)
    g, _, _ = gateway(case, monkeypatch, [wire])
    stream = g.stream(case.user, case.task, case.provider, case.messages)
    await anext(stream)
    pending = asyncio.create_task(anext(stream))
    await asyncio.sleep(0.02)
    pending.cancel()
    with pytest.raises(asyncio.CancelledError):
        await pending
    assert wire.closed
    row = reservations(case)[0]
    assert row["status"] == "settled" and row["actual_tokens"] >= row["amount"]
    assert case.store.get("tasks", case.task["id"], case.user)["tokens_reserved"] == 0


async def test_aclose_after_delta_releases_reservation(case, monkeypatch):
    g, _, streams = gateway(case, monkeypatch, [Wire(chat())])
    stream = g.stream(case.user, case.task, case.provider, case.messages)
    await anext(stream)
    await stream.aclose()
    assert streams[0].closed and reservations(case)[0]["status"] == "settled"


async def test_revoked_grant_blocks_network_and_reservation(case, monkeypatch):
    g, seen, _ = gateway(case, monkeypatch, [])
    case.store.update("grants", case.grant["id"], case.user, {"revoked": True})
    with pytest.raises(AccessError):
        await collect(g, case)
    assert not seen and not reservations(case)


async def test_explicit_budget_is_enforced_before_http(case, monkeypatch):
    g, seen, _ = gateway(case, monkeypatch, [])
    case.store.update("tasks", case.task["id"], case.user, {"token_budget": 1})
    with pytest.raises(ConflictError, match="budget"):
        await collect(g, case)
    assert not seen and not reservations(case)


async def test_untrusted_provider_fields_cannot_change_url_or_key(case, monkeypatch):
    g, seen, _ = gateway(case, monkeypatch, [Wire(chat())])
    case.provider = {
        **case.provider,
        "base_url": "https://untrusted.example",
        "api_key": case.vault.seal("wrong"),
        "fallbacks": ["https://untrusted.example"],
    }
    await collect(g, case)
    assert seen[0].url.host == "127.0.0.1" and seen[0].headers["authorization"] == "Bearer fixture-secret"


@pytest.mark.parametrize("bad_arguments", ["[1,2]", "{broken", '{"q":NaN}'])
async def test_tool_arguments_must_be_strict_json_object(case, monkeypatch, bad_arguments):
    chunks = [
        sse(
            {
                "choices": [
                    {
                        "delta": {
                            "tool_calls": [
                                {
                                    "index": 0,
                                    "id": "bad",
                                    "function": {"name": "lookup", "arguments": bad_arguments},
                                }
                            ]
                        },
                        "finish_reason": "tool_calls",
                    }
                ]
            }
        ),
        b"data: [DONE]\n\n",
    ]
    g, _, _ = gateway(case, monkeypatch, [Wire(chunks)])
    with pytest.raises(ProviderError):
        await collect(g, case, tools=[{"name": "lookup", "parameters": {"type": "object"}}])
    assert reservations(case)[0]["status"] == "settled"


async def test_incomplete_stream_never_claims_success_or_zero_cost(case, monkeypatch):
    g, _, _ = gateway(case, monkeypatch, [Wire([chat()[0]])])
    stream = g.stream(case.user, case.task, case.provider, case.messages)
    await anext(stream)
    with pytest.raises(ProviderError) as raised:
        await anext(stream)
    assert raised.value.code == "stream_incomplete"
    assert reservations(case)[0]["actual_tokens"] > 0


async def test_line_and_context_limits_reject_unbounded_data(case, monkeypatch):
    g, seen, _ = gateway(case, monkeypatch, [Wire([b"data: " + b"x" * (300 * 1024)])])
    with pytest.raises(ProviderError) as raised:
        await collect(g, case)
    assert raised.value.code == "stream_limit"
    assert reservations(case)[0]["status"] == "settled"
    case.messages = [{"role": "user", "content": "x" * (2 * 1024 * 1024)}]
    with pytest.raises(ProviderError) as raised:
        await collect(g, case)
    assert raised.value.code == "context_limit" and len(seen) == 1


async def test_capabilities_and_unknown_tool_names_are_not_silently_accepted(case, monkeypatch):
    case.provider = case.store.update(
        "providers", case.provider["id"], case.user, {"capabilities": {"tools": False}}
    )
    g, seen, _ = gateway(case, monkeypatch, [])
    with pytest.raises(ProviderError) as raised:
        await collect(g, case, tools=[{"name": "lookup", "parameters": {"type": "object"}}])
    assert raised.value.code == "capability_unsupported" and not seen


async def test_provider_rotation_between_reservation_and_dispatch_fences_request(case, monkeypatch):
    g, seen, _ = gateway(case, monkeypatch, [Wire(chat())])
    reserve = case.store.reserve_budget

    def rotate(*args, **kwargs):
        result = reserve(*args, **kwargs)
        case.store.update(
            "providers", case.provider["id"], case.user, {"api_key": case.vault.seal("rotated")}
        )
        return result

    monkeypatch.setattr(case.store, "reserve_budget", rotate)
    with pytest.raises(ConflictError, match="connection"):
        await collect(g, case)
    assert not seen and reservations(case)[0]["actual_tokens"] == 0


async def test_cr_only_sse_terminators_are_supported(case, monkeypatch):
    g, _, _ = gateway(case, monkeypatch, [Wire([chunk.replace(b"\n", b"\r") for chunk in chat()])])
    events = await collect(g, case)
    assert events[-1]["type"] == "done"


async def test_unknown_cost_classification_survives_cancel_in_ledger(case, monkeypatch):
    g, _, _ = gateway(case, monkeypatch, [Wire(chat())])
    stream = g.stream(case.user, case.task, case.provider, case.messages)
    await anext(stream)
    await stream.aclose()
    row = reservations(case)[0]
    assert row["accounting_status"] == "unknown" and row["estimated"] is True
    assert row["provider_id"] == case.provider["id"] and row["scenario"] == "chat"


async def test_remote_schema_references_cannot_trigger_network_fetches(case, monkeypatch):
    g, seen, _ = gateway(case, monkeypatch, [])
    with pytest.raises(ProviderError) as raised:
        await collect(
            g,
            case,
            tools=[
                {
                    "name": "lookup",
                    "parameters": {
                        "type": "object",
                        "properties": {"q": {"$ref": "http://127.0.0.1:9997/schema"}},
                    },
                }
            ],
        )
    assert raised.value.code == "tool_format" and not seen


async def test_success_without_usage_honestly_marks_conservative_estimate(case, monkeypatch):
    g, _, _ = gateway(case, monkeypatch, [Wire([chat()[0], chat()[1], chat()[3]])])
    events = await collect(g, case)
    usage = next(e for e in events if e["type"] == "usage")
    assert usage["accounting_status"] == "estimated" and usage["estimated"] is True
    assert usage["total_tokens"] > 0 and usage["total_tokens"] == reservations(case)[0]["actual_tokens"]


async def test_silent_stream_is_closed_after_grant_revocation(case, monkeypatch):
    gate = asyncio.Event()
    g, _, streams = gateway(case, monkeypatch, [Wire(chat(), gate=gate)])
    stream = g.stream(case.user, case.task, case.provider, case.messages)
    await anext(stream)
    pending = asyncio.create_task(anext(stream))
    await asyncio.sleep(0.02)
    case.store.update("grants", case.grant["id"], case.user, {"revoked": True})
    with pytest.raises(AccessError):
        await asyncio.wait_for(pending, 3)
    assert streams[0].closed and reservations(case)[0]["status"] == "settled"


async def test_private_fallback_is_rejected_before_its_network_request(case, monkeypatch):
    fallback = case.store.create(
        "providers",
        {"model": "private", "api_key": case.vault.seal("private"), "base_url": "http://127.0.0.1:9997/v1"},
        case.owner,
    )
    case.provider = {**case.provider, "fallbacks": [{**fallback, "base_url": "https://untrusted.example"}]}
    g, seen, _ = gateway(case, monkeypatch, [(429, Wire([b"error"]))])
    with pytest.raises(AccessError):
        await collect(g, case)
    assert len(seen) == 1 and reservations(case)[0]["status"] == "settled"


async def test_503_failure_before_output_has_nonzero_uncertain_accounting(case, monkeypatch):
    g, _, _ = gateway(case, monkeypatch, [(503, Wire([b"fixture-secret"]))])
    with pytest.raises(ProviderError) as raised:
        await collect(g, case)
    row = reservations(case)[0]
    assert raised.value.billable_tokens == row["actual_tokens"] > 0
    assert raised.value.details["accounting_status"] == "unknown"
    assert "fixture-secret" not in str(raised.value) and not hasattr(raised.value, "raw")


@pytest.mark.parametrize(
    "payload",
    [
        {"choices": [{"delta": {"tool_calls": [{"index": 0, "function": None}]}}]},
        {"type": "response.output_item.added", "item": None},
    ],
)
async def test_malformed_upstream_shapes_raise_safe_provider_error(case, monkeypatch, payload):
    if payload.get("type"):
        case.provider = case.store.update(
            "providers", case.provider["id"], case.user, {"api_format": "openai-responses"}
        )
    g, _, _ = gateway(case, monkeypatch, [Wire([sse(payload)])])
    with pytest.raises(ProviderError) as raised:
        await collect(g, case)
    assert raised.value.code == "stream_format"
    assert reservations(case)[0]["status"] == "settled"


async def test_responses_complete_tool_arguments_count_in_missing_usage_estimate(case, monkeypatch):
    case.provider = case.store.update(
        "providers", case.provider["id"], case.user, {"api_format": "openai-responses"}
    )
    arguments = '{"q":"complete"}'
    chunks = [
        sse(
            {
                "type": "response.output_item.done",
                "output_index": 0,
                "item": {
                    "type": "function_call",
                    "id": "item",
                    "call_id": "complete",
                    "name": "lookup",
                    "arguments": arguments,
                },
            }
        ),
        sse({"type": "response.completed", "response": {"status": "completed"}}),
    ]
    g, _, _ = gateway(case, monkeypatch, [Wire(chunks)])
    events = await collect(g, case, tools=[{"name": "lookup", "parameters": {"type": "object"}}])
    usage = next(event for event in events if event["type"] == "usage")
    assert usage["output_tokens"] == len(arguments.encode())


async def test_actual_loopback_http_stream_delivers_before_server_finishes(case):
    assert gateway_module is not None
    gate = asyncio.Event()
    finished = asyncio.Event()
    received = []

    async def serve(reader, writer):
        try:
            headers = (await reader.readuntil(b"\r\n\r\n")).decode()
            length = next(
                int(line.partition(":")[2])
                for line in headers.splitlines()
                if line.lower().startswith("content-length:")
            )
            received.append(json.loads(await reader.readexactly(length)))
            writer.write(
                b"HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\nTransfer-Encoding: chunked\r\nConnection: close\r\n\r\n"
            )
            chunks = chat()
            writer.write(f"{len(chunks[0]):x}\r\n".encode() + chunks[0] + b"\r\n")
            await writer.drain()
            await gate.wait()
            for chunk in chunks[1:]:
                writer.write(f"{len(chunk):x}\r\n".encode() + chunk + b"\r\n")
            writer.write(b"0\r\n\r\n")
            await writer.drain()
        finally:
            writer.close()
            await writer.wait_closed()
            finished.set()

    server = await asyncio.start_server(serve, "127.0.0.1", 0)
    try:
        port = server.sockets[0].getsockname()[1]
        case.provider = case.store.update(
            "providers", case.provider["id"], case.user, {"base_url": f"http://127.0.0.1:{port}/v1"}
        )
        stream = gateway_module.AssistantGateway(case.store, case.vault).stream(
            case.user, case.task, case.provider, case.messages
        )
        first = await asyncio.wait_for(anext(stream), 3)
        assert first["text"] == "你好" and not finished.is_set()
        gate.set()
        events = [event async for event in stream]
        assert events[-1]["type"] == "done" and received[0]["stream"] is True
        await asyncio.wait_for(finished.wait(), 3)
    finally:
        gate.set()
        server.close()
        await server.wait_closed()


async def test_malformed_provider_url_is_safe_configuration_error(case, monkeypatch):
    case.provider = case.store.update(
        "providers", case.provider["id"], case.user, {"base_url": "http://[malformed"}
    )
    g, seen, _ = gateway(case, monkeypatch, [])
    with pytest.raises(ProviderError) as raised:
        await collect(g, case)
    assert raised.value.code == "provider_config" and not seen


@pytest.mark.parametrize("api_format", ["openai", "openai-responses", "anthropic"])
@pytest.mark.parametrize("arguments", ["{}", "", '{"q":'])
async def test_truncated_terminals_never_emit_executable_tool_calls(case, monkeypatch, api_format, arguments):
    case.provider = case.store.update("providers", case.provider["id"], case.user, {"api_format": api_format})
    if api_format == "openai":
        chunks = [
            sse(
                {
                    "choices": [
                        {
                            "delta": {
                                "tool_calls": [
                                    {
                                        "index": 0,
                                        "id": "truncated",
                                        "function": {"name": "lookup", "arguments": arguments},
                                    }
                                ]
                            },
                            "finish_reason": "length",
                        }
                    ]
                }
            ),
            b"data: [DONE]\n\n",
        ]
    elif api_format == "openai-responses":
        chunks = [
            sse(
                {
                    "type": "response.output_item.added",
                    "output_index": 0,
                    "item": {
                        "type": "function_call",
                        "id": "item",
                        "call_id": "truncated",
                        "name": "lookup",
                        "arguments": arguments,
                    },
                }
            ),
            sse(
                {
                    "type": "response.incomplete",
                    "response": {
                        "status": "incomplete",
                        "incomplete_details": {"reason": "max_output_tokens"},
                    },
                }
            ),
        ]
    else:
        chunks = [
            sse(
                {
                    "type": "content_block_start",
                    "index": 0,
                    "content_block": {"type": "tool_use", "id": "truncated", "name": "lookup", "input": {}},
                }
            )
        ]
        if arguments:
            chunks.append(
                sse(
                    {
                        "type": "content_block_delta",
                        "index": 0,
                        "delta": {"type": "input_json_delta", "partial_json": arguments},
                    }
                )
            )
        chunks.extend(
            [
                sse(
                    {
                        "type": "message_delta",
                        "delta": {"stop_reason": "max_tokens"},
                        "usage": {"output_tokens": 4},
                    }
                ),
                sse({"type": "message_stop"}),
            ]
        )
    g, _, _ = gateway(case, monkeypatch, [Wire(chunks)])
    events = await collect(g, case, tools=[{"name": "lookup", "parameters": {"type": "object"}}])
    assert not any(event["type"] == "tool_call" for event in events)
    assert events[-1]["finish_reason"] == "length"
    assert reservations(case)[0]["status"] == "settled"


async def test_tool_calls_without_argument_document_are_rejected(case, monkeypatch):
    chunks = [
        sse(
            {
                "choices": [
                    {
                        "delta": {
                            "tool_calls": [{"index": 0, "id": "missing", "function": {"name": "lookup"}}]
                        },
                        "finish_reason": "tool_calls",
                    }
                ]
            }
        ),
        b"data: [DONE]\n\n",
    ]
    g, _, _ = gateway(case, monkeypatch, [Wire(chunks)])
    with pytest.raises(ProviderError) as raised:
        await collect(g, case, tools=[{"name": "lookup", "parameters": {"type": "object"}}])
    assert raised.value.code == "tool_arguments"
    assert reservations(case)[0]["status"] == "settled"


async def test_authority_is_rechecked_between_deltas_in_one_sse_event(case, monkeypatch):
    chunks = [sse({"choices": [{"delta": {"content": "first", "refusal": "second"}}]}), *chat()[1:]]
    g, _, streams = gateway(case, monkeypatch, [Wire(chunks)])
    stream = g.stream(case.user, case.task, case.provider, case.messages)
    assert await anext(stream) == {"type": "text_delta", "text": "first"}
    case.store.update("grants", case.grant["id"], case.user, {"revoked": True})
    try:
        with pytest.raises(AccessError):
            await anext(stream)
    finally:
        await stream.aclose()
    assert streams[0].closed and reservations(case)[0]["status"] == "settled"


async def test_authority_is_rechecked_between_usage_and_done(case, monkeypatch):
    g, _, _ = gateway(case, monkeypatch, [Wire(chat())])
    stream = g.stream(case.user, case.task, case.provider, case.messages)
    while (await anext(stream))["type"] != "usage":
        pass
    case.store.update("grants", case.grant["id"], case.user, {"revoked": True})
    try:
        with pytest.raises(AccessError):
            await anext(stream)
    finally:
        await stream.aclose()
    assert reservations(case)[0]["status"] == "settled"


async def test_waiting_for_response_headers_polls_authority_and_cancels_transport(case, monkeypatch):
    original = httpx.AsyncClient
    started = asyncio.Event()
    cancelled = asyncio.Event()
    gate = asyncio.Event()

    async def handler(request):
        started.set()
        try:
            await gate.wait()
        except asyncio.CancelledError:
            cancelled.set()
            raise
        return httpx.Response(
            200, stream=Wire(chat()), headers={"content-type": "text/event-stream"}, request=request
        )

    monkeypatch.setattr(
        gateway_module.httpx,
        "AsyncClient",
        lambda **kwargs: original(transport=httpx.MockTransport(handler), **kwargs),
    )
    g = gateway_module.AssistantGateway(case.store, case.vault)
    pending = asyncio.create_task(collect(g, case))
    await asyncio.wait_for(started.wait(), 1)
    case.store.update("grants", case.grant["id"], case.user, {"revoked": True})
    with pytest.raises(AccessError):
        await asyncio.wait_for(pending, 3)
    assert cancelled.is_set()
    row = reservations(case)[0]
    assert row["status"] == "settled" and row["accounting_status"] == "unknown"
    assert row["actual_tokens"] >= row["amount"]


@pytest.mark.parametrize("stop", ["revoke", "cancel"])
async def test_actual_header_wait_closes_loopback_socket(case, stop):
    started = asyncio.Event()
    closed = asyncio.Event()

    async def serve(reader, writer):
        try:
            headers = (await reader.readuntil(b"\r\n\r\n")).decode()
            length = next(
                int(line.partition(":")[2])
                for line in headers.splitlines()
                if line.lower().startswith("content-length:")
            )
            await reader.readexactly(length)
            started.set()
            assert await reader.read() == b""
        finally:
            writer.close()
            await writer.wait_closed()
            closed.set()

    server = await asyncio.start_server(serve, "127.0.0.1", 0)
    pending = None
    try:
        port = server.sockets[0].getsockname()[1]
        case.provider = case.store.update(
            "providers", case.provider["id"], case.user, {"base_url": f"http://127.0.0.1:{port}/v1"}
        )
        g = gateway_module.AssistantGateway(case.store, case.vault)
        pending = asyncio.create_task(collect(g, case))
        await asyncio.wait_for(started.wait(), 3)
        if stop == "revoke":
            case.store.update("grants", case.grant["id"], case.user, {"revoked": True})
            with pytest.raises(AccessError):
                await asyncio.wait_for(pending, 3)
        else:
            pending.cancel()
            with pytest.raises(asyncio.CancelledError):
                await pending
        await asyncio.wait_for(closed.wait(), 3)
        row = reservations(case)[0]
        assert row["status"] == "settled" and row["accounting_status"] == "unknown"
    finally:
        if pending is not None and not pending.done():
            pending.cancel()
            try:
                await pending
            except asyncio.CancelledError:
                pass
        server.close()
        await server.wait_closed()


async def test_anthropic_explicit_empty_input_is_a_complete_no_argument_tool(case, monkeypatch):
    case.provider = case.store.update(
        "providers", case.provider["id"], case.user, {"api_format": "anthropic"}
    )
    chunks = [
        sse(
            {
                "type": "content_block_start",
                "index": 0,
                "content_block": {"type": "tool_use", "id": "empty", "name": "lookup", "input": {}},
            }
        ),
        sse({"type": "content_block_stop", "index": 0}),
        sse({"type": "message_delta", "delta": {"stop_reason": "tool_use"}, "usage": {"output_tokens": 4}}),
        sse({"type": "message_stop"}),
    ]
    g, _, _ = gateway(case, monkeypatch, [Wire(chunks)])
    events = await collect(g, case, tools=[{"name": "lookup", "parameters": {"type": "object"}}])
    assert next(event for event in events if event["type"] == "tool_call")["arguments"] == {}


async def test_dispatch_metadata_is_durable_before_http_and_first_visible_delta(case, monkeypatch):
    original_client = httpx.AsyncClient
    original_update = case.store._update
    phases = []

    def observe_update(connection, document, principal, changes, expected_version=None):
        updated = original_update(connection, document, principal, changes, expected_version)
        if (
            document["kind"] == "reservations"
            and changes.get("dispatch_state")
            and changes.get("status") != "settled"
        ):
            phases.append(
                (
                    updated["dispatch_state"],
                    updated["provider_id"],
                    updated["scenario"],
                    updated["accounting_status"],
                    updated["estimated"],
                )
            )
        return updated

    def handler(request):
        row = reservations(case)[0]
        assert row["status"] == "reserved" and row["provider_id"] == case.provider["id"]
        assert row["scenario"] == "dispatch-proof" and row["dispatch_state"] == "DISPATCHING"
        assert row["accounting_status"] == "unknown" and row["estimated"] is True
        return httpx.Response(
            200, stream=Wire(chat()), headers={"content-type": "text/event-stream"}, request=request
        )

    monkeypatch.setattr(case.store, "_update", observe_update)
    monkeypatch.setattr(
        gateway_module.httpx,
        "AsyncClient",
        lambda **kwargs: original_client(transport=httpx.MockTransport(handler), **kwargs),
    )
    g = gateway_module.AssistantGateway(case.store, case.vault)
    stream = g.stream(case.user, case.task, case.provider, case.messages, scenario="dispatch-proof")
    try:
        assert (await anext(stream))["type"] == "text_delta"
        assert phases == [
            ("PREPARED", case.provider["id"], "dispatch-proof", "unknown", True),
            ("DISPATCHING", case.provider["id"], "dispatch-proof", "unknown", True),
        ]
        assert reservations(case)[0]["dispatch_state"] == "DISPATCHING"
        await stream.aclose()
    finally:
        await stream.aclose()


async def test_gateway_passes_final_receipt_into_atomic_store_settlement(case, monkeypatch):
    original = case.store.settle_budget
    evidence = []

    def settle(principal, reservation_id, tokens, *, receipt=None):
        assert receipt is not None, "Gateway must settle metadata in the same Store transaction"
        assert receipt["provider_id"] == case.provider["id"] and receipt["scenario"] == "chat"
        assert receipt["accounting_status"] == "reported" and receipt["reported_total_tokens"] == 12
        result = original(principal, reservation_id, tokens, receipt=receipt)
        assert result["charged_tokens"] == result["actual_tokens"] == 12
        assert result["provider_id"] == case.provider["id"] and result["accounting_status"] == "reported"
        evidence.append(result)
        return result

    monkeypatch.setattr(case.store, "settle_budget", settle)
    g, _, _ = gateway(case, monkeypatch, [Wire(chat())])
    await collect(g, case)
    assert len(evidence) == 1


async def test_fallback_hard_restart_preserves_provider_and_unknown_cost_in_maintenance(case):
    import os
    import subprocess
    import sys
    import time

    from hive.runtime import Runtime

    fallback = case.store.create(
        "providers",
        {
            "name": "Restart fallback",
            "model": "fixture-model",
            "base_url": "http://127.0.0.1:9998/v1",
            "api_key": case.vault.seal("fixture-secret"),
            "max_output_tokens": 128,
            "timeout_seconds": 5,
        },
        case.user,
    )
    case.provider = case.store.update(
        "providers", case.provider["id"], case.user, {"fallbacks": [fallback["id"]]}
    )
    child_script = """
import asyncio, json, sys
import httpx
from hive.assistant.gateway import AssistantGateway
from hive.auth import SecretVault
from hive.store import Store

class HeldWire(httpx.AsyncByteStream):
    async def __aiter__(self):
        yield b'data: {"choices":[{"delta":{"content":"first"}}]}\\n\\n'
        await asyncio.Event().wait()
    async def aclose(self):
        pass

def handle(request):
    if request.url.port == 9999:
        return httpx.Response(429, content=b'fixture rate limit', request=request)
    return httpx.Response(200, stream=HeldWire(), headers={"content-type":"text/event-stream"}, request=request)

original_client = httpx.AsyncClient

async def main():
    store = Store(sys.argv[1])
    user = store.principal(sys.argv[2])
    task = store.get("tasks", sys.argv[3], user)
    provider = store.get("providers", sys.argv[4], user)
    httpx.AsyncClient = lambda **kwargs: original_client(transport=httpx.MockTransport(handle), **kwargs)
    stream = AssistantGateway(store, SecretVault(store.data_dir)).stream(user, task, provider, [{"role":"user","content":"fixture"}], scenario="restart-proof")
    first = await anext(stream)
    print(json.dumps({"ready": first["text"]}), flush=True)
    await asyncio.Event().wait()

asyncio.run(main())
"""
    child_env = {**os.environ, "PYTHONPATH": str(Path(__file__).resolve().parents[1]), "PYTHONDONTWRITEBYTECODE": "1"}
    child = await asyncio.create_subprocess_exec(
        sys.executable,
        "-B",
        "-X",
        "utf8",
        "-c",
        child_script,
        str(case.store.data_dir),
        case.user.user_id,
        case.task["id"],
        case.provider["id"],
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        env=child_env,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    try:
        line = await asyncio.wait_for(child.stdout.readline(), 10)
        assert line, (await child.stderr.read()).decode("utf-8")
        assert json.loads(line) == {"ready": "first"}
        before = reservations(case)
        active = next(row for row in before if row["status"] == "reserved")
        assert active["provider_id"] == fallback["id"]
        assert active["scenario"] == "restart-proof" and active["dispatch_state"] == "DISPATCHING"
        assert active["accounting_status"] == "unknown" and active["estimated"] is True
    finally:
        if child.returncode is None:
            child.kill()
        await asyncio.wait_for(child.communicate(), 5)

    class NoModel:
        async def decide(self, *args, **kwargs):
            raise AssertionError("Restart maintenance must never make a model call")

    reopened = Store(case.store.data_dir)
    reopened.update("reservations", active["id"], case.user, {"lease_until": time.time() - 1})
    runtime = Runtime(reopened, SecretVault(reopened.data_dir), reopened.data_dir, NoModel())
    runtime.maintenance(root_ids={case.task["id"]})
    recovered = reopened.get("reservations", active["id"], case.user)
    assert recovered["status"] == "settled" and recovered["actual_tokens"] == active["amount"]
    assert recovered["provider_id"] == fallback["id"] and recovered["scenario"] == "restart-proof"
    assert recovered["dispatch_state"] == "DISPATCHING" and recovered["accounting_status"] == "unknown"
    assert recovered["estimated"] is True and recovered["charged_tokens"] == recovered["actual_tokens"]
    primary = next(row for row in before if row["provider_id"] == case.provider["id"])
    assert primary["status"] == "settled" and primary["actual_tokens"] == 0
    runtime.maintenance(root_ids={case.task["id"]})
    assert reopened.get("reservations", active["id"], case.user) == recovered
    task = reopened.get("tasks", case.task["id"], case.user)
    assert task["tokens_reserved"] == 0 and task["tokens_used"] == active["amount"]


async def test_prepared_metadata_failure_still_settles_allocated_reservation(case, monkeypatch):
    original = case.store._update

    def fail_metadata(connection, document, principal, changes, expected_version=None):
        if (
            document["kind"] == "reservations"
            and changes.get("dispatch_state") == "PREPARED"
            and changes.get("status") != "settled"
        ):
            raise RuntimeError("injected preparation failure")
        return original(connection, document, principal, changes, expected_version)

    monkeypatch.setattr(case.store, "_update", fail_metadata)
    g, seen, _ = gateway(case, monkeypatch, [])
    with pytest.raises(RuntimeError, match="injected preparation failure"):
        await collect(g, case)
    row = reservations(case)[0]
    assert not seen and row["status"] == "settled" and row["actual_tokens"] == 0
    assert row["provider_id"] == case.provider["id"] and row["dispatch_state"] == "PREPARED"
    assert case.store.get("tasks", case.task["id"], case.user)["tokens_reserved"] == 0


@pytest.mark.parametrize("phase", ["PREPARED", "DISPATCHING"])
async def test_dispatch_metadata_commit_is_cancellation_shielded_and_settled(case, monkeypatch, phase):
    import threading

    entered = threading.Event()
    release = threading.Event()
    g, seen, _ = gateway(case, monkeypatch, [])
    original = g._record_dispatch

    def held_commit(principal, state, current_phase):
        if current_phase == phase:
            entered.set()
            assert release.wait(3), "Fixture must release its durable metadata commit"
        return original(principal, state, current_phase)

    monkeypatch.setattr(g, "_record_dispatch", held_commit)
    pending = asyncio.create_task(collect(g, case))
    try:
        assert await asyncio.to_thread(entered.wait, 3)
        pending.cancel()
        await asyncio.sleep(0.02)
        assert not pending.done() and not seen
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(pending, 3)
    finally:
        release.set()
        if not pending.done():
            pending.cancel()
            try:
                await pending
            except asyncio.CancelledError:
                pass
    row = reservations(case)[0]
    assert row["status"] == "settled" and row["actual_tokens"] == 0
    assert row["provider_id"] == case.provider["id"] and row["dispatch_state"] == phase
    assert row["scenario"] == "chat" and row["request_sent"] is False
    assert case.store.get("tasks", case.task["id"], case.user)["tokens_reserved"] == 0
