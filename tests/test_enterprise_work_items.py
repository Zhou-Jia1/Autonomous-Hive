"""Real source transactions; no Model or external delivery is called."""
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi import FastAPI, Header
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient
from pydantic import ValidationError
from test_enterprise_decimal import decimal_case as decimal_fixture
from test_enterprise_decimal import decimal_pg_url as postgres_fixture

from hive.auth import Auth
from hive.enterprise.processes import ProcessService, install_process_routes
from hive.enterprise.work_item_api import install_work_item_routes
from hive.enterprise.work_item_models import NotificationRead, WorkSchedule
from hive.enterprise.work_items import WorkItemService
from hive.store import AccessError, ConflictError, NotFoundError

decimal_case = decimal_fixture
decimal_pg_url = postgres_fixture


@pytest.fixture
def work_case(decimal_case):
    store, owner, records = decimal_case
    auth = Auth(store)
    reviewer, session = auth.register("review@work.test", "work centre password", "审核人", invite_token=auth.invite(owner))
    records.publish_schema(owner, {"key": "work_case", "name": "实际审批业务", "fields": [
        {"key": "details", "label": "业务资料", "type": "string"}]})
    processes = ProcessService(store, None)
    definition = processes.create_definition(owner, {"name": "真实本人审核", "object_key": "work_case", "nodes": [
        {"id": "review", "type": "approval", "assignee_ids": [reviewer.user_id], "next": "end"},
        {"id": "end", "type": "end"}]})
    record = records.create(owner, {"object_key": "work_case", "title": "唯一工作业务标题", "scope": "team", "values": {"details": "须完整字段读取"}})
    process = processes.start(owner, {"record_id": record["id"], "definition_id": definition["id"], "idempotency_key": uuid4().hex})
    service = WorkItemService(store)
    app = FastAPI()

    def principal(authorization: str = Header()):
        return auth.authenticate(authorization.removeprefix("Bearer "))

    for error, code in ((AccessError, 403), (NotFoundError, 404), (ConflictError, 409), (ValueError, 400)):
        app.add_exception_handler(error, lambda request, exc, code=code: JSONResponse({"detail": str(exc)}, status_code=code))
    install_work_item_routes(app, store, None, principal)
    install_process_routes(app, store, None, principal)
    client = TestClient(app, headers={"Authorization": "Bearer " + session})
    yield SimpleNamespace(store=store, owner=owner, reviewer=reviewer, records=records, auth=auth,
                          processes=processes, process=process, record=record, service=service, client=client)
    client.close()


def drain(c, now=None):
    for _ in range(5):
        c.service.tick(now=now, limit=1000)


def test_actual_approval_http_notification_read_is_not_business_completion(work_case):
    c = work_case
    drain(c)
    response = c.client.get("/api/enterprise/work-items")
    assert response.status_code == 200, response.text
    item = response.json()["items"][0]
    assert item["title"] == c.record["title"] and item["actions"] == ["approve", "reject", "transfer"]
    notices = c.client.get("/api/enterprise/work-notifications").json()["items"]
    assert len(notices) == 1
    notice = notices[0]
    import hashlib
    import json
    from pathlib import Path

    fixture = {"protocol": "actual_work_item_http_fixture_v1", "backend": "postgres" if hasattr(c.store, "pool") else "sqlite",
               "work_items": response.json(), "detail": c.client.get('/api/enterprise/work-items/' + item["id"]).json(),
               "notifications": {"items": notices, "next_cursor": None, "has_more": False, "count_is_total": False},
               "no_credentials": True, "source": "real synthetic RecordService/ProcessService + authenticated HTTP"}
    path = Path("output/work-items-http-fixtures")
    path.mkdir(parents=True, exist_ok=True)
    raw = json.dumps(fixture, ensure_ascii=False, indent=2).encode("utf-8")
    (path / (fixture["backend"] + ".json")).write_bytes(raw)
    (path / (fixture["backend"] + ".sha256")).write_text(hashlib.sha256(raw).hexdigest(), encoding="ascii")
    body = {"version": notice["version"], "idempotency_key": uuid4().hex}
    read = c.client.post(f'/api/enterprise/work-notifications/{notice["id"]}/read', json=body)
    assert read.status_code == 200, read.text
    assert read.json()["business_completed"] is False
    assert c.client.post(f'/api/enterprise/work-notifications/{notice["id"]}/read', json=body).json()["replayed"]
    assert c.processes.get(c.reviewer, c.process["id"])["status"] == "waiting_approval"
    actual = c.client.post(item["action_endpoint"], json={"version": item["source_version"], "action": "approve", "comment": "本人核对原资料批准"})
    assert actual.status_code == 200, actual.text
    assert actual.json()["status"] == "completed"
    drain(c)
    assert c.client.get("/api/enterprise/work-items").json()["items"] == []
    assert c.client.get("/api/enterprise/work-items?state=closed").json()["items"][0]["completion_authority"] == "source_api"
    assert c.records.get(c.owner, c.record["id"])["status"] == "approved"


