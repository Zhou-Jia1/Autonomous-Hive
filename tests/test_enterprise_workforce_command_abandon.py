"""Real SQL ordering of permanent original-key closure and business commit."""

import json
import os
import threading
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import FastAPI, Header
from fastapi.testclient import TestClient
from test_enterprise_workforce_privacy import cmd, prepare
from test_enterprise_workforce_privacy import decimal_case as decimal_fixture
from test_enterprise_workforce_privacy import decimal_pg_url as postgres_fixture
from test_enterprise_workforce_privacy import workforce_case as workforce_fixture

from hive.enterprise.permissions import AccessPolicy
from hive.store import AccessError, ConflictError

decimal_case = decimal_fixture
decimal_pg_url = postgres_fixture
workforce_case = workforce_fixture


def employee_body(c, key):
    return {
        **cmd(employee_code="ABANDON-001", display_name="明确原键测试", unit_id=c.unit["id"]),
        "idempotency_key": key,
    }


def business_state(c):
    tables = (
        "documents",
        "events",
        "enterprise_workforce_employees",
        "enterprise_workforce_bindings",
        "enterprise_workforce_evidence_grants",
        "enterprise_workforce_verification_receipts",
        "enterprise_workforce_summary_registry",
        "enterprise_workforce_availability_grants",
    )
    with c.store._read_snapshot() as db:
        return {
            table: [
                dict(row)
                for row in db.execute(
                    "SELECT * FROM " + table + " ORDER BY " + ("kind,id" if table == "documents" else "id")
                )
            ]
            for table in tables
        }


def private_counts(c):
    with c.store._read_snapshot() as db:
        return tuple(
            db.execute("SELECT COUNT(*) AS n FROM " + table).fetchone()["n"]
            for table in ("enterprise_workforce_commands", "enterprise_workforce_audits")
        )


def test_abandon_transaction_wins_and_inflight_original_cannot_commit(workforce_case, monkeypatch):
    c = workforce_case
    abandon = c.service.abandon_command
    key = "real-cancel-first"
    before = business_state(c)
    counts = private_counts(c)
    inserted, release, original_started = (threading.Event() for _ in range(3))
    finish = c.service._finish

    def paused(*args, **kwargs):
        receipt = finish(*args, **kwargs)
        if args[4] == "request.abandoned":
            inserted.set()
            assert release.wait(20), "cancel commit release timed out"
        return receipt

    monkeypatch.setattr(c.service, "_finish", paused)

    def original():
        original_started.set()
        return c.service.register_employee(c.hr, employee_body(c, key))

    with ThreadPoolExecutor(2) as pool:
        cancelled = pool.submit(abandon, c.hr, key)
        try:
            assert inserted.wait(20)
            late = pool.submit(original)
            assert original_started.wait(20) and not late.done()
        finally:
            release.set()
        result = cancelled.result(timeout=20)
        with pytest.raises(ConflictError):
            late.result(timeout=20)
    assert result == {
        "state": "known_abandoned",
        "identity_version": c.hr.identity_version,
        "idempotency_key": key,
    }
    assert business_state(c) == before
    assert private_counts(c) == (counts[0] + 1, counts[1] + 1)
    assert abandon(c.hr, key) == result
    assert private_counts(c) == (counts[0] + 1, counts[1] + 1)
    assert c.service.command_status(c.hr, key) == {"found": True, **result}
    with c.store._read_snapshot() as db:
        row = db.execute(
            "SELECT action,request_json FROM enterprise_workforce_commands WHERE action='request.abandoned'"
        ).fetchone()
        assert row["action"] == "request.abandoned" and "employee_code" not in row["request_json"]


