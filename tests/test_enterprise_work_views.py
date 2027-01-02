"""Private work queries against real authenticated approval sources and SQL stores."""

import json
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

import pytest
from test_enterprise_decimal import decimal_case as decimal_fixture
from test_enterprise_decimal import decimal_pg_url as postgres_fixture
from test_enterprise_work_items import drain
from test_enterprise_work_items import work_case as work_fixture

from hive.enterprise.work_view_api import install_work_view_routes
from hive.enterprise.work_views import WorkViewError, WorkViewService
from hive.store import AccessError, ConflictError

decimal_case = decimal_fixture
decimal_pg_url = postgres_fixture
work_case = work_fixture


def command(version=0, **fields):
    return {"version": version, "idempotency_key": uuid4().hex, **fields}


def add_approval(c, title="另一个真实人工审批"):
    record = c.records.create(
        c.owner,
        {"object_key": "work_case", "title": title, "scope": "team", "values": {"details": "正式审核资料"}},
    )
    return c.processes.start(
        c.owner,
        {
            "record_id": record["id"],
            "definition_id": c.process["definition_id"],
            "idempotency_key": uuid4().hex,
        },
    )


def test_saved_query_receipt_survives_later_edit(work_case):
    from hive.enterprise.work_views import WorkViewService

    c = work_case
    drain(c)
    service = WorkViewService(c.store, work_items=c.service)
    body = {"version": 0, "idempotency_key": uuid4().hex, "name": "本人审批", "query": {}}
    first = service.create(c.reviewer, body)
    service.edit(
        c.reviewer, first["view_id"], {"version": 1, "idempotency_key": uuid4().hex, "name": "重新命名"}
    )
    assert service.create(c.reviewer, body) == first
    assert service.settings(c.reviewer)["views"][0]["name"] == "重新命名"


def test_cas_name_default_reset_delete_history_and_private_events(work_case):
    c = work_case
    drain(c)
    service = WorkViewService(c.store, work_items=c.service)
    before = len(c.store.events(c.reviewer, limit=1000))
    created = service.create(
        c.reviewer,
        command(
            name="审批截止", query={"sources": ["process"], "responsible_user_ids": [c.reviewer.user_id]}
        ),
    )
    view_id = created["view_id"]
    with pytest.raises(WorkViewError, match="同名"):
        service.create(c.reviewer, command(1, name="审批截止", query={}))
    with pytest.raises(WorkViewError, match="设置已变化"):
        service.edit(c.reviewer, view_id, command(name="过期写入"))
    chosen = service.set_default(c.reviewer, command(1, view_id=view_id))
    assert chosen["default_view_id"] == view_id
    assert service.query(c.reviewer, {})["query"]["sources"] == ["process"]
    edited = service.edit(c.reviewer, view_id, command(2, query={"sources": ["task"]}))
    assert edited["views"][0]["query"]["sources"] == ["task"]
    assert service.reset(c.reviewer, command(3))["default_view_id"] is None
    assert service.query(c.reviewer, {})["query"]["sort"] == "station_due"
    deleted = service.delete(c.reviewer, view_id, command(4))
    assert deleted["views"] == [] and deleted["version"] == 5
    assert [row["action"] for row in service.history(c.reviewer)["items"]] == [
        "create",
        "default",
        "edit",
        "reset",
        "delete",
    ]
    assert len(c.store.events(c.reviewer, limit=1000)) == before


def test_true_concurrent_sql_cas_idempotency_and_conflicting_action_key(work_case):
    c = work_case
    drain(c)
    a = WorkViewService(c.store, work_items=c.service)
    b = WorkViewService(c.store, work_items=c.service)
    body = command(name="未知响应后原请求", query={})
    with ThreadPoolExecutor(2) as pool:
        results = list(pool.map(lambda service: service.create(c.reviewer, body), (a, b)))
    assert results[0] == results[1]
    with pytest.raises(WorkViewError, match="请求键"):
        a.reset(c.reviewer, {"version": 0, "idempotency_key": body["idempotency_key"]})
    with pytest.raises(WorkViewError, match="请求键"):
        a.create(c.reviewer, {**body, "name": "改正文"})

    def edit(name):
        try:
            return a.edit(c.reviewer, results[0]["view_id"], command(1, name=name))
        except ConflictError:
            return "conflict"

    with ThreadPoolExecutor(2) as pool:
        competing = list(pool.map(edit, ("并发甲", "并发乙")))
    assert competing.count("conflict") == 1
    assert WorkViewService(c.store, work_items=c.service).create(c.reviewer, body) == results[0]


