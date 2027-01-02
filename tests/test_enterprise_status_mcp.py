"""Read-only sidecar tests through local MCP, real ACLs and actual domain views."""

import json
import secrets
import socket
import threading
import time
from contextlib import contextmanager

import httpx
import pytest
import test_enterprise_reconciliation as recon_fixtures
import test_enterprise_work_items as work_fixtures
import uvicorn
from pydantic import ValidationError
from test_enterprise_fulfillment import build_case
from test_enterprise_reconciliation import overdue, scan
from test_enterprise_work_items import drain
from test_mcp import setup_mcp

from hive.api import create_app
from hive.auth import Auth
from hive.enterprise.apps import APP_BY_KEY
from hive.enterprise.permissions import AccessPolicy
from hive.enterprise.reconciliation import ReconciliationService
from hive.mcp_client import MCPError
from integrations.enterprise_status.server import Config, Target, build, project, read

revenue_fixture = recon_fixtures.revenue_fixture
reconciliation = recon_fixtures.reconciliation
decimal_case = work_fixtures.decimal_case
decimal_pg_url = work_fixtures.decimal_pg_url
work_case = work_fixtures.work_case


@contextmanager
def serve(app):
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
        server = uvicorn.Server(
            uvicorn.Config(
                app, log_level="error", access_log=False, timeout_graceful_shutdown=3, proxy_headers=False
            )
        )
        thread = threading.Thread(target=server.run, kwargs={"sockets": [listener]}, daemon=True)
        thread.start()
        try:
            deadline = time.monotonic() + 10
            while thread.is_alive() and not server.started and time.monotonic() < deadline:
                time.sleep(0.025)
            assert server.started
            yield f"http://127.0.0.1:{port}"
        finally:
            server.should_exit = True
            thread.join(12)
            assert not thread.is_alive()


async def test_actual_mcp_handoff_uses_only_pinned_plan_and_live_permissions(tmp_path, environment):
    source = create_app(tmp_path / "business", run_workers=False)
    case = build_case(source.state.store)
    chain = case.chain()
    record = chain["project"]["id"]
    plan = case.service.create(case.owner, record, case.body(chain, assignee=case.member))["plan"]
    _, session = case.auth.login("member@fulfillment.test", "fulfillment password")
    key = secrets.token_urlsafe(48)
    with serve(source) as origin:
        config = Config(
            origin=origin, aliases={"alpha": Target(kind="fulfillment", id=record, plan_id=plan["id"])}
        )
        with serve(build(config, session, key)) as bridge:
            url = bridge + "/mcp"
            with httpx.Client(trust_env=False) as client:
                for headers in (
                    {},
                    {"Authorization": "Bearer " + session},
                    {"Authorization": "Bearer " + key, "Origin": origin},
                ):
                    assert client.post(url, headers=headers).status_code == 401
            rt, store, user, task, server = setup_mcp(
                environment,
                {
                    "name": "Status",
                    "transport": "streamable_http",
                    "url": url,
                    "allow_private_network": True,
                    "allowed_tools": ["business_status"],
                    "headers": {"Authorization": "Bearer " + key},
                },
            )
            gateway = rt.tools.mcp
            try:
                tools = await gateway.discover(user, server["id"])
                assert len(tools["tools"]) == 1
                (tool,) = gateway.definitions(user, task)
                assert tool["mcp_tool_name"] == "business_status"
                grant = store.get("grants", task["grant_id"], user)

                async def fetch(label):
                    receipt = await rt.tools.execute(user, task, tool["name"], {"alias": "alpha"}, label)
                    msg = rt.tools.read_receipt(task, receipt)
                    assert all(
                        value not in msg
                        for value in (session, key, record, plan["id"], plan["title"], plan["assignee_id"])
                    )
                    return json.loads(msg)["structuredContent"]

                first = await fetch("before")
                assert first["state"] == "open" and first["alias"] == "alpha"
                current = case.action(plan, "start", actor=case.member)
                second = await fetch("after")
                assert second["state"] == "in_progress" and second["version"] == current["version"]
                AccessPolicy(case.store).save(
                    case.owner,
                    "deliverable",
                    {"version": 0, "fields": {"acceptance": {"read": [{"type": "admin"}]}}},
                )
                for alias in ("alpha", "other"):
                    with pytest.raises(MCPError) as exc:
                        await gateway.call(
                            user, task, grant, tool, {"alias": alias}, rt.tools.workspace(task)
                        )
                    assert "Status unavailable" in str(exc.value.result)
                    assert all(v not in str(exc.value.result) for v in (session, key, record, plan["id"]))
                assert store.get("tasks", task["id"], user)["status"] == "queued"
            finally:
                await gateway.close()