def test_real_business_commit_wins_response_is_lost_and_abandon_cannot_undo(workforce_case, monkeypatch):
    c = workforce_case
    abandon = c.service.abandon_command
    key = "real-commit-first"
    inserted, release, cancel_started = (threading.Event() for _ in range(3))
    finish, transaction = c.service._finish, c.store._transaction
    original_thread = []

    def paused(*args, **kwargs):
        receipt = finish(*args, **kwargs)
        if args[4] == "employee.create":
            inserted.set()
            assert release.wait(20), "business commit release timed out"
        return receipt

    @contextmanager
    def real_commit_then_lose_response():
        with transaction() as db:
            yield db
        if original_thread and threading.get_ident() == original_thread[0]:
            raise ConnectionError("controlled response loss after real business+receipt commit")

    monkeypatch.setattr(c.service, "_finish", paused)
    monkeypatch.setattr(c.store, "_transaction", real_commit_then_lose_response)

    def original():
        original_thread.append(threading.get_ident())
        return c.service.register_employee(c.hr, employee_body(c, key))

    def cancel():
        cancel_started.set()
        return abandon(c.hr, key)

    with ThreadPoolExecutor(2) as pool:
        committed = pool.submit(original)
        try:
            assert inserted.wait(20)
            cancelled = pool.submit(cancel)
            assert cancel_started.wait(20) and not cancelled.done()
        finally:
            release.set()
        with pytest.raises(ConnectionError):
            committed.result(timeout=20)
        result = cancelled.result(timeout=20)
    assert result == {
        "state": "known_committed",
        "identity_version": c.hr.identity_version,
        "idempotency_key": key,
    }
    recovered = c.service.command_status(c.hr, key)
    assert recovered["found"] and recovered["action"] == "employee.create"
    assert recovered["receipt"]["employee_code"] == "ABANDON-001"
    with c.store._read_snapshot() as db:
        assert db.execute("SELECT COUNT(*) AS n FROM enterprise_workforce_employees").fetchone()["n"] == 1
        assert (
            db.execute(
                "SELECT COUNT(*) AS n FROM enterprise_workforce_commands WHERE action='request.abandoned'"
            ).fetchone()["n"]
            == 0
        )
    state, counts = business_state(c), private_counts(c)
    assert abandon(c.hr, key) == result
    assert business_state(c) == state and private_counts(c) == counts


def http_app(c):
    from hive.enterprise.workforce_api import install_workforce_routes

    app = FastAPI()

    def principal(authorization: str = Header()):
        return c.auth.authenticate(authorization.removeprefix("Bearer "))

    install_workforce_routes(app, c.store, SimpleNamespace(enterprise_workforce_privacy=c.service), principal)
    return app


def headers(user, token):
    return {
        "Authorization": "Bearer " + token,
        "X-Work-Tenant-Id": user.tenant_id,
        "X-Work-User-Id": user.user_id,
        "X-Work-Identity-Version": str(user.identity_version),
    }


