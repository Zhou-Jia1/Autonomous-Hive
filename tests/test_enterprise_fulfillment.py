"""Fulfillment follows real approved records and immutable physical materials."""

import hashlib
import io
import json
import uuid
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import ValidationError

from hive.auth import Auth, SecretVault
from hive.enterprise.apps import APP_BY_KEY
from hive.enterprise.fulfillment import (
    PLANS,
    FulfillmentService,
    install_fulfillment_routes,
)
from hive.enterprise.materials import RecordMaterials
from hive.enterprise.permissions import AccessPolicy
from hive.enterprise.processes import ProcessService
from hive.enterprise.records import RECORDS, RecordService
from hive.enterprise.revenue import RevenueService
from hive.models import GrantCreate, ProviderCreate
from hive.runtime import Runtime
from hive.store import AccessError, ConflictError, NotFoundError, Store


def build_case(store):
    auth = Auth(store)
    owner, _ = auth.register("owner@fulfillment.test", "fulfillment password", "管理员")
    member, _ = auth.register("member@fulfillment.test", "fulfillment password", "成员", invite_token=auth.invite(owner))
    admin, _ = auth.register("admin@fulfillment.test", "fulfillment password", "第二管理员", invite_token=auth.invite(owner))
    with store._transaction() as connection:
        connection.execute("UPDATE users SET role='admin' WHERE id=?", (admin.user_id,))
    admin = store.principal(admin.user_id)
    outsider, _ = auth.register("outside@fulfillment.test", "fulfillment password", "外部")
    records, materials = RecordService(store), RecordMaterials(store)
    processes = ProcessService(store, None)
    definition = processes.create_definition(owner, {"name": "批准", "nodes": [{"id": "end", "type": "end"}]})
    for key in ("crm", "contracts", "projects"):
        records.install(owner, APP_BY_KEY[key])

    def create(key, values, scope="team", actor=owner, material=False):
        record = records.create(actor, {"object_key": key, "title": key, "values": values, "scope": scope})
        uploaded = None
        if material:
            uploaded = materials.upload(actor, record["id"], record["version"], uuid.uuid4().hex,
                                        "delivery.txt", io.BytesIO(b"Real immutable fulfillment delivery\n"))["material"]
        processes.start(actor, {"record_id": record["id"], "definition_id": definition["id"], "idempotency_key": record["id"]})
        return store.get(RECORDS, record["id"], actor), uploaded

    def chain(scope="team", actor=owner):
        customer, _ = create("customer", {"customer_code": uuid.uuid4().hex, "company_name": "客户"}, scope, actor)
        contract, _ = create("contract", {"counterparty": "客户", "amount": "1000.00", "currency": "CNY", "terms": "交付验收"}, scope, actor)
        obligation, _ = create("contract_obligation", {"contract_id": contract["id"], "owner": "负责", "requirement": "履约"}, scope, actor)
        project, _ = create("project", {"manager": "负责", "due_date": "2026-11-10", "scope": "交付"}, scope, actor)
        deliverable, material = create("deliverable", {"project_id": project["id"], "acceptance": "实文件核验"}, scope, actor, True)
        return {"customer": customer, "contract": contract, "obligation": obligation, "project": project,
                "deliverable": deliverable, "material": material}

    service = FulfillmentService(store)
    revenue = RevenueService(store, materials)

    def body(c, source="project", assignee=owner, **extra):
        return {"version": store.get(RECORDS, c[source]["id"], owner)["version"], "command_id": uuid.uuid4().hex,
                "title": "跟踪交付", "due_date": "2026-11-10", "assignee_id": assignee.user_id,
                "milestone_ids": [c["deliverable"]["id"]], **extra}

    def accept(c, **extra):
        payload = {"version": store.get(RECORDS, c["deliverable"]["id"], owner)["version"],
                   "material_id": c["material"]["id"], "idempotency_key": uuid.uuid4().hex,
                   "accepted_date": "2026-11-10", "confirmed_by": "人工", "evidence": "核对实文件"}
        for key in ("customer", "contract", "obligation", "project"):
            payload[key + "_id"] = c[key]["id"]
            payload[key + "_version"] = store.get(RECORDS, c[key]["id"], owner)["version"]
        return revenue.accept_deliverable(owner, c["deliverable"]["id"], {**payload, **extra})["acceptance"]

    def action(plan, action, actor=owner, **extra):
        return service.act(actor, plan["id"], {"version": plan["version"], "command_id": uuid.uuid4().hex,
                                              "action": action, **extra})["plan"]

    return SimpleNamespace(**locals())


