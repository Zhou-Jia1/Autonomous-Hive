"""Loopback provider. Exercise the wire format, reservations and visible receipts together."""

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
import test_dialogue as chat_fixtures
from test_dialogue import run, submit

from hive.dialogue import view
from hive.dialogue.transport import generate
from hive.provider import ProviderError

chat = chat_fixtures.chat


def chunk(delta, finish=None):
    return {"model": "test", "choices": [{"index": 0, "delta": delta, "finish_reason": finish}]}


@pytest.fixture
def wire():
    calls = []
    replies = []

    class Endpoint(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            calls.append((self.path, json.loads(self.rfile.read(int(self.headers["Content-Length"])))))
            response = replies.pop(0)
            if isinstance(response, int):
                self.send_response(response)
                self.end_headers()
                self.wfile.write(b"never forward provider diagnostics")
                return
            self.send_response(200)
            self.send_header("x-request-id", "wire-test")
            self.send_header(
                "content-type", "text/event-stream" if isinstance(response, list) else "application/json"
            )
            self.end_headers()
            if isinstance(response, dict):
                self.wfile.write(json.dumps(response).encode())
                return
            events = ["data: " + json.dumps(item, ensure_ascii=False) for item in response]
            self.wfile.write(("\r\n\r\n".join(events + ["data: [DONE]", ""])).encode())

    with ThreadingHTTPServer(("127.0.0.1", 0), Endpoint) as server:
        thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.03}, daemon=True)
        thread.start()
        try:
            yield (
                {
                    "base_url": f"http://127.0.0.1:{server.server_port}/v1",
                    "model": "test",
                    "max_output_tokens": 1024,
                },
                calls,
                replies,
            )
        finally:
            server.shutdown()
            thread.join(5)


async def test_streamed_usage_and_interruption(wire):
    provider, calls, replies = wire
    updates, checks = [], []

    async def publish(text):
        updates.append(text)

    async def recheck():
        checks.append(1)

    async def ask(auto=False):
        return await generate(
            None, provider, "", [{"role": "user", "content": "Example"}], auto, publish, recheck
        )

    usage = {"prompt_tokens": 64, "completion_tokens": 3, "total_tokens": 67}
    replies.append(
        [
            chunk({"content": "分"}),
            chunk({"content": "段"}),
            chunk({}, "stop"),
            {"choices": [], "usage": usage},
        ]
    )
    reply = await ask()
    assert reply.text == "分段" and updates == ["分", "分段"] and checks
    assert calls[0][0] == "/v1/chat/completions" and "tools" not in calls[0][1]
    assert reply.raw["usage"] == usage and reply.request_id == "wire-test"
    replies.append([chunk({"content": "partial only"})])
    with pytest.raises(ProviderError) as error:
        await ask()
    assert error.value.code == "interrupted"
    replies.append(
        [
            chunk(
                {"tool_calls": [{"index": 0, "function": {"name": "ask_hive", "arguments": "{}"}}]},
                "tool_calls",
            )
        ]
    )
    with pytest.raises(ProviderError):
        await ask()
    replies.append(
        [
            chunk(
                {
                    "tool_calls": [
                        {"index": 0, "function": {"name": "ask_hive", "arguments": '{"goal":"replace"}'}}
                    ]
                },
                "tool_calls",
            )
        ]
    )
    with pytest.raises(ProviderError):
        await ask(True)


async def test_turn_429_then_resume_and_auto_transfer(chat, wire):
    rt, user, sid, options = chat
    provider, calls, replies = wire
    rt.store.update("providers", options.provider_id, user, provider)
    replies.append(429)
    turn = submit(rt, user, sid, "first", "Good morning", "direct")
    blocked = await run(rt, user, turn)
    assert blocked["status"] == "blocked"
    message = view.snapshot(rt.store, user, sid)["messages"][-1]
    assert "429" in message["error"] and "never forward" not in str(message)
    assert message["budget"]["tokens"]["used"] == 0
    replies.append(
        [
            chunk({"content": "Good "}),
            chunk({"content": "morning!"}, "stop"),
            {"choices": [], "usage": {"prompt_tokens": 50, "completion_tokens": 4, "total_tokens": 54}},
        ]
    )
    from hive.dialogue.threads import control

    control(rt, user, turn, "resume")
    finished = await run(rt, user, turn)
    assert finished["status"] == "completed"
    message = view.snapshot(rt.store, user, sid)["messages"][-1]
    assert message["content"] == "Good morning!" and message["budget"]["tokens"]["used"] == 54
    assert message["budget"]["tokens"]["reserved"] == 0
    replies.append(
        [
            chunk({"tool_calls": [{"index": 0, "function": {"name": "ask_", "arguments": "{"}}]}),
            chunk(
                {"tool_calls": [{"index": 0, "function": {"name": "hive", "arguments": "}"}}]}, "tool_calls"
            ),
            {"choices": [], "usage": {"prompt_tokens": 71, "completion_tokens": 8, "total_tokens": 79}},
        ]
    )
    question = "Please prepare an independent review."
    work = submit(rt, user, sid, "second", question, token_budget=12000)
    moved = await run(rt, user, work)
    assert moved["chat_phase"] == "work" and moved["status"] == "queued"
    assert moved["tokens_used"] == 79 and moved["token_budget"] == 12000
    assert moved["goal"] == question and moved["id"] == work
    assert len(calls) == 3 and calls[-1][1]["tools"][0]["function"]["name"] == "ask_hive"
    assert len(view.snapshot(rt.store, user, sid)["messages"]) == 4