def fixture_export(c, **items):
    if target := os.environ.get("HIVE_WORKFORCE_ABANDON_DTO_OUTPUT"):
        folder = Path(target)
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / ("postgres.json" if hasattr(c.store, "pool") else "sqlite.json")
        existing = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
        existing.update(items)
        path.write_text(json.dumps(existing, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def test_http_tombstone_typed_conflict_and_namespace_epoch_fences(workforce_case):
    c = workforce_case
    _user, token = c.auth.login("decimal@test.example", "decimal test password")
    base = "/api/enterprise/workforce"
    key = "http-original-abandon"
    before = business_state(c)
    with TestClient(http_app(c)) as client:
        mine = headers(c.hr, token)
        assert client.get(base + "/commands/" + key, headers=mine).json() == {"found": False}
        response = client.post(base + "/commands/" + key + "/abandon", headers=mine)
        assert response.status_code == 200, response.text
        cancelled = response.json()
        assert cancelled == {
            "state": "known_abandoned",
            "identity_version": c.hr.identity_version,
            "idempotency_key": key,
        }
        tombstone = client.get(base + "/commands/" + key, headers=mine).json()
        assert tombstone == {"found": True, **cancelled}
        assert "receipt" not in tombstone and "action" not in tombstone
        late = client.post(base + "/employees", headers=mine, json=employee_body(c, key))
        assert late.status_code == 409 and late.json()["detail"]["code"] == "workforce_command_abandoned"
        assert business_state(c) == before
        assert client.get(base + "/commands/" + key, headers=headers(c.other, c.other_token)).json() == {
            "found": False
        }
        other = client.post(base + "/commands/" + key + "/abandon", headers=headers(c.other, c.other_token))
        assert other.status_code == 200 and other.json()["state"] == "known_abandoned"
        assert client.get(base + "/commands/" + key, headers=mine).json() == tombstone
        counts = private_counts(c)
        mismatched = {**mine, "X-Work-Tenant-Id": c.other.tenant_id}
        assert (
            client.post(base + "/commands/namespace-mismatch/abandon", headers=mismatched).status_code == 409
        )
        assert private_counts(c) == counts
        c.auth.set_member_status(
            c.hr, c.employee.user_id, {"version": 0, "enabled": False, "reason": "实际取消请求前停用"}
        )
        c.auth.set_member_status(
            c.hr, c.employee.user_id, {"version": 1, "enabled": True, "reason": "新epoch不可重放旧scope"}
        )
        current, new_token = c.auth.login("employee@workforce.test", "workforce privacy password")
        fresh = headers(current, new_token)
        assert client.get(base + "/commands/" + key, headers=fresh).json() == {"found": False}
        counts = private_counts(c)
        stale = {**fresh, "X-Work-Identity-Version": str(c.employee.identity_version)}
        stale_response = client.post(base + "/commands/stale-epoch/abandon", headers=stale)
        assert (
            stale_response.status_code == 409
            and stale_response.json()["detail"]["code"] == "identity_changed"
        )
        with pytest.raises(AccessError):
            c.service.abandon_command(c.employee, "stale-service-epoch")
        assert private_counts(c) == counts
        fixture_export(
            c,
            known_abandoned=cancelled,
            tombstone=tombstone,
            late_original={"status": late.status_code, "code": late.json()["detail"]["code"]},
        )


def test_known_committed_never_returns_receipt_or_bypasses_current_summary_acl(workforce_case):
    c = workforce_case
    _, _, _, _, summary = prepare(c)
    with c.store._read_snapshot() as db:
        key = json.loads(
            db.execute(
                "SELECT request_json FROM enterprise_workforce_commands WHERE action='summary.publish' AND target_id=?",
                (summary["summary_id"],),
            ).fetchone()["request_json"]
        )["idempotency_key"]
    AccessPolicy(c.store).save(
        c.hr, "workforce_leave_summary", {"version": 0, "fields": {"quantity": {"read": []}}}
    )
    state, counts = business_state(c), private_counts(c)
    with TestClient(http_app(c)) as client:
        mine = headers(c.employee, c.employee_token)
        response = client.post("/api/enterprise/workforce/commands/" + key + "/abandon", headers=mine)
        assert response.status_code == 200, response.text
        result = response.json()
        assert result == {
            "state": "known_committed",
            "identity_version": c.employee.identity_version,
            "idempotency_key": key,
        }
        assert set(result) == {"state", "identity_version", "idempotency_key"}
        assert client.get("/api/enterprise/workforce/commands/" + key, headers=mine).status_code == 403
        assert business_state(c) == state and private_counts(c) == counts
        fixture_export(c, known_committed=result, receipt_read_after_acl_withdrawal={"status": 403})


def test_human_control_invalid_key_and_tombstone_cannot_be_reopened(workforce_case):
    from hive.enterprise import tool_invocation

    c = workforce_case
    abandon = c.service.abandon_command
    before = private_counts(c)
    for key in ("", "has space", "x" * 161):
        with pytest.raises(ValueError):
            abandon(c.hr, key)
    token = tool_invocation._CURRENT.set(object())
    try:
        with pytest.raises(AccessError):
            abandon(c.hr, "agent-channel-cancel")
    finally:
        tool_invocation._CURRENT.reset(token)
    assert private_counts(c) == before
    abandon(c.hr, "permanent-original-key")
    with pytest.raises(ConflictError):
        c.service.register_employee(c.hr, employee_body(c, "permanent-original-key"))
    with pytest.raises(ConflictError):
        c.service.edit_employee(c.hr, "different-target", employee_body(c, "permanent-original-key"))
    assert c.service.command_status(c.hr, "permanent-original-key")["state"] == "known_abandoned"
