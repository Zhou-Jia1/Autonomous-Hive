"""Read-only query validation: genuine native sources, SQL stores and HTTP."""

import hashlib
import json
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi import FastAPI, Header
from fastapi.testclient import TestClient
from test_enterprise_decimal import decimal_case as decimal_fixture
from test_enterprise_decimal import decimal_pg_url as postgres_fixture
from test_enterprise_work_items import work_case as work_fixture

from hive.enterprise.work_view_api import install_work_view_routes
from hive.provider import ModelProvider

decimal_case = decimal_fixture
decimal_pg_url = postgres_fixture
work_case = work_fixture


@pytest.fixture(autouse=True)
def no_paid_requests(monkeypatch, request):
    attempts = []

    async def forbidden(*args, **kwargs):
        attempts.append("provider.request")
        raise AssertionError("Model requests forbidden during read-only query validation")

    monkeypatch.setattr(ModelProvider, "request", forbidden)
    yield
    assert attempts == []
    output = Path("output/work-views-validation-v1/model-audits")
    output.mkdir(parents=True, exist_ok=True)
    (output / (hashlib.sha256(request.node.nodeid.encode()).hexdigest() + ".json")).write_text(
        json.dumps({"node_id": request.node.nodeid, "provider_request_attempts": len(attempts)}),
        encoding="utf-8",
    )


@pytest.fixture
def validation_case(work_case):
    c = work_case
    app = FastAPI()
    app.state.enterprise_work_items = c.service

    def principal(authorization: str = Header()):
        return c.auth.authenticate(authorization.removeprefix("Bearer "))

    service = install_work_view_routes(app, c.store, None, principal)
    _, token = c.auth.login(c.reviewer.email, "work centre password")
    headers = {
        "Authorization": "Bearer " + token,
        "X-Work-User-Id": c.reviewer.user_id,
        "X-Work-Tenant-Id": c.reviewer.tenant_id,
        "X-Work-Identity-Version": str(c.reviewer.identity_version),
    }
    with TestClient(app, headers=headers) as client:
        yield SimpleNamespace(c=c, client=client, service=service)


def add_source(c):
    record = c.records.create(
        c.owner,
        {
            "object_key": "work_case",
            "title": "真实待本人批准资料",
            "scope": "team",
            "values": {"details": "原生审批请求"},
        },
    )
    return c.processes.start(
        c.owner,
        {
            "record_id": record["id"],
            "definition_id": c.process["definition_id"],
            "idempotency_key": uuid4().hex,
        },
    )


def query(v, **body):
    result = v.client.post("/api/enterprise/work-item-queries", json=body)
    assert result.status_code == 200, result.text
    return result.json()


def validate(v, session):
    return v.client.get("/api/enterprise/work-item-queries/" + session + "/validate")


def snapshot(store, *, include_queries=True):
    tables = [
        "enterprise_work_view_preferences",
        "enterprise_work_view_priorities",
        "enterprise_work_view_commands",
        "enterprise_work_items",
        "enterprise_work_notifications",
        "documents",
        "events",
    ]
    if include_queries:
        tables += ["enterprise_work_view_query_sessions", "enterprise_work_view_query_rows"]
    with store._read_snapshot() as c:
        return {
            table: [
                dict(row)
                for row in c.execute(
                    "SELECT * FROM "
                    + table
                    + " ORDER BY "
                    + (
                        "session_id,rank"
                        if table.endswith("query_rows")
                        else "kind,id"
                        if table == "documents"
                        else "id"
                    )
                )
            ]
            for table in tables
        }


@pytest.mark.parametrize("empty", [False, True])
def test_empty_and_single_page_validation_is_typed_and_read_only(validation_case, empty):
    v = validation_case
    initial = query(v, query={"sources": ["task"] if empty else ["process"]})
    assert not initial["has_more"] and initial["next_cursor"] is None
    assert len(initial["items"]) == (0 if empty else 1)
    before = snapshot(v.c.store)
    response = validate(v, initial["session_id"])
    assert response.status_code == 200, response.text
    assert response.json() == {
        "session_id": initial["session_id"],
        "identity_version": initial["identity_version"],
        "expires_at": initial["expires_at"],
        "valid": True,
    }
    assert snapshot(v.c.store) == before


def test_sixty_loaded_rows_keep_original_session_and_pagination_after_validation(validation_case):
    v = validation_case
    for _ in range(60):
        add_source(v.c)
    saved = v.client.post(
        "/api/enterprise/work-views",
        json={"version": 0, "idempotency_key": uuid4().hex, "name": "六十条窗口保持", "query": {}},
    )
    assert saved.status_code == 200
    initial = query(v, limit=30)
    assert len(initial["items"]) == 30
    marked = v.client.put(
        "/api/enterprise/work-items/" + initial["items"][0]["id"] + "/personal-priority",
        json={"version": 0, "idempotency_key": uuid4().hex, "priority": "high"},
    )
    assert marked.status_code == 200
    # Rebuild once after the intentional priority mutation; periodic validation
    # below must not create another session or reset its already loaded window.
    initial = query(v, limit=30)
    second = v.client.get(
        "/api/enterprise/work-item-queries/" + initial["session_id"],
        params={"cursor": initial["next_cursor"]},
    )
    assert second.status_code == 200, second.text
    second = second.json()
    loaded = initial["items"] + second["items"]
    assert len(loaded) == len({item["id"] for item in loaded}) == 60
    before = snapshot(v.c.store)
    for _ in range(2):
        response = validate(v, initial["session_id"])
        assert response.status_code == 200, response.text
        assert set(response.json()) == {"session_id", "identity_version", "expires_at", "valid"}
        assert response.json()["session_id"] == initial["session_id"] and response.json()["valid"] is True
    assert snapshot(v.c.store) == before
    last = v.client.get(
        "/api/enterprise/work-item-queries/" + initial["session_id"], params={"cursor": second["next_cursor"]}
    )
    assert last.status_code == 200, last.text
    assert len(last.json()["items"]) == 1 and last.json()["next_cursor"] is None
    assert not {item["id"] for item in loaded}.intersection(item["id"] for item in last.json()["items"])