def test_source_work_item_has_no_actions_or_private_fields(work_case):
    case = work_case
    drain(case)
    item = case.client.get("/api/enterprise/work-items").json()["items"][0]
    with serve(case.client.app) as origin:
        _, session = case.auth.login("review@work.test", "work centre password")
        config = Config(origin=origin, aliases={"approval": Target(kind="work_item", id=item["id"])})
        state = read(config, session, "approval")
        assert state.model_dump(exclude_none=True) == {
            "alias": "approval",
            "kind": "work_item",
            "version": item["version"],
            "state": "open",
        }
        case.auth.logout(session)
        with pytest.raises(ValueError, match="Source unavailable"):
            read(config, session, "approval")


def test_reconciliation_rejects_unverifiable_test_only_material(reconciliation):
    case, service = reconciliation
    _, record, _ = overdue(case)
    candidate = next(r for r in scan(service, case.owner, record)["cases"] if r["kind"] == "overdue")
    app = create_app(case.store.data_dir, run_workers=False)
    _, session = Auth(case.store).login("owner@revenue.test", "revenue test password")
    with serve(app) as origin:
        config = Config(origin=origin, aliases={"review": Target(kind="reconciliation", id=candidate["id"])})
        with pytest.raises(ValueError, match="Source unavailable"):
            read(config, session, "review")


def test_reconciliation_has_no_amount_or_payment_action(tmp_path):
    app = create_app(tmp_path / "business", run_workers=False)
    case = build_case(app.state.store)
    case.records.install(case.owner, APP_BY_KEY["finance"])
    chain = case.chain()
    acceptance = case.accept(chain)
    record, _ = case.create(
        "receivable",
        {
            "counterparty": chain["customer"]["values"]["company_name"],
            "amount": "1000",
            "currency": "CNY",
            "due_date": "2026-11-01",
        },
    )
    case.revenue.recognize_receivable(
        case.owner,
        record["id"],
        {
            "version": record["version"],
            "acceptance_id": acceptance["id"],
            "recognized_date": "2026-11-10",
            "evidence": "按实际验收凭据确认本地应收。",
            "idempotency_key": "status-recognize",
        },
    )
    service = ReconciliationService(case.store, case.materials, case.revenue)
    candidate = next(r for r in scan(service, case.owner, record)["cases"] if r["kind"] == "overdue")
    _, session = case.auth.login("owner@fulfillment.test", "fulfillment password")
    with serve(app) as origin:
        config = Config(origin=origin, aliases={"review": Target(kind="reconciliation", id=candidate["id"])})
        state = read(config, session, "review")
        assert state.model_dump(exclude_none=True) == {
            "alias": "review",
            "kind": "reconciliation",
            "state": "open",
            "version": candidate["version"],
            "pending_fact_refresh": False,
            "resolution_valid": False,
        }


@pytest.mark.parametrize(
    "origin",
    [
        "https://example.org",
        "http://127.0.0.1:8000/path",
        "http://127.0.0.1:65536",
        "http://127.0.0.1:2@host",
    ],
)
def test_disallow_other_destinations(origin):
    with pytest.raises(ValidationError):
        Config(origin=origin, aliases={"one": Target(kind="work_item", id="abc")})


def test_fail_closed_on_redirect_wrong_object_scopes_and_ambiguous_responses():
    config = Config(origin="http://127.0.0.1:8001", aliases={"one": Target(kind="work_item", id="abc")})
    called = []
    session = secrets.token_urlsafe(48)
    with pytest.raises(ValueError):
        build(config, session, session)
    for record in (
        {"kind": "work_item", "id": "../abc"},
        {"kind": "fulfillment", "id": "abc"},
        {"kind": "reconciliation", "id": "abc", "plan_id": "p"},
    ):
        with pytest.raises(ValidationError):
            Target.model_validate(record)

    def response(req):
        assert req.method == "GET" and req.url.path == "/api/enterprise/work-items/abc"
        assert req.headers["Authorization"] == "Bearer " + session
        called.append(req.url.host)
        return httpx.Response(307, headers={"Location": "http://127.0.0.1:6000/"})

    transport = httpx.MockTransport(response)
    for alias in ("one", "unknown"):
        with pytest.raises(ValueError):
            read(config, session, alias, transport=transport)
    assert called == ["127.0.0.1"]
    bad = httpx.MockTransport(
        lambda req: httpx.Response(
            200,
            headers={"Content-Type": "application/json"},
            content=b'{"id":"abc","state":"closed","state":"open","version":4}',
        )
    )
    with pytest.raises(ValueError):
        read(config, session, "one", transport=bad)
    target = Target(kind="fulfillment", id="abc", plan_id="p")
    row = {
        "id": "p",
        "record_id": "abc",
        "record_version": 2,
        "version": 1,
        "state": "completed",
        "due_state": "overdue",
        "title": "internal",
    }
    for plans in ([], [row, row], [{**row, "record_id": "z"}], [{**row, "state": "export"}]):
        with pytest.raises(ValueError):
            project("one", target, {"plans": plans})
    assert project("one", target, {"plans": [row, {**row, "id": "q"}]}).due is None