@pytest.fixture
def case(tmp_path):
    return build_case(Store(tmp_path))


def test_physical_acceptance_completes_and_reversal_invalidates_without_mutating_values(case):
    c = case.chain()
    before = case.store.get(RECORDS, c["project"]["id"], case.owner)
    p = case.service.create(case.owner, c["project"]["id"], case.body(c))["plan"]
    record = case.store.get(RECORDS, c["project"]["id"], case.owner)
    assert record["domain_locks"] == {"fulfillment": True}
    assert record["values"] == before["values"] and record["status"] == "approved"
    p = case.action(p, "start")
    p = case.action(p, "submit", comment="交付待人工验收")
    assert p["state"] == "awaiting_acceptance"
    a = case.accept(c)
    case.service.tick("2026-11-10T12:00:00+08:00")
    p = case.service.for_record(case.owner, c["project"]["id"])["plans"][0]
    assert p["state"] == "completed" and p["completion_acceptance_ids"] == [a["id"]]
    case.revenue.reverse(case.owner, "acceptance", a["id"], {
        "version": case.store.get(RECORDS, c["deliverable"]["id"], case.owner)["version"],
        "reason": "显式冲销", "idempotency_key": "reverse"})
    case.service.tick("2026-11-11T12:00:00+08:00")
    p = case.service.for_record(case.owner, c["project"]["id"])["plans"][0]
    assert p["state"] == "completion_invalidated" and p["completion_acceptance_ids"] == [a["id"]]
    assert any(r["phase"] == "completion_invalidated" for r in case.service.inbox(case.owner)["reminders"])
    assert case.store.get(RECORDS, c["project"]["id"], case.owner)["values"] == before["values"]


def test_completed_plan_checks_acceptance_metadata_without_rehashing_each_tick(case, monkeypatch):
    c = case.chain()
    case.service.create(case.owner, c["project"]["id"], case.body(c))
    case.accept(c)
    checked = []
    original = case.service.materials._verify_bytes

    def verify(material, path):
        checked.append(material["id"])
        return original(material, path)

    monkeypatch.setattr(case.service.materials, "_verify_bytes", verify)
    for _ in range(3):
        case.service.tick()
    assert checked == [c["material"]["id"]]


def test_midnight_deadline_reminders_deduplicate_across_restart_and_ack(case):
    c = case.chain()
    p = case.service.create(case.owner, c["project"]["id"], case.body(c))["plan"]
    assert p["deadline_at"] == "2026-11-10T16:00:00+00:00"
    before = datetime(2026, 11, 9, 15, 59, 59, tzinfo=UTC)
    case.service.tick(before)
    assert not case.service.inbox(case.owner)["reminders"]
    case.service.tick("2026-11-10T00:00:00+08:00")
    case.service = FulfillmentService(case.store)
    case.service.tick("2026-11-10T23:59:59+08:00")
    inbox = case.service.inbox(case.owner)
    assert [r["phase"] for r in inbox["reminders"]] == ["due_soon"]
    case.service.tick("2026-11-11T00:00:00+08:00")
    case.service.tick("2026-11-11T01:00:00+08:00")
    reminders = case.service.inbox(case.owner)["reminders"]
    assert {r["phase"] for r in reminders} == {"due_soon", "overdue"}
    reminder = reminders[0]
    body = {"version": reminder["version"], "command_id": "ack"}
    assert case.service.ack_reminder(case.owner, reminder["id"], body)["reminder"]["read_at"]
    assert case.service.ack_reminder(case.owner, reminder["id"], body)["replayed"]
    events = case.store.events(case.owner)
    for event in events:
        if event["type"] == "enterprise.fulfillment.reminder":
            assert set(event["payload"]) == {"plan_id", "record_id", "reminder_id", "phase"}