def test_actual_source_transfer_completion_acl_and_new_source_invalidate_any_page(work_case):
    from hive.enterprise.permissions import AccessPolicy

    c = work_case
    second = add_approval(c)
    drain(c)
    service = WorkViewService(c.store, work_items=c.service)

    def session():
        result = service.query(c.reviewer, {"limit": 1})
        assert result["has_more"]
        return result

    def invalid(result):
        with pytest.raises(WorkViewError, match="已变化"):
            service.page(c.reviewer, result["session_id"], result["next_cursor"])

    first = session()
    c.processes.act(
        c.reviewer,
        second["id"],
        {
            "version": second["version"],
            "action": "transfer",
            "target_user_id": c.owner.user_id,
            "comment": "正式转交",
        },
    )
    invalid(first)  # Even before worker projection.
    drain(c)
    add_approval(c)
    drain(c)
    first = session()
    c.processes.act(
        c.reviewer,
        c.process["id"],
        {"version": c.process["version"], "action": "approve", "comment": "正式完成"},
    )
    invalid(first)
    add_approval(c)
    drain(c)
    first = session()
    AccessPolicy(c.store).save(c.owner, "work_case", {"version": 0, "fields": {"details": {"read": []}}})
    invalid(first)
    assert service.query(c.reviewer, {})["items"] == []


def test_global_order_over_200_real_sources_dates_priority_and_no_cap(work_case):
    import psutil

    c = work_case
    started = time.perf_counter()
    for index in range(214):
        add_approval(c, f"真实审批 {index:03}")
    # Drain through native projection, not by inserting fabricated approved facts.
    for _ in range(12):
        c.service.tick(limit=1000)
    service = WorkViewService(c.store, work_items=c.service)
    initial = service.query(c.owner, {"limit": 100})
    ids = [item["id"] for item in initial["items"]]
    page = initial
    while page["has_more"]:
        page = service.page(c.owner, page["session_id"], page["next_cursor"])
        ids.extend(item["id"] for item in page["items"])
    assert len(ids) == 215 and len(set(ids)) == 215
    # Put the lowest deadlines on IDs beyond the old 200-row scan boundary.
    for item_id, due in (
        (ids[-1], "2026-11-01T01:30:00-05:00"),
        (ids[-2], "2026-11-01T01:30:00-04:00"),
        (ids[-3], "2026-11-01T05:30:00Z"),
    ):
        item = c.service.get(c.owner, item_id)
        c.service.schedule(
            c.owner,
            item_id,
            {
                "version": item["version"],
                "source_version": item["source_version"],
                "idempotency_key": uuid4().hex,
                "due_at": due,
                "timezone": "America/New_York",
                "reason": "两个明确DST偏移均保留",
            },
        )
    rss_before = psutil.Process().memory_info().rss
    began = time.perf_counter()
    page = service.query(c.owner, {"limit": 37})
    query_seconds = time.perf_counter() - began
    ordered = list(page["items"])
    page_seconds = []
    while page["has_more"]:
        page_started = time.perf_counter()
        page = service.page(c.owner, page["session_id"], page["next_cursor"])
        page_seconds.append(time.perf_counter() - page_started)
        ordered.extend(page["items"])
    with c.store._connect() as db:
        rank_rows = db.execute(
            "SELECT COUNT(*) AS n FROM enterprise_work_view_query_rows WHERE session_id=?",
            (page["session_id"],),
        ).fetchone()["n"]
    rss_after = psutil.Process().memory_info().rss
    assert len(ordered) == 215
    assert [item["id"] for item in ordered[:2]] == sorted(ids[-3:-1])
    assert ordered[2]["id"] == ids[-1]
    assert all(item["station_due_at"] is None for item in ordered[3:])
    filtered = service.query(
        c.owner,
        {
            "query": {
                "sources": ["process"],
                "responsible_user_ids": [c.reviewer.user_id],
                "due_from": "2026-11-01T05:30:00Z",
                "due_before": "2026-11-01T06:30:00Z",
                "undated": "exclude",
            }
        },
    )
    assert len(filtered["items"]) == 2
    # A late page changed after page 1 invalidates the whole session.
    stale = service.query(c.owner, {"limit": 1})
    late = c.service.get(c.owner, ids[0])
    c.service.schedule(
        c.owner,
        ids[0],
        {
            "version": late["version"],
            "source_version": late["source_version"],
            "idempotency_key": uuid4().hex,
            "due_at": "2026-10-01T00:00:00Z",
            "reason": "后页期限正式更改",
        },
    )
    with pytest.raises(WorkViewError, match="已变化"):
        service.page(c.owner, stale["session_id"], stale["next_cursor"])
    assert service.query(c.owner, {"limit": 1})["items"][0]["id"] == ids[0]
    snapshot = c.store.get("enterprise_processes", c.process["id"], c.owner)
    marked = service.priority(c.owner, ids[1], command(priority="urgent"))
    assert marked["version"] == 1
    priority_sorted = service.query(c.owner, {"query": {"sort": "personal_priority"}})["items"]
    assert priority_sorted[4]["id"] == ids[1]
    assert all(item["station_due_at"] is not None for item in priority_sorted[:4])
    assert c.store.get("enterprise_processes", c.process["id"], c.owner) == snapshot
    assert service.query(c.owner, {"query": {"sort": "source_due"}})["items"][0]["source_due_at"] is None
    path = Path("output/work-views-backend-v1")
    path.mkdir(parents=True, exist_ok=True)
    backend = "postgres" if hasattr(c.store, "pool") else "sqlite"
    (path / f"performance-{backend}.json").write_text(
        json.dumps(
            {
                "backend": backend,
                "real_approval_items": len(ordered),
                "page_size": 37,
                "initial_query_seconds": query_seconds,
                "continuation_page_seconds": page_seconds,
                "rank_rows": rank_rows,
                "process_rss_before_bytes": rss_before,
                "process_rss_after_bytes": rss_after,
                "whole_test_seconds": time.perf_counter() - started,
                "strategy": "O(N) complete reauthorization per page, per-session SQL rank rows",
                "no_total_limit": True,
            },
            indent=2,
        ),
        encoding="utf-8",
    )