def test_source_transfer_removes_old_recipient_and_creates_new_actual_assignment(work_case):
    c = work_case
    drain(c)
    old = c.service.list(c.reviewer)["items"][0]
    # The original explicit transfer is the business source of responsibility.
    c.processes.act(c.reviewer, c.process["id"], {"version": c.process["version"], "action": "transfer",
                    "target_user_id": c.owner.user_id, "comment": "正式交接给当前有效所有者复核"})
    drain(c)
    assert c.service.list(c.reviewer)["items"] == []
    assert c.service.get(c.reviewer, old["id"])["state"] == "closed"
    current = c.service.list(c.owner)["items"]
    assert len(current) == 1 and current[0]["recipient_id"] == c.owner.user_id


def test_sla_due_dedup_restart_cas_and_actual_owner_only(work_case):
    c = work_case
    # Transfer through the real service so the source owner is also responsible.
    c.processes.act(c.reviewer, c.process["id"], {"version": c.process["version"], "action": "transfer",
                    "target_user_id": c.owner.user_id, "comment": "发起人负责正式复核"})
    now = datetime.now(UTC)
    drain(c, now)
    item = c.service.list(c.owner)["items"][0]
    body = {"version": item["version"], "source_version": item["source_version"], "idempotency_key": uuid4().hex,
            "due_at": (now + timedelta(minutes=30)).isoformat(), "reason": "真实站内一小时内处理要求"}
    assert c.service.schedule(c.owner, item["id"], body)["replayed"] is False
    assert c.service.schedule(c.owner, item["id"], body)["replayed"] is True
    with pytest.raises(ConflictError):
        c.service.schedule(c.owner, item["id"], {**body, "reason": "不同请求"})
    c.service = WorkItemService(c.store)
    drain(c, now)
    assert sorted(n["phase"] for n in c.service.notifications(c.owner)["items"]) == ["assigned", "due_soon"]
    drain(c, now + timedelta(minutes=31))
    drain(c, now + timedelta(minutes=32))
    assert sorted(n["phase"] for n in c.service.notifications(c.owner)["items"]) == ["assigned", "due_soon", "overdue"]
    assert c.processes.get(c.owner, c.process["id"])["status"] == "waiting_approval"


def test_disabled_recipient_does_not_read_or_get_new_notifications(work_case):
    c = work_case
    drain(c)
    item = c.service.list(c.reviewer)["items"][0]
    with c.store._connect() as db:
        before = db.execute("SELECT COUNT(*) AS n FROM enterprise_work_notifications").fetchone()["n"]
    c.auth.set_member_status(c.owner, c.reviewer.user_id, {"version": 0, "enabled": False, "reason": "实际停用测试"})
    drain(c, datetime.now(UTC) + timedelta(days=3))
    assert c.client.get("/api/enterprise/work-items").status_code == 403
    with pytest.raises(AccessError):
        c.service.get(c.reviewer, item["id"])
    with c.store._connect() as db:
        assert db.execute("SELECT COUNT(*) AS n FROM enterprise_work_notifications").fetchone()["n"] == before
    c.auth.set_member_status(c.owner, c.reviewer.user_id, {"version": 1, "enabled": True, "reason": "重新启用不复活旧事项"})
    current = c.store.principal(c.reviewer.user_id)
    # New activity on the same assignment must not resurrect its former epoch.
    with c.store._transaction() as db:
        c.store._event(db, c.owner, None, "doc.changed", {}, source_kind="enterprise_processes", source_id=c.process["id"])
    drain(c, datetime.now(UTC) + timedelta(days=5))
    assert c.service.list(current)["items"] == []
    assert c.service.notifications(current)["items"] == []


def test_current_full_field_acl_and_other_tenant_cursors_do_not_expose_history(work_case):
    from hive.enterprise.permissions import AccessPolicy

    c = work_case
    drain(c)
    item = c.service.list(c.reviewer)["items"][0]
    AccessPolicy(c.store).save(c.owner, "work_case", {"version": 0, "fields": {"details": {"read": []}}})
    assert c.client.get("/api/enterprise/work-items").json()["items"] == []
    assert c.client.get("/api/enterprise/work-notifications").json()["items"] == []
    assert c.client.get('/api/enterprise/work-items/' + item["id"]).status_code == 403
    outsider, _ = c.auth.register("outside@work.test", "outside work password", "其他租户")
    with pytest.raises(AccessError):
        c.service.list(outsider, after_id=item["id"])
    assert c.service.list(outsider)["items"] == []