def test_create_and_action_recover_original_command_without_new_version(case):
    c = case.chain()
    body = case.body(c)
    created = case.service.create(case.owner, c["project"]["id"], body)
    assert case.service.create(case.owner, c["project"]["id"], body)["replayed"]
    p = created["plan"]
    start = {"action": "start", "version": p["version"], "command_id": "start"}
    changed = case.service.act(case.owner, p["id"], start)
    assert case.service.act(case.owner, p["id"], start)["replayed"]
    assert case.service.command_status(case.owner, c["project"]["id"], body["command_id"])["plan"]["state"] == "in_progress"
    assert case.service.command_status(case.owner, c["project"]["id"], "start")["plan"] == changed["plan"]
    assert case.service.command_status(case.owner, c["project"]["id"], "unknown") == {"found": False}
    with pytest.raises(ConflictError, match="命令标识"):
        case.service.create(case.owner, c["project"]["id"], {**body, "title": "不同"})
    with pytest.raises(ConflictError, match="活动"):
        case.service.create(case.owner, c["project"]["id"], case.body(c))


def test_current_field_acl_hides_entire_plan_reminder_and_command_recovery(case):
    c = case.chain()
    body = case.body(c, assignee=case.member)
    p = case.service.create(case.owner, c["project"]["id"], body)["plan"]
    assert case.service.inbox(case.member)["items"][0]["id"] == p["id"]
    case.service.tick("2026-11-10T23:00:00+08:00")
    AccessPolicy(case.store).save(case.owner, "deliverable", {
        "version": 0, "fields": {"acceptance": {"read": [{"type": "admin"}]}}})
    assert case.service.inbox(case.member) == {"items": [], "reminders": []}
    assert case.service.for_record(case.member, c["project"]["id"])["plans"] == []
    with pytest.raises(AccessError):
        case.service.command_status(case.member, c["project"]["id"], body["command_id"])
    with pytest.raises(NotFoundError):
        case.service.for_record(case.outsider, c["project"]["id"])


def test_source_relationships_private_boundary_and_assignee_membership(case):
    c, other = case.chain(), case.chain()
    with pytest.raises(ValueError, match="来源项目"):
        case.service.create(case.owner, c["project"]["id"], case.body(c, milestone_ids=[other["deliverable"]["id"]]))
    with pytest.raises(ValueError, match="本身"):
        case.service.create(case.owner, c["deliverable"]["id"], case.body(c, "deliverable", milestone_ids=[other["deliverable"]["id"]]))
    with pytest.raises(AccessError):
        case.service.create(case.owner, c["project"]["id"], case.body(c, assignee=case.outsider))
    private = case.chain(scope="private")
    with pytest.raises(AccessError, match="私有"):
        case.service.create(case.owner, private["project"]["id"], case.body(private, assignee=case.member))
    p = case.service.create(case.owner, private["project"]["id"], case.body(private))["plan"]
    assert case.service.inbox(case.member)["items"] == []
    assert p["state"] == "open"


def test_obligation_requires_every_selected_acceptance_to_bind_it(case):
    c = case.chain()
    other, _ = case.create("contract_obligation", {"contract_id": c["contract"]["id"], "owner": "另一个", "requirement": "另一个"})
    p = case.service.create(case.owner, other["id"], {**case.body(c), "version": other["version"]})["plan"]
    case.accept(c)
    case.service.tick()
    assert case.service.for_record(case.owner, other["id"])["plans"][0]["state"] == "open"
    assert p["state"] == "open"


def test_transfer_requires_current_assignee_and_cancel_is_audited(case):
    c = case.chain()
    p = case.service.create(case.owner, c["project"]["id"], case.body(c, assignee=case.member))["plan"]
    with pytest.raises(AccessError):
        case.action(p, "transfer", target_user_id=case.owner.user_id, comment="管理员不能冒充处理人")
    p = case.action(p, "transfer", actor=case.member, target_user_id=case.owner.user_id, comment="明确转交")
    assert p["generation"] == 2 and p["assignee_id"] == case.owner.user_id
    p = case.action(p, "cancel", actor=case.admin, comment="管理员有权取消")
    assert p["state"] == "cancelled" and p["history"][-1]["comment"] == "管理员有权取消"
    assert not case.store.get(RECORDS, c["project"]["id"], case.owner)["domain_locks"]