def test_identity_epoch_isolation_ttl_cursor_and_unavailable_responsible(work_case):
    c = work_case
    add_approval(c)
    drain(c)
    service = WorkViewService(c.store, work_items=c.service)
    original = service.create(c.reviewer, command(name="停用前私有视图", query={}))
    first = service.query(c.reviewer, {"limit": 1})
    outsider, _ = c.auth.register("outsider-views@example.test", "private work views password", "其他租户")
    assert service.settings(outsider)["views"] == []
    assert service.settings(c.owner)["views"] == []
    with pytest.raises(WorkViewError):
        service.page(c.owner, first["session_id"], first["next_cursor"])
    with pytest.raises(WorkViewError):
        service.page(outsider, first["session_id"], first["next_cursor"])
    with pytest.raises(WorkViewError, match="游标"):
        service.page(c.reviewer, first["session_id"], "invalid")
    another = service.query(c.reviewer, {"limit": 1})
    with pytest.raises(WorkViewError, match="游标"):
        service.page(c.reviewer, another["session_id"], first["next_cursor"])
    with c.store._transaction() as db:
        db.execute(
            "UPDATE enterprise_work_view_query_sessions SET expires_at=? WHERE id=?",
            ((datetime.now(UTC) - timedelta(seconds=1)).isoformat(), first["session_id"]),
        )
    with pytest.raises(WorkViewError, match="过期"):
        service.page(c.reviewer, first["session_id"], first["next_cursor"])
    with c.store._connect() as db:
        assert not db.execute(
            "SELECT item_id FROM enterprise_work_view_query_rows WHERE session_id=?", (first["session_id"],)
        ).fetchone()
    c.auth.set_member_status(
        c.owner, c.reviewer.user_id, {"version": 0, "enabled": False, "reason": "正式停用"}
    )
    with pytest.raises(AccessError):
        service.settings(c.reviewer)
    with pytest.raises(WorkViewError, match="责任人成员已失效"):
        service.create(
            c.owner, command(name="失效责任人条件", query={"responsible_user_ids": [c.reviewer.user_id]})
        )
    c.auth.set_member_status(
        c.owner, c.reviewer.user_id, {"version": 1, "enabled": True, "reason": "重新启用"}
    )
    current = c.store.principal(c.reviewer.user_id)
    assert service.settings(current)["version"] == 0 and service.settings(current)["views"] == []
    assert service.history(current)["items"] == []
    assert original["identity_version"] != current.identity_version


