"""Actual Runtime.start/stop maintenance with an isolated UTC clock seam.

No user query triggers cleanup after clock advancement; a real enterprise loop
invokes the original tick in its worker thread. Provider requests are blocked.
"""

import asyncio
import json
import threading
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

import pytest
from fastapi import FastAPI, Header
from fastapi.testclient import TestClient
from test_enterprise_decimal import decimal_case as decimal_fixture
from test_enterprise_decimal import decimal_pg_url as postgres_fixture
from test_enterprise_work_items import drain
from test_enterprise_work_items import work_case as work_fixture

from hive.auth import SecretVault
from hive.enterprise.work_view_api import install_work_view_routes
from hive.provider import ModelProvider
from hive.runtime import Runtime

decimal_case = decimal_fixture
decimal_pg_url = postgres_fixture
work_case = work_fixture


def private_rows(store):
    tables = (
        "enterprise_work_view_preferences",
        "enterprise_work_view_priorities",
        "enterprise_work_view_commands",
        "enterprise_work_items",
        "enterprise_work_notifications",
    )
    with store._connect() as c:
        return {
            table: [dict(row) for row in c.execute(f"SELECT * FROM {table} ORDER BY id")] for table in tables
        }


@pytest.mark.asyncio
async def test_actual_runtime_automatically_expires_queries_without_user_reads(
    work_case, tmp_path, monkeypatch
):
    import hive.enterprise.work_views as module

    c = work_case
    record = c.records.create(
        c.owner,
        {
            "object_key": "work_case",
            "title": "正常后台维护第二事项",
            "scope": "team",
            "values": {"details": "真实待人工批准来源"},
        },
    )
    second = c.processes.start(
        c.owner,
        {
            "record_id": record["id"],
            "definition_id": c.process["definition_id"],
            "idempotency_key": uuid4().hex,
        },
    )
    drain(c)
    attempts = []

    async def blocked_request(*args, **kwargs):
        attempts.append("provider.request")
        raise AssertionError("No model requests are authorized by this runtime TTL test")

    monkeypatch.setattr(ModelProvider, "request", blocked_request)
    runtime = Runtime(c.store, SecretVault(tmp_path), tmp_path)
    app = FastAPI()
    app.state.enterprise_work_items = runtime.enterprise_work_items

    def principal(authorization: str = Header()):
        return c.auth.authenticate(authorization.removeprefix("Bearer "))

    installed = install_work_view_routes(app, c.store, runtime, principal)
    assert installed is runtime.enterprise_work_views
    assert installed.work is app.state.enterprise_work_items is runtime.enterprise_work_items
    _, token = c.auth.login(c.reviewer.email, "work centre password")
    headers = {
        "Authorization": "Bearer " + token,
        "X-Work-User-Id": c.reviewer.user_id,
        "X-Work-Tenant-Id": c.reviewer.tenant_id,
        "X-Work-Identity-Version": str(c.reviewer.identity_version),
    }
    called = []
    cleaned = threading.Event()
    real_tick = installed.tick
    owner_thread = threading.get_ident()

    def observed_tick():
        result = real_tick()
        called.append({"thread_id": threading.get_ident(), "result": result})
        if result["sessions"] == 1 and result["rows"] == 2:
            cleaned.set()
        return result

    monkeypatch.setattr(installed, "tick", observed_tick)
    with TestClient(app, headers=headers) as client:
        saved = client.post(
            "/api/enterprise/work-views",
            json={
                "version": 0,
                "idempotency_key": uuid4().hex,
                "name": "正常后台维护保留条件",
                "query": {"sources": ["process"]},
            },
        )
        assert saved.status_code == 200, saved.text
        created = client.post("/api/enterprise/work-item-queries", json={"limit": 1})
        assert created.status_code == 200, created.text
        query = created.json()
        assert query["has_more"]
        marked = client.put(
            "/api/enterprise/work-items/" + query["items"][0]["id"] + "/personal-priority",
            json={"version": 0, "idempotency_key": uuid4().hex, "priority": "high"},
        )
        assert marked.status_code == 200, marked.text
        before = private_rows(c.store)
        sources_before = {
            identifier: c.store.get("enterprise_processes", identifier, c.owner)
            for identifier in (c.process["id"], second["id"])
        }
        with c.store._connect() as db:
            assert db.execute("SELECT COUNT(*) AS n FROM documents WHERE kind='tasks'").fetchone()["n"] == 0
            assert (
                db.execute("SELECT COUNT(*) AS n FROM documents WHERE kind='providers'").fetchone()["n"] == 0
            )
            assert (
                db.execute(
                    "SELECT COUNT(*) AS n FROM enterprise_work_view_query_rows WHERE session_id=?",
                    (query["session_id"],),
                ).fetchone()["n"]
                == 2
            )
        # Advance only the module's UTC clock: never modify source or expiry SQL.
        advanced = (
            (datetime.fromisoformat(query["expires_at"]) + timedelta(seconds=1)).astimezone(UTC).isoformat()
        )
        monkeypatch.setattr(module, "utc_now", lambda: advanced)
        try:
            await runtime.start()
            assert all(
                task is not None
                for task in (runtime.loop_task, runtime.knowledge_loop_task, runtime.enterprise_loop_task)
            )
            automatically_cleaned = await asyncio.to_thread(cleaned.wait, 3)
        finally:
            await runtime.stop()
        assert called, "The actual enterprise loop did not schedule work_views.tick"
        assert automatically_cleaned, f"UTC test seam did not reach real tick cleanup: {called}"
        assert all(call["thread_id"] != owner_thread for call in called)
        assert all(
            task.done()
            for task in (runtime.loop_task, runtime.knowledge_loop_task, runtime.enterprise_loop_task)
        )
        assert runtime.running == {} and runtime.colony_engine.inflight == {}
        assert attempts == []
        with c.store._connect() as db:
            assert not db.execute(
                "SELECT id FROM enterprise_work_view_query_sessions WHERE id=?", (query["session_id"],)
            ).fetchone()
            assert not db.execute(
                "SELECT item_id FROM enterprise_work_view_query_rows WHERE session_id=?",
                (query["session_id"],),
            ).fetchone()
        assert private_rows(c.store) == before
        assert {
            identifier: c.store.get("enterprise_processes", identifier, c.owner)
            for identifier in sources_before
        } == sources_before
        stale = client.get(
            "/api/enterprise/work-item-queries/" + query["session_id"],
            params={"cursor": query["next_cursor"]},
        )
        assert stale.status_code == 409 and stale.json()["detail"]["code"] == "query_expired"
        backend = "postgres" if hasattr(c.store, "pool") else "sqlite"
        output = Path("output/work-views-runtime-v1")
        output.mkdir(parents=True, exist_ok=True)
        (output / f"runtime-{backend}.json").write_text(
            json.dumps(
                {
                    "protocol": "actual_runtime_start_stop_work_views_ttl_v1",
                    "backend": backend,
                    "entry": "Runtime.start() / Runtime.stop()",
                    "automatic_enterprise_loop_tick_calls": len(called),
                    "tick_results": [call["result"] for call in called],
                    "runs_in_thread": True,
                    "provider_request_attempts": len(attempts),
                    "queued_tasks": 0,
                    "api_runtime_same_instance": True,
                    "expired_sessions_after_worker": 0,
                    "expired_rows_after_worker": 0,
                    "preserved_private_settings_priorities_commands_sources_and_notifications": True,
                    "old_cursor_http": stale.status_code,
                    "all_three_loop_tasks_done": True,
                    "clock_seam": "only work_views.utc_now advanced past actual API expires_at; no direct SQL expiry/business edits",
                    "no_credentials": True,
                },
                indent=2,
            ),
            encoding="utf-8",
        )