def test_ordinary_assignee_can_start_submit_transfer_without_business_write_right(case):
    c = case.chain()
    ai = configure_ai(case)
    human = case.chain()
    human_plan = case.service.create(case.owner, human["project"]["id"], case.body(human, assignee=case.member))["plan"]
    assert case.action(human_plan, "start", actor=case.member)["state"] == "in_progress"
    p = case.service.create(case.owner, c["project"]["id"], case.body(c, assignee=case.member, ai=ai))["plan"]
    assert p["state"] == "in_progress"
    case.service.tick()
    p = case.service.for_record(case.member, c["project"]["id"])["plans"][0]
    assert p["task_id"] is None and p["actions"]["submit"] is True
    with pytest.raises(AccessError):
        case.records.edit(case.member, c["project"]["id"], {"version": 1, "values": {"scope": "无权改"}})
    p = case.action(p, "submit", actor=case.member, comment="由受派人提交")
    assert p["state"] == "awaiting_acceptance"
    p = case.action(p, "transfer", actor=case.member, target_user_id=case.owner.user_id, comment="交回负责人")
    assert p["assignee_id"] == case.owner.user_id


def test_blocked_ai_grant_does_not_stop_independent_deadline_phases(case):
    ai = configure_ai(case)
    c = case.chain()
    p = case.service.create(case.owner, c["project"]["id"], case.body(c, assignee=case.member, ai=ai))["plan"]
    assert p["state"] == "in_progress"
    case.service.tick("2026-11-09T00:00:00+08:00")
    case.store.update("grants", ai["grant_id"], case.owner, {"revoked": True})
    for _ in range(2):
        case.service.tick("2026-11-10T12:00:00+08:00")
        case.service.tick("2026-11-11T00:00:00+08:00")
    for user in (case.owner, case.member):
        assert sorted(r["phase"] for r in case.service.inbox(user)["reminders"]) == ["due_soon", "overdue"]
    assert case.service.for_record(case.owner, c["project"]["id"])["plans"][0]["state"] == "blocked"


def test_disabled_owner_does_not_stop_current_authorized_assignee_reminders(case):
    c = case.chain(actor=case.member)
    p = case.service.create(case.member, c["project"]["id"], case.body(c, assignee=case.owner))["plan"]
    case.auth.set_member_status(case.owner, case.member.user_id, {"enabled": False, "version": 0, "reason": "停用"})
    case.service.tick("2026-11-10T12:00:00+08:00")
    case.service.tick("2026-11-11T00:00:00+08:00")
    inbox = case.service.inbox(case.owner)
    assert sorted(r["phase"] for r in inbox["reminders"]) == ["due_soon", "overdue"]
    assert inbox["items"][0]["state"] == "blocked"
    assert p["state"] == "open"


def test_fixed_fields_but_not_revenue_version_touches_block_progress(case):
    c = case.chain()
    p = case.service.create(case.owner, c["project"]["id"], case.body(c))["plan"]
    with case.store._transaction() as connection:
        record = case.store._get(connection, RECORDS, c["project"]["id"], case.owner)
        case.store._update(connection, record, case.owner, {"domain_locks": {**record["domain_locks"], "revenue_test": {"x": True}}})
    p = case.action(p, "start")
    with case.store._transaction() as connection:
        record = case.store._get(connection, RECORDS, c["project"]["id"], case.owner)
        case.store._update(connection, record, case.owner, {"values": {**record["values"], "scope": "已改"}})
    case.service.tick()
    assert case.service.for_record(case.owner, c["project"]["id"])["plans"][0]["state"] == "blocked"


def test_no_ai_configuration_never_creates_or_calls_model(case):
    class NoRuntime:
        def create_task(self, *_args, **_kwargs):
            raise AssertionError("人工计划不得调用模型")

    case.service.runtime = NoRuntime()
    c = case.chain()
    p = case.service.create(case.owner, c["project"]["id"], case.body(c))["plan"]
    case.action(p, "start")
    case.service.tick()
    assert case.store.list("tasks", case.owner) == []


@pytest.mark.parametrize("invalid", [
    {"version": True}, {"milestone_ids": []}, {"milestone_ids": ["x", "x"]}, {"timezone": "not/a-zone"},
    {"due_date": "2026-02-30"}, {"due_date": "2026-2-01"}, {"unknown": True},
    {"ai": {"grant_id": "x", "provider_id": "y", "task_goal": "x" * 30001}},
])
def test_strict_commands_reject_malformed_inputs(case, invalid):
    c = case.chain()
    with pytest.raises(ValidationError):
        case.service.create(case.owner, c["project"]["id"], case.body(c, **invalid))