def test_priority_replay_does_not_cross_formal_stage_and_responsible_is_not_owner(work_case):
    c = work_case
    drain(c)
    service = WorkViewService(c.store, work_items=c.service)
    item = service.query(c.owner, {})["items"][0]
    assert item["responsible_user_ids"] == [c.reviewer.user_id]
    assert item["recipient_id"] == c.owner.user_id
    body = command(priority="high")
    receipt = service.priority(c.owner, item["id"], body)
    assert service.priority(c.owner, item["id"], body) == receipt
    service.priority(c.owner, item["id"], command(1, priority="low"))
    assert service.priority(c.owner, item["id"], body) == receipt
    c.processes.act(
        c.reviewer,
        c.process["id"],
        {
            "version": c.process["version"],
            "action": "transfer",
            "target_user_id": c.owner.user_id,
            "comment": "正式重新分配",
        },
    )
    with pytest.raises(WorkViewError, match="阶段已失效"):
        service.priority(c.owner, item["id"], body)
    drain(c)
    new = service.query(c.owner, {})["items"][0]
    assert new["id"] != item["id"] and new["personal_priority"] == "none"
    assert new["responsible_user_ids"] == [c.owner.user_id]


def test_http_structured_errors_strict_models_and_legacy_list(work_case):
    from fastapi import FastAPI, Header
    from fastapi.testclient import TestClient
    from pydantic import ValidationError

    from hive.enterprise.work_view_models import ViewCreate, WorkQuery

    c = work_case
    drain(c)
    app = FastAPI()

    def principal(authorization: str = Header()):
        return c.auth.authenticate(authorization.removeprefix("Bearer "))

    install_work_view_routes(app, c.store, None, principal)
    _, token = c.auth.login(c.reviewer.email, "work centre password")
    with TestClient(app, headers={"Authorization": "Bearer " + token}) as client:
        client.headers["X-Work-Identity-Version"] = str(c.reviewer.identity_version)
        client.headers["X-Work-User-Id"] = c.reviewer.user_id
        client.headers["X-Work-Tenant-Id"] = c.reviewer.tenant_id
        body = command(name="HTTP实际保存", query={})
        receipt = client.post("/api/enterprise/work-views", json=body)
        assert receipt.status_code == 200, receipt.text
        switched = client.post(
            "/api/enterprise/work-views",
            json=command(name="旧用户请求"),
            headers={"X-Work-User-Id": c.owner.user_id},
        )
        assert switched.status_code == 409 and switched.json()["detail"]["code"] == "identity_changed"
        switched_tenant = client.post(
            "/api/enterprise/work-views",
            json=command(name="旧团队请求"),
            headers={"X-Work-Tenant-Id": "another-tenant"},
        )
        assert (
            switched_tenant.status_code == 409
            and switched_tenant.json()["detail"]["code"] == "identity_changed"
        )
        assert (
            client.get("/api/enterprise/work-view-options").json()["identity_version"]
            == c.reviewer.identity_version
        )
        assert (
            client.post("/api/enterprise/work-item-queries", json={}).json()["identity_version"]
            == c.reviewer.identity_version
        )
        assert client.post("/api/enterprise/work-views", json=body).json() == receipt.json()
        conflict = client.patch(
            "/api/enterprise/work-views/" + receipt.json()["view_id"], json=command(name="冲突")
        )
        assert conflict.status_code == 409 and conflict.json()["detail"]["code"] == "version_conflict"
        assert (
            client.post("/api/enterprise/work-item-queries", json={"query": {"sql": "SELECT *"}}).status_code
            == 422
        )
        assert client.post("/api/enterprise/work-item-queries", json={}).status_code == 200
        fixture = {
            "protocol": "actual_private_work_view_http_v1",
            "backend": "postgres" if hasattr(c.store, "pool") else "sqlite",
            "settings": client.get("/api/enterprise/work-views").json(),
            "options": client.get("/api/enterprise/work-view-options").json(),
            "query_result": client.post("/api/enterprise/work-item-queries", json={}).json(),
            "create_receipt": receipt.json(),
            "version_conflict": conflict.json(),
            "no_credentials": True,
            "source": "Synthetic genuine Auth + RecordService + ProcessService transactions and HTTP",
        }
        output = Path("output/work-views-backend-v1")
        output.mkdir(parents=True, exist_ok=True)
        (output / ("http-" + fixture["backend"] + ".json")).write_text(
            json.dumps(fixture, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        c.auth.set_member_status(
            c.owner, c.reviewer.user_id, {"version": 0, "enabled": False, "reason": "代际请求头正式停用"}
        )
        c.auth.set_member_status(
            c.owner, c.reviewer.user_id, {"version": 1, "enabled": True, "reason": "代际请求头正式重启"}
        )
        current, fresh = c.auth.login(c.reviewer.email, "work centre password")
        client.headers["Authorization"] = "Bearer " + fresh
        stale_frame = client.post("/api/enterprise/work-views", json=body)
        assert stale_frame.status_code == 409 and stale_frame.json()["detail"]["code"] == "identity_changed"
        assert WorkViewService(c.store).settings(current)["version"] == 0
        client.headers["X-Work-Identity-Version"] = str(current.identity_version)
        assert client.post("/api/enterprise/work-views", json=body).status_code == 200
    _, legacy_token = c.auth.login(c.reviewer.email, "work centre password")
    assert (
        c.client.get(
            "/api/enterprise/work-items?limit=1", headers={"Authorization": "Bearer " + legacy_token}
        ).status_code
        == 200
    )
    for query in (
        {"due_from": "2026-11-01T01:30:00", "timezone": "America/New_York"},
        {"timezone": "+08:00"},
        {"sources": ["unknown"]},
        {"due_from": "2026-11-01T06:00:00Z", "due_before": "2026-11-01T05:00:00Z"},
    ):
        with pytest.raises(ValidationError):
            WorkQuery.model_validate(query)
    for version in (True, -1, "0"):
        with pytest.raises(ValidationError):
            ViewCreate.model_validate(
                {"name": "错误版本", "query": {}, "version": version, "idempotency_key": "bad"}
            )


def test_real_fulfillment_acceptance_reversal_and_source_due_are_independent(decimal_case):
    from test_enterprise_fulfillment import build_case

    from hive.enterprise.work_items import WorkItemService

    c = build_case(decimal_case[0])
    chain = c.chain()
    other = c.chain()
    plan = c.service.create(c.owner, chain["project"]["id"], c.body(chain, assignee=c.member))["plan"]
    c.service.create(c.owner, other["project"]["id"], c.body(other, assignee=c.member))
    work = WorkItemService(c.store)
    for _ in range(5):
        work.tick(limit=1000)
    service = WorkViewService(c.store, work_items=work)
    first = service.query(c.owner, {"limit": 1})
    all_items = service.query(c.owner, {})["items"]
    item = next(item for item in all_items if item["source_id"] == plan["id"])
    assert item["responsible_user_ids"] == [c.member.user_id]
    assert item["source_due_at"] == plan["deadline_at"]
    work.schedule(
        c.owner,
        item["id"],
        {
            "version": item["version"],
            "source_version": item["source_version"],
            "idempotency_key": uuid4().hex,
            "due_at": "2026-12-31T23:59:00+08:00",
            "reason": "显式个人工作站SLA独立于原业务期限",
        },
    )
    with pytest.raises(WorkViewError, match="已变化"):
        service.page(c.owner, first["session_id"], first["next_cursor"])
    item = next(item for item in service.query(c.owner, {})["items"] if item["source_id"] == plan["id"])
    assert item["station_due_at"] != item["source_due_at"]
    service.priority(c.owner, item["id"], command(priority="urgent"))
    stale = service.query(c.owner, {"limit": 1})
    acceptance = c.accept(chain)
    c.service.tick()
    with pytest.raises(WorkViewError, match="已变化"):
        service.page(c.owner, stale["session_id"], stale["next_cursor"])
    for _ in range(5):
        work.tick(limit=1000)
    assert len(service.query(c.owner, {})["items"]) == 1
    stale = service.query(c.owner, {"limit": 1, "query": {"state": "all"}})
    c.revenue.reverse(
        c.owner,
        "acceptance",
        acceptance["id"],
        {
            "version": c.store.get("enterprise_records", chain["deliverable"]["id"], c.owner)["version"],
            "idempotency_key": uuid4().hex,
            "reason": "真实物理验收原件显式冲销",
        },
    )
    c.service.tick()
    with pytest.raises(WorkViewError, match="已变化"):
        service.page(c.owner, stale["session_id"], stale["next_cursor"])
    reopened = next(item for item in service.query(c.owner, {})["items"] if item["source_id"] == plan["id"])
    assert reopened["id"] != item["id"] and reopened["personal_priority"] == "none"
    assert reopened["source_status"] == "completion_invalidated"


def test_explicit_member_and_new_source_invalidate_old_query_before_tick(work_case):
    c = work_case
    add_approval(c)
    drain(c)
    service = WorkViewService(c.store, work_items=c.service)
    saved_body = command(name="原代际责任人", query={"responsible_user_ids": [c.reviewer.user_id]})
    saved = service.create(c.owner, saved_body)
    stale = service.query(c.reviewer, {"limit": 1})
    add_approval(c)
    with c.store._connect() as db:
        prior_owner_items = [
            dict(row)
            for row in db.execute(
                "SELECT * FROM enterprise_work_items WHERE recipient_id=?", (c.owner.user_id,)
            )
        ]
        prior_notifications = [
            dict(row) for row in db.execute("SELECT * FROM enterprise_work_notifications ORDER BY id")
        ]
    with pytest.raises(WorkViewError, match="已变化"):
        service.page(c.reviewer, stale["session_id"], stale["next_cursor"])
    assert len(service.query(c.reviewer, {})["items"]) == 3
    with c.store._connect() as db:
        assert [
            dict(row)
            for row in db.execute(
                "SELECT * FROM enterprise_work_items WHERE recipient_id=?", (c.owner.user_id,)
            )
        ] == prior_owner_items
        assert [
            dict(row) for row in db.execute("SELECT * FROM enterprise_work_notifications ORDER BY id")
        ] == prior_notifications
    stale = service.query(c.owner, {"limit": 1})
    c.auth.set_member_status(
        c.owner, c.reviewer.user_id, {"version": 0, "enabled": False, "reason": "责任人成员正式停用"}
    )
    with pytest.raises(WorkViewError, match="已变化"):
        service.page(c.owner, stale["session_id"], stale["next_cursor"])
    c.auth.set_member_status(
        c.owner, c.reviewer.user_id, {"version": 1, "enabled": True, "reason": "明确重新启用责任人"}
    )
    assert service.settings(c.owner)["views"][0]["needs_adjustment"] is True
    with pytest.raises(WorkViewError, match="代际已变化"):
        service.query(c.owner, {"view_id": saved["view_id"]})
    with pytest.raises(WorkViewError, match="代际已变化"):
        service.create(c.owner, saved_body)
    service.edit(c.owner, saved["view_id"], command(1, query={"responsible_user_ids": [c.reviewer.user_id]}))
    assert service.settings(c.owner)["views"][0]["needs_adjustment"] is False


@pytest.mark.asyncio
async def test_personal_priority_does_not_modify_actual_task_scheduler(decimal_case, tmp_path):
    from hive.auth import SecretVault
    from hive.models import Decision, TaskCreate
    from hive.runtime import Runtime

    store, owner, _ = decimal_case
    runtime = Runtime(store, SecretVault(tmp_path), tmp_path)
    task = runtime.create_task(owner, TaskCreate(title="真实人工补充", goal="本人须明确验收范围"))
    task = runtime.claim(owner, task["id"])
    await runtime.apply(owner, task, Decision(action="help", help_kind="scope", summary="请本人明确原件范围"))
    work = runtime.enterprise_work_items
    for _ in range(5):
        work.tick(limit=1000)
    service = WorkViewService(store, work_items=work)
    item = service.query(owner, {})["items"][0]
    before = store.get("tasks", task["id"], owner)
    service.priority(owner, item["id"], command(priority="urgent"))
    assert store.get("tasks", task["id"], owner) == before
    assert (
        service.query(owner, {"query": {"sources": ["task"], "sort": "personal_priority"}})["items"][0][
            "personal_priority"
        ]
        == "urgent"
    )


def test_hidden_native_source_does_not_affect_private_authorized_cursor(work_case):
    c = work_case
    add_approval(c)
    hidden_definition = c.processes.create_definition(
        c.owner,
        {
            "name": "私有审核本人",
            "object_key": "work_case",
            "nodes": [
                {"id": "review", "type": "approval", "assignee_ids": [c.owner.user_id], "next": "end"},
                {"id": "end", "type": "end"},
            ],
        },
    )
    record = c.records.create(
        c.owner,
        {
            "object_key": "work_case",
            "title": "不应影响他人分页的私有标题",
            "scope": "private",
            "values": {"details": "私有原件"},
        },
    )
    hidden = c.processes.start(
        c.owner,
        {"record_id": record["id"], "definition_id": hidden_definition["id"], "idempotency_key": uuid4().hex},
    )
    service = WorkViewService(c.store, work_items=c.service)
    first = service.query(c.reviewer, {"limit": 1})
    assert first["has_more"]
    c.processes.act(
        c.owner,
        hidden["id"],
        {"version": hidden["version"], "action": "approve", "comment": "正式批准私有原件"},
    )
    next_page = service.page(c.reviewer, first["session_id"], first["next_cursor"])
    assert len(next_page["items"]) == 1
    assert next_page["items"][0]["source_id"] != hidden["id"]


def test_fresh_escalation_projects_only_current_user_without_notifications(work_case):
    c = work_case
    c.processes.act(
        c.reviewer,
        c.process["id"],
        {
            "version": c.process["version"],
            "action": "transfer",
            "target_user_id": c.owner.user_id,
            "comment": "正式交还所有者",
        },
    )
    drain(c)
    item = c.service.list(c.owner)["items"][0]
    c.service.schedule(
        c.owner,
        item["id"],
        {
            "version": item["version"],
            "source_version": item["source_version"],
            "idempotency_key": uuid4().hex,
            "due_at": (datetime.now(UTC) - timedelta(hours=2)).isoformat(),
            "reason": "明确站内升级给实际前参与人",
            "escalate_after_minutes": 30,
            "escalate_user_ids": [c.reviewer.user_id],
        },
    )
    with c.store._connect() as db:
        prior_owner = [
            dict(row)
            for row in db.execute(
                "SELECT * FROM enterprise_work_items WHERE recipient_id=? ORDER BY id", (c.owner.user_id,)
            )
        ]
        prior_notifications = [
            dict(row) for row in db.execute("SELECT * FROM enterprise_work_notifications ORDER BY id")
        ]
    service = WorkViewService(c.store, work_items=c.service)
    current = service.query(c.reviewer, {})["items"]
    assert len(current) == 1 and current[0]["recipient_role"] == "escalation"
    assert current[0]["responsible_user_ids"] == [c.owner.user_id] and current[0]["actions"] == []
    with c.store._connect() as db:
        assert [
            dict(row)
            for row in db.execute(
                "SELECT * FROM enterprise_work_items WHERE recipient_id=? ORDER BY id", (c.owner.user_id,)
            )
        ] == prior_owner
        assert [
            dict(row) for row in db.execute("SELECT * FROM enterprise_work_notifications ORDER BY id")
        ] == prior_notifications


def test_real_reconciliation_preserves_origin_iana_zone_and_utc_due(decimal_case):
    from test_enterprise_fulfillment import build_case

    from hive.enterprise.apps import APP_BY_KEY
    from hive.enterprise.reconciliation import ReconciliationService
    from hive.enterprise.work_items import WorkItemService

    c = build_case(decimal_case[0])
    c.records.install(c.owner, APP_BY_KEY["finance"])
    chain = c.chain()
    acceptance = c.accept(chain)
    receivable, _ = c.create(
        "receivable",
        {
            "counterparty": chain["customer"]["values"]["company_name"],
            "amount": "1000",
            "currency": "CNY",
            "due_date": "2026-11-01",
        },
    )
    c.revenue.recognize_receivable(
        c.owner,
        receivable["id"],
        {
            "version": c.store.get("enterprise_records", receivable["id"], c.owner)["version"],
            "idempotency_key": uuid4().hex,
            "acceptance_id": acceptance["id"],
            "recognized_date": "2026-11-01",
            "evidence": "正式核对物理交付原件",
        },
    )
    reconciliation = ReconciliationService(c.store, c.materials, c.revenue)
    case = reconciliation.scan(
        c.owner,
        {
            "record_id": receivable["id"],
            "as_of": "2026-11-02",
            "timezone": "America/New_York",
            "idempotency_key": uuid4().hex,
        },
    )["cases"][0]
    original = c.store.get("enterprise_reconciliation_cases", case["id"], c.owner)
    work = WorkItemService(c.store)
    work.sources.reconciliation = reconciliation
    with c.store._transaction() as db:
        source = work.sources.read(db, c.owner, "reconciliation", case["id"])
    assert source["timezone"] == "America/New_York"
    assert datetime.fromisoformat(source["due_at"]) == datetime(2026, 11, 2, 4, 59, 59, tzinfo=UTC)
    service = WorkViewService(c.store, work_items=work)
    item = service.query(c.owner, {"query": {"sources": ["reconciliation"], "sort": "source_due"}})["items"][
        0
    ]
    assert item["source_id"] == case["id"]
    assert (
        item["source_timezone"]
        == item["station_timezone"]
        == item["schedule"]["timezone"]
        == "America/New_York"
    )
    assert item["source_due_at"] == source["due_at"]
    assert item["responsible_user_ids"] == [c.owner.user_id]
    assert c.store.get("enterprise_reconciliation_cases", case["id"], c.owner) == original


def test_future_escalation_with_closed_history_invalidates_cursor_at_threshold(work_case, monkeypatch):
    import hive.enterprise.work_views as module

    c = work_case
    add_approval(c)
    add_approval(c)
    drain(c)  # Persist the real prior assignment before its formal transfer.
    c.processes.act(
        c.reviewer,
        c.process["id"],
        {
            "version": c.process["version"],
            "action": "transfer",
            "target_user_id": c.owner.user_id,
            "comment": "形成前责任人历史事项",
        },
    )
    drain(c)
    baseline = datetime.now(UTC)

    class Clock(datetime):
        instant = baseline

        @classmethod
        def now(cls, tz=None):
            return cls.instant.astimezone(tz) if tz else cls.instant.replace(tzinfo=None)

    monkeypatch.setattr(module, "datetime", Clock)
    item = c.service.list(c.owner)["items"]
    target = next(item for item in item if item["source_id"] == c.process["id"])
    c.service.schedule(
        c.owner,
        target["id"],
        {
            "version": target["version"],
            "source_version": target["source_version"],
            "idempotency_key": uuid4().hex,
            "due_at": (baseline + timedelta(minutes=1)).isoformat(),
            "reason": "未来明确升级阈值",
            "escalate_after_minutes": 1,
            "escalate_user_ids": [c.reviewer.user_id],
        },
    )
    service = WorkViewService(c.store, work_items=c.service)
    first = service.query(c.reviewer, {"limit": 1})
    assert first["has_more"]
    Clock.instant = baseline + timedelta(minutes=3)
    with pytest.raises(WorkViewError, match="已变化"):
        service.page(c.reviewer, first["session_id"], first["next_cursor"])
    fresh = service.query(c.reviewer, {})["items"]
    assert len(fresh) == 3 and any(item["recipient_role"] == "escalation" for item in fresh)


def test_background_tick_cleans_only_expired_query_storage_and_api_reuses_runtime(work_case):
    from types import SimpleNamespace

    from fastapi import FastAPI

    c = work_case
    add_approval(c)
    drain(c)
    service = WorkViewService(c.store, work_items=c.service)
    service.create(c.reviewer, command(name="维护须保留的私有设置", query={}))
    first = service.query(c.reviewer, {"limit": 1})
    service.priority(c.reviewer, first["items"][0]["id"], command(priority="high"))
    source_before = c.store.get("enterprise_processes", c.process["id"], c.owner)
    preserved = [
        "enterprise_work_view_preferences",
        "enterprise_work_view_priorities",
        "enterprise_work_view_commands",
        "enterprise_work_items",
        "enterprise_work_notifications",
    ]
    with c.store._transaction() as db:
        db.execute(
            "UPDATE enterprise_work_view_query_sessions SET expires_at=? WHERE id=?",
            ((datetime.now(UTC) - timedelta(seconds=1)).isoformat(), first["session_id"]),
        )
        before = {
            table: sorted(
                [dict(row) for row in db.execute(f"SELECT * FROM {table}")], key=lambda row: row["id"]
            )
            for table in preserved
        }
    assert service.tick() == {"sessions": 1, "rows": 2}
    assert service.tick() == {"sessions": 0, "rows": 0}
    with c.store._connect() as db:
        assert not db.execute(
            "SELECT id FROM enterprise_work_view_query_sessions WHERE id=?", (first["session_id"],)
        ).fetchone()
        assert not db.execute(
            "SELECT item_id FROM enterprise_work_view_query_rows WHERE session_id=?", (first["session_id"],)
        ).fetchone()
        assert {
            table: sorted(
                [dict(row) for row in db.execute(f"SELECT * FROM {table}")], key=lambda row: row["id"]
            )
            for table in preserved
        } == before
    assert c.store.get("enterprise_processes", c.process["id"], c.owner) == source_before
    with pytest.raises(WorkViewError, match="过期"):
        service.page(c.reviewer, first["session_id"], first["next_cursor"])
    app = FastAPI()
    app.state.enterprise_work_items = c.service
    runtime = SimpleNamespace(enterprise_work_views=service)
    installed = install_work_view_routes(app, c.store, runtime, lambda: c.reviewer)
    assert installed is service and runtime.enterprise_work_views is service and installed.work is c.service