def test_complete_source_change_new_source_and_acl_revoke_invalidate(validation_case):
    from hive.enterprise.permissions import AccessPolicy

    v = validation_case
    add_source(v.c)
    initial = query(v, limit=1)
    later = v.client.get(
        "/api/enterprise/work-item-queries/" + initial["session_id"],
        params={"cursor": initial["next_cursor"]},
    ).json()["items"][0]
    v.c.processes.act(
        v.c.reviewer,
        later["source_id"],
        {
            "version": later["source_version"],
            "action": "transfer",
            "target_user_id": v.c.owner.user_id,
            "comment": "正式更改未加载后页责任人",
        },
    )
    response = validate(v, initial["session_id"])
    assert response.status_code == 409 and response.json()["detail"]["code"] == "query_invalidated"
    initial = query(v)
    add_source(v.c)  # No worker projection; validation must still see the new native source.
    response = validate(v, initial["session_id"])
    assert response.status_code == 409 and response.json()["detail"]["code"] == "query_invalidated"
    initial = query(v)
    AccessPolicy(v.c.store).save(v.c.owner, "work_case", {"version": 0, "fields": {"details": {"read": []}}})
    response = validate(v, initial["session_id"])
    assert response.status_code == 409 and response.json()["detail"]["code"] == "query_invalidated"


def test_tenant_user_epoch_expiry_fail_closed_and_never_resurrect(validation_case, monkeypatch):
    import hive.enterprise.work_views as module

    v = validation_case
    actual_utc_now = module.utc_now
    initial = query(v)
    missing = validate(v, "missing-session")
    assert missing.status_code == 409 and missing.json()["detail"]["code"] == "query_expired"
    outsider, token = v.c.auth.register(
        "outside-validation@example.test", "validation outside password", "其他租户"
    )
    foreign = v.client.get(
        "/api/enterprise/work-item-queries/" + initial["session_id"] + "/validate",
        headers={
            "Authorization": "Bearer " + token,
            "X-Work-User-Id": outsider.user_id,
            "X-Work-Tenant-Id": outsider.tenant_id,
            "X-Work-Identity-Version": str(outsider.identity_version),
        },
    )
    assert foreign.status_code == 409 and foreign.json() == missing.json()
    _, owner_token = v.c.auth.login(v.c.owner.email, "decimal test password")
    other_user = v.client.get(
        "/api/enterprise/work-item-queries/" + initial["session_id"] + "/validate",
        headers={
            "Authorization": "Bearer " + owner_token,
            "X-Work-User-Id": v.c.owner.user_id,
            "X-Work-Tenant-Id": v.c.owner.tenant_id,
            "X-Work-Identity-Version": str(v.c.owner.identity_version),
        },
    )
    assert other_user.status_code == 409 and other_user.json() == missing.json()
    before = snapshot(v.c.store, include_queries=False)
    monkeypatch.setattr(
        module,
        "utc_now",
        lambda: (datetime.fromisoformat(initial["expires_at"]) + timedelta(seconds=1)).isoformat(),
    )
    expired = validate(v, initial["session_id"])
    assert expired.status_code == 409 and expired.json() == missing.json()
    assert snapshot(v.c.store, include_queries=False) == before
    with v.c.store._read_snapshot() as db:
        assert not db.execute(
            "SELECT id FROM enterprise_work_view_query_sessions WHERE id=?", (initial["session_id"],)
        ).fetchone()
        assert not db.execute(
            "SELECT item_id FROM enterprise_work_view_query_rows WHERE session_id=?", (initial["session_id"],)
        ).fetchone()
    monkeypatch.setattr(module, "utc_now", actual_utc_now)
    # Return to the real clock. An expired session cannot be brought back.
    assert validate(v, initial["session_id"]).json() == missing.json()
    next_query = query(v)
    v.c.auth.set_member_status(
        v.c.owner, v.c.reviewer.user_id, {"version": 0, "enabled": False, "reason": "正式停用"}
    )
    v.c.auth.set_member_status(
        v.c.owner, v.c.reviewer.user_id, {"version": 1, "enabled": True, "reason": "正式重新启用"}
    )
    current, fresh = v.c.auth.login(v.c.reviewer.email, "work centre password")
    wrong_epoch = v.client.get(
        "/api/enterprise/work-item-queries/" + next_query["session_id"] + "/validate",
        headers={
            "Authorization": "Bearer " + fresh,
            "X-Work-Identity-Version": str(current.identity_version),
        },
    )
    assert wrong_epoch.status_code == 409 and wrong_epoch.json() == missing.json()