def test_install_routes_work_without_runtime(case):
    c = case.chain()
    app = FastAPI()
    install_fulfillment_routes(app, case.store, None, lambda: case.owner)
    with TestClient(app) as client:
        response = client.post(f'/api/enterprise/fulfillment/records/{c["project"]["id"]}', json=case.body(c))
        assert response.status_code == 200, response.text
        assert client.get("/api/enterprise/fulfillment/inbox").json()["items"][0]["state"] == "open"


def configure_ai(case):
    grant = case.store.create("grants", {**GrantCreate(name="只读").model_dump(), "revoked": False}, case.owner)
    provider = case.store.create("providers", ProviderCreate(name="不调用的测试模型", model="controlled").model_dump(), case.owner)
    runtime = Runtime(case.store, SecretVault(case.store.data_dir), case.store.data_dir)
    case.service.runtime = runtime
    return {"grant_id": grant["id"], "provider_id": provider["id"], "task_goal": "准备可复核的交付证据"}


def test_ai_owner_private_hive_task_completion_only_submits_and_grant_revocation_fences(case):
    ai = configure_ai(case)
    c = case.chain()
    p = case.service.create(case.owner, c["project"]["id"], case.body(c, ai=ai))["plan"]
    assert p["state"] == "in_progress"
    case.service.tick()
    p = case.service.for_record(case.owner, c["project"]["id"])["plans"][0]
    task = case.store.get("tasks", p["task_id"], case.owner)
    assert task["scope"] == "private" and task["mode"] == "hive" and task["status"] == "queued"
    context_path = case.service.runtime.tools.workspace(task) / ".fulfillment-context.json"
    context_bytes = context_path.read_bytes()
    context = json.loads(context_bytes)
    assert context["plan_id"] == p["id"] and context["milestone_ids"] == [c["deliverable"]["id"]]
    assert context["generation"] == p["generation"]
    assert any(record["id"] == c["deliverable"]["id"] and record["material_ids"] == [c["material"]["id"]]
               and record["values"] == c["deliverable"]["values"] for record in context["records"])
    assert hashlib.sha256(context_bytes).hexdigest() == task["fulfillment_context_sha256"]
    with case.store._transaction() as connection:
        case.service.admit_task(connection, case.owner, task)
    case.store.update("grants", ai["grant_id"], case.owner, {"revoked": True})
    with case.store._transaction() as connection, pytest.raises(AccessError, match="授权"):
        case.service.admit_task(connection, case.owner, task)
    case.service.tick()
    assert case.store.get("tasks", task["id"], case.owner)["status"] == "paused"
    case.store.update("grants", ai["grant_id"], case.owner, {"revoked": False})
    case.service.tick()
    p = case.service.for_record(case.owner, c["project"]["id"])["plans"][0]
    assert p["state"] == "blocked"
    p = case.action(p, "resume", generation=p["generation"], comment="人工重新确认授权")
    assert p["state"] == "in_progress"
    case.service.tick()
    p = case.service.for_record(case.owner, c["project"]["id"])["plans"][0]
    continued = case.store.get("tasks", p["task_id"], case.owner)
    assert task["id"] in continued["goal"] and "receipts" in continued["goal"]
    case.store.update("tasks", p["task_id"], case.owner, {"status": "completed"})
    case.service.tick()
    assert case.service.for_record(case.owner, c["project"]["id"])["plans"][0]["state"] == "awaiting_acceptance"


@pytest.mark.parametrize("status,replay_safe", [("unknown", True), ("started", False)])
def test_uncertain_external_writes_prevent_cancel_transfer_and_release(case, status, replay_safe):
    ai = configure_ai(case)
    c = case.chain()
    p = case.service.create(case.owner, c["project"]["id"], case.body(c, ai=ai))["plan"]
    assert p["state"] == "in_progress"
    case.service.tick()
    p = case.service.for_record(case.owner, c["project"]["id"])["plans"][0]
    root = case.store.get("tasks", p["task_id"], case.owner)
    child = case.service.runtime.create_task(case.owner, {"title": "child", "goal": "read", "parent_id": root["id"]})
    case.store.create("operations", {"status": status, "replay_safe": replay_safe}, case.owner, task_id=child["id"])
    for action, fields in (("cancel", {"comment": "取消"}), ("transfer", {"comment": "转交", "target_user_id": case.member.user_id})):
        with pytest.raises(ConflictError, match="外部操作"):
            case.action(p, action, **fields)
    assert case.store.get(RECORDS, c["project"]["id"], case.owner)["domain_locks"]["fulfillment"] is True