def test_two_real_workers_and_crash_after_outbox_ingest_do_not_duplicate(work_case):
    c = work_case
    c.service.ingest(1000)
    other = WorkItemService(c.store)
    with ThreadPoolExecutor(2) as workers:
        list(workers.map(lambda service: service.tick(limit=1000), [c.service, other]))
    assert len(c.service.list(c.reviewer)["items"]) == 1
    assert len(c.service.notifications(c.reviewer)["items"]) == 1


def test_strict_contracts_reject_role_completed_and_unzoned_due_date():
    with pytest.raises(ValidationError):
        NotificationRead.model_validate({"version": 1, "idempotency_key": "key", "completed": True})
    with pytest.raises(ValidationError):
        WorkSchedule.model_validate({"version": 1, "source_version": 1, "idempotency_key": "key", "due_at": "2026-11-12T12:00:00", "reason": "测试"})
    with pytest.raises(ValidationError):
        NotificationRead.model_validate({"version": True, "idempotency_key": "key"})


def test_same_source_sla_concurrent_cas_only_one_different_command_wins(work_case, monkeypatch):
    import threading

    c = work_case
    c.processes.act(c.reviewer, c.process["id"], {"version": c.process["version"], "action": "transfer",
                    "target_user_id": c.owner.user_id, "comment": "所有者接收正式责任"})
    drain(c)
    item = c.service.list(c.owner)["items"][0]
    barrier = threading.Barrier(2)
    first = threading.local()
    original = c.service._item

    def synchronized_read(*args, **kwargs):
        result = original(*args, **kwargs)
        if hasattr(c.store, "pool") and not getattr(first, "done", False):
            first.done = True
            barrier.wait(timeout=10)
        return result

    monkeypatch.setattr(c.service, "_item", synchronized_read)

    def write(index):
        try:
            c.service.schedule(c.owner, item["id"], {"version": item["version"], "source_version": item["source_version"],
                "idempotency_key": uuid4().hex, "due_at": None, "reason": "并发期限策略" + str(index)})
            return "committed"
        except ConflictError:
            return "conflict"

    with ThreadPoolExecutor(2) as workers:
        outcomes = list(workers.map(write, [1, 2]))
    assert sorted(outcomes) == ["committed", "conflict"]


def test_work_schedule_event_references_recheck_current_source_full_acl(work_case):
    from hive.enterprise.permissions import AccessPolicy

    c = work_case
    c.processes.act(c.reviewer, c.process["id"], {"version": c.process["version"], "action": "transfer",
                    "target_user_id": c.owner.user_id, "comment": "所有者正式负责核验"})
    drain(c)
    item = c.service.list(c.owner)["items"][0]
    c.service.schedule(c.owner, item["id"], {"version": item["version"], "source_version": item["source_version"],
        "idempotency_key": uuid4().hex, "due_at": None, "reason": "有审计来源的真实本站期限设置"})
    assert len([e for e in c.store.events(c.owner) if e["type"] == "enterprise.work_item.scheduled"]) == 1
    AccessPolicy(c.store).save(c.owner, "work_case", {"version": 0, "fields": {"details": {"read": []}}})
    assert [e for e in c.store.events(c.owner) if e["type"] == "enterprise.work_item.scheduled"] == []


def test_non_assignee_owner_actual_http_sla_and_escalation_do_not_duplicate_assigned_item(work_case):
    c = work_case
    now = datetime.now(UTC)
    drain(c, now)
    _, token = c.auth.login("decimal@test.example", "decimal test password")
    c.client.headers["Authorization"] = "Bearer " + token
    item = c.client.get("/api/enterprise/work-items").json()["items"][0]
    assert item["recipient_role"] == "owner_tracking" and item["can_schedule"] and item["actions"] == []
    # Owner tracking is never a proxy approval ticket.
    denied = c.client.post(item["action_endpoint"], json={"version": item["source_version"], "action": "approve"})
    assert denied.status_code == 403
    result = c.client.post('/api/enterprise/work-items/' + item["id"] + '/schedule', json={
        "version": item["version"], "source_version": item["source_version"], "idempotency_key": uuid4().hex,
        "due_at": (now - timedelta(minutes=2)).isoformat(), "escalate_after_minutes": 1,
        "escalate_user_ids": [c.reviewer.user_id], "reason": "发起人设定明确站内期限，不代替审核人"})
    assert result.status_code == 200, result.text
    drain(c, now)
    assigned = c.service.list(c.reviewer)["items"]
    assert len(assigned) == 1 and assigned[0]["recipient_role"] == "responsible"
    phases = [n["phase"] for n in c.service.notifications(c.reviewer)["items"]]
    assert "escalated" in phases
    assert c.processes.get(c.reviewer, c.process["id"])["status"] == "waiting_approval"