def test_disable_enable_does_not_revive_old_plan_until_explicit_owner_resume(case):
    c = case.chain(actor=case.member)
    p = case.service.create(case.member, c["project"]["id"], case.body(c, assignee=case.member))["plan"]
    case.auth.set_member_status(case.owner, case.member.user_id, {"enabled": False, "version": 0, "reason": "停用"})
    case.auth.set_member_status(case.owner, case.member.user_id, {"enabled": True, "version": 1, "reason": "启用"})
    case.member = case.store.principal(case.member.user_id)
    case.service.tick()
    p = case.service.for_record(case.member, c["project"]["id"])["plans"][0]
    assert p["state"] == "blocked"
    p = case.action(p, "resume", actor=case.member, generation=p["generation"], comment="本人明确恢复")
    assert p["generation"] == 2 and p["state"] == "open"


def test_paused_dispatch_is_reused_after_crash_and_not_recreated(case, monkeypatch):
    ai = configure_ai(case)
    c = case.chain()
    p = case.service.create(case.owner, c["project"]["id"], case.body(c, ai=ai))["plan"]
    assert p["state"] == "in_progress"
    original = case.service.runtime.create_task
    first = True

    def crash(*args, **kwargs):
        nonlocal first
        task = original(*args, **kwargs)
        if first:
            first = False
            raise RuntimeError("crash after paused task commit")
        return task

    monkeypatch.setattr(case.service.runtime, "create_task", crash)
    case.service.tick()
    tasks = case.store.list("tasks", case.owner)
    assert len(tasks) == 1 and tasks[0]["status"] == "paused"
    case.store.update(PLANS, p["id"], case.owner, {"dispatch_until": 0})
    restarted = FulfillmentService(case.store, case.service.runtime)
    restarted.tick()
    p = restarted.for_record(case.owner, c["project"]["id"])["plans"][0]
    assert p["task_id"] == tasks[0]["id"] and len(case.store.list("tasks", case.owner)) == 1


def test_changed_context_file_blocks_instead_of_overwriting_or_running(case, monkeypatch):
    ai = configure_ai(case)
    c = case.chain()
    p = case.service.create(case.owner, c["project"]["id"], case.body(c, ai=ai))["plan"]
    original = case.service._write_context

    def corrupt_then_crash(task, context, digest):
        original(task, context, digest)
        (case.service.runtime.tools.workspace(task) / ".fulfillment-context.json").write_text("changed", encoding="utf-8")
        raise RuntimeError("crash after file was altered")

    monkeypatch.setattr(case.service, "_write_context", corrupt_then_crash)
    case.service.tick()
    case.store.update(PLANS, p["id"], case.owner, {"dispatch_until": 0})
    restarted = FulfillmentService(case.store, case.service.runtime)
    restarted.tick()
    plan = restarted.for_record(case.owner, c["project"]["id"])["plans"][0]
    assert plan["state"] == "blocked" and "快照文件已变化" in plan["blocked_reason"]
    task = case.store.get("tasks", plan["task_id"], case.owner)
    assert task["status"] == "paused"
    assert (case.service.runtime.tools.workspace(task) / ".fulfillment-context.json").read_text(encoding="utf-8") == "changed"


def test_optional_empty_submit_comment_is_accepted(case):
    c = case.chain()
    plan = case.service.create(case.owner, c["project"]["id"], case.body(c))["plan"]
    plan = case.action(plan, "submit", comment="")
    assert plan["state"] == "awaiting_acceptance"


def test_maintenance_rotates_beyond_first_5000_historical_plans(case, monkeypatch):
    snapshots = [{"id": str(i), "tenant_id": case.owner.tenant_id, "owner_id": case.owner.user_id} for i in range(5001)]
    visited = []
    monkeypatch.setattr(case.store, "query", lambda _kind, limit, offset: snapshots[offset:offset + limit])
    monkeypatch.setattr(case.service, "_maintain", lambda plan, _now: visited.append(plan["id"]))
    case.service.tick()
    case.service.tick()
    assert len(visited) == len(set(visited)) == 5001
