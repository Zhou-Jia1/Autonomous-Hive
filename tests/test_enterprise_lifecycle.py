"""Departure and handover invariants on the actual local transaction adapter."""

import json
import time

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import ValidationError

from hive.auth import Auth, SecretVault
from hive.enterprise.apps import APP_BY_KEY
from hive.enterprise.lifecycle import HANDOVERS, HandoverRequest, LifecycleService, install_lifecycle_routes
from hive.enterprise.organisation import (
    AssignmentCreate,
    AssignmentPatch,
    OrganisationService,
    PositionCreate,
    UnitCreate,
)
from hive.enterprise.permissions import AccessPolicy
from hive.enterprise.processes import ProcessService
from hive.enterprise.procurement import ProcurementService
from hive.enterprise.records import RECORDS, RecordService
from hive.runtime import Runtime
from hive.store import AccessError, ConflictError, NotFoundError, Principal, Store


@pytest.fixture
def lifecycle(tmp_path):
    store = Store(tmp_path)
    auth = Auth(store)
    admin, _ = auth.register("admin@lifecycle.test", "a long enough password", "管理员")
    source, token = auth.register("source@lifecycle.test", "a long enough password", "交出人",
                                  invite_token=auth.invite(admin))
    target, _ = auth.register("target@lifecycle.test", "a long enough password", "接任人",
                              invite_token=auth.invite(admin))
    outsider, _ = auth.register("outside@lifecycle.test", "a long enough password", "其他租户")
    records = RecordService(store)
    records.install(admin, APP_BY_KEY["contracts"])
    return store, auth, admin, source, target, outsider, token, records, LifecycleService(store)


def contract(case, *, scope="team", title="待交接合同", owner=None):
    _, _, _, source, _, _, _, records, _ = case
    return records.create(owner or source, {"object_key": "contract", "title": title, "scope": scope,
        "values": {"counterparty": "供方", "amount": "120", "currency": "CNY", "terms": "交付后结算"}})


def request(case, records, *, key="handover-1", **changes):
    _, _, _, source, target, *_ = case
    return {"source_user_id": source.user_id, "target_user_id": target.user_id,
        "records": [{"record_id": record["id"], "version": record["version"]} for record in records],
        "reason": "人员岗位变动，显式移交业务责任", "idempotency_key": key, **changes}


def test_departure_rechecks_assignments_and_revokes_sessions_after_resolution(lifecycle):
    store, auth, admin, source, _, _, token, _, service = lifecycle
    organisation = OrganisationService(store)
    unit = organisation.create_unit(admin, UnitCreate(name="业务部", type="department"))
    position = organisation.create_position(admin, PositionCreate(name="合同经办", unit_id=unit["id"]))
    assignment = organisation.create_assignment(admin, AssignmentCreate(user_id=source.user_id,
        position_id=position["id"], start_date="2099-01-01"))
    preview = service.offboarding(admin, source.user_id)
    assert preview["can_remove"] is False
    assert preview["blockers"][0]["code"] == "assignments"
    with pytest.raises(ConflictError, match="交接"):
        auth.remove_member(admin, source.user_id)
    assert auth.authenticate(token).user_id == source.user_id
    organisation.update_assignment(admin, assignment["id"], AssignmentPatch(version=1, active=False))
    assert service.offboarding(admin, source.user_id)["can_remove"] is True
    auth.remove_member(admin, source.user_id)
    with pytest.raises(AccessError):
        auth.authenticate(token)
    assert any(event["type"] == "enterprise.member.removed" for event in store.events(admin))


def test_shared_ownership_handover_is_versioned_idempotent_and_preserves_history(lifecycle):
    store, auth, admin, source, target, _, _, records, service = lifecycle
    first, second = contract(lifecycle), contract(lifecycle, title="第二合同")
    body = request(lifecycle, [first, second])
    result = service.handover(admin, body)
    assert result["replayed"] is False
    for item in (first, second):
        saved = store.get(RECORDS, item["id"], target)
        assert saved["owner_id"] == target.user_id
        assert saved["version"] == item["version"] + 1
        assert saved["original_owner_id"] == source.user_id
        assert saved["values"] == item["values"]
        assert records.history(target, item["id"])[-1]["action"] == "ownership_handover"
        with pytest.raises(AccessError):
            records.edit(source, item["id"], {"version": saved["version"], "title": "旧经办越权"})
    events = store.events(admin)
    assert service.handover(admin, {**body, "records": list(reversed(body["records"]))}) == {
        **result, "replayed": True}
    assert store.events(admin) == events
    with pytest.raises(ConflictError, match="幂等键"):
        service.handover(admin, {**body, "reason": "另一请求"})
    auth.remove_member(admin, source.user_id)
    # A lost successful response can still be reconciled after removal of the source.
    assert service.handover(admin, body)["replayed"] is True


def test_private_responsibilities_remain_opaque_and_never_transfer(lifecycle):
    store, auth, admin, source, _, _, _, _, service = lifecycle
    private = contract(lifecycle, scope="private", title="机密离职资料-绝不可泄漏")
    unknown = store.create("operations", {"name": "私有支付操作", "status": "unknown"}, source)
    preview = service.offboarding(admin, source.user_id)
    encoded = json.dumps(preview, ensure_ascii=False)
    assert private["id"] not in encoded and private["title"] not in encoded
    assert unknown["id"] not in encoded and unknown["name"] not in encoded
    assert preview["private_blocker_count"] == 2
    assert preview["handoverable_records"] == []
    with pytest.raises(AccessError):
        service.handover(admin, request(lifecycle, [private]))
    with pytest.raises(ConflictError):
        auth.remove_member(admin, source.user_id)
    assert store.system_get(RECORDS, private["id"], admin.tenant_id)["owner_id"] == source.user_id


@pytest.mark.parametrize("kind,data", [
    ("tasks", {"status": "queued"}),
    ("operations", {"status": "started", "replay_safe": False}),
    ("operations", {"status": "unknown", "replay_safe": True}),
    ("grants", {"revoked": False}),
    ("grants", {"revoked": False, "expires_at": time.time() + 3600}),
    ("providers", {"enabled": True, "api_key": "must-never-be-in-preview"}),
    ("goals", {"enabled": True}),
])
def test_each_live_runtime_dependency_prevents_member_removal(lifecycle, kind, data):
    store, auth, admin, source, *_ = lifecycle
    store.create(kind, data, source)
    with pytest.raises(ConflictError, match="责任"):
        auth.remove_member(admin, source.user_id)
    assert store.principal(source.user_id)


def test_completed_history_and_disabled_resources_do_not_hold_member_forever(lifecycle):
    store, auth, admin, source, _, _, _, records, service = lifecycle
    record = contract(lifecycle)
    records.archive(source, record["id"], record["version"])
    store.create("tasks", {"status": "completed"}, source)
    store.create("operations", {"status": "succeeded"}, source)
    store.create("grants", {"revoked": True}, source)
    store.create("grants", {"revoked": False, "expires_at": 0}, source)
    store.create("providers", {"enabled": False}, source)
    store.create("goals", {"enabled": False}, source)
    assert service.offboarding(admin, source.user_id)["can_remove"] is True
    auth.remove_member(admin, source.user_id)
    assert store.system_get(RECORDS, record["id"], admin.tenant_id)["status"] == "archived"


def test_process_owner_pending_and_future_assignees_block_but_history_does_not(lifecycle, tmp_path):
    store, auth, admin, source, target, _, _, _, service = lifecycle
    processes = ProcessService(store, Runtime(store, SecretVault(tmp_path), tmp_path))
    definition = processes.create_definition(admin, {"name": "双阶段审批", "nodes": [
        {"id": "first", "type": "approval", "assignee_ids": [source.user_id], "next": "second"},
        {"id": "second", "type": "approval", "assignee_ids": [target.user_id], "next": "end"},
        {"id": "end", "type": "end"},
    ]})
    record = contract(lifecycle, owner=admin)
    instance = processes.start(admin, {"record_id": record["id"], "definition_id": definition["id"],
        "idempotency_key": "two-stages"})
    assert service.offboarding(admin, target.user_id)["blocker_count"] == 1
    with pytest.raises(ConflictError):
        auth.remove_member(admin, source.user_id)
    updated = processes.act(source, instance["id"], {"action": "approve", "version": instance["version"]})
    assert updated["current_node"] == "second"
    assert service.offboarding(admin, source.user_id)["can_remove"] is True
    auth.remove_member(admin, source.user_id)
    assert processes.get(admin, instance["id"])["history"][0]["actor_id"] == source.user_id


def test_handover_respects_current_roles_tenant_private_and_versions(lifecycle):
    store, _, admin, source, target, outsider, _, _, service = lifecycle
    record = contract(lifecycle)
    for actor in (source, Principal(source.user_id, source.tenant_id, "伪管理员", "", "admin")):
        with pytest.raises(AccessError):
            service.handover(actor, request(lifecycle, [record]))
        with pytest.raises(AccessError):
            service.offboarding(actor, source.user_id)
    with pytest.raises(NotFoundError):
        service.offboarding(admin, outsider.user_id)
    with pytest.raises(NotFoundError):
        service.handover(admin, request(lifecycle, [record], target_user_id=outsider.user_id))
    with pytest.raises(ConflictError, match="版本"):
        service.handover(admin, request(lifecycle, [{**record, "version": 2}]))
    store.update(RECORDS, record["id"], source, {"active_process_id": "still-active"})
    current = store.get(RECORDS, record["id"], source)
    with pytest.raises(ConflictError, match="流程"):
        service.handover(admin, request(lifecycle, [current]))
    assert store.get(RECORDS, record["id"], source)["owner_id"] != target.user_id


def test_handover_partial_failure_and_final_audit_failure_roll_back_all(lifecycle, monkeypatch):
    store, _, admin, source, _, _, _, _, service = lifecycle
    one, two = contract(lifecycle), contract(lifecycle, title="另一合同")
    originals = [store.get(RECORDS, item["id"], source) for item in (one, two)]
    with pytest.raises(ConflictError):
        service.handover(admin, request(lifecycle, [one, {**two, "version": 2}]))
    original_event = store._event

    def fail_audit(connection, actor, task_id, event_type, *args, **kwargs):
        if event_type == "enterprise.member.handover":
            raise RuntimeError("审计写入失败")
        return original_event(connection, actor, task_id, event_type, *args, **kwargs)

    monkeypatch.setattr(store, "_event", fail_audit)
    with pytest.raises(RuntimeError, match="审计"):
        service.handover(admin, request(lifecycle, [one, two]))
    assert [store.get(RECORDS, item["id"], source) for item in (one, two)] == originals
    assert store.list(HANDOVERS, admin) == []


def test_stale_clear_preview_does_not_authorise_deletion_and_audit_failure_rolls_back(lifecycle, monkeypatch):
    store, auth, admin, source, _, _, token, records, service = lifecycle
    assert service.offboarding(admin, source.user_id)["can_remove"] is True
    record = contract(lifecycle)
    with pytest.raises(ConflictError):
        auth.remove_member(admin, source.user_id)
    records.archive(source, record["id"], record["version"])
    events = store.events(admin)
    original = store._event

    def fail_removal(connection, actor, task_id, event_type, *args, **kwargs):
        if event_type == "enterprise.member.removed":
            raise RuntimeError("离职审计失败")
        return original(connection, actor, task_id, event_type, *args, **kwargs)

    monkeypatch.setattr(store, "_event", fail_removal)
    with pytest.raises(RuntimeError, match="审计"):
        auth.remove_member(admin, source.user_id)
    assert auth.authenticate(token).user_id == source.user_id
    assert store.events(admin) == events


def test_archived_record_with_legacy_domain_lock_still_blocks_departure(lifecycle):
    store, auth, admin, source, _, _, _, _, service = lifecycle
    record = contract(lifecycle)
    store.update(RECORDS, record["id"], source, {"status": "archived", "domain_locks": {"budget_reservation": "legacy"}})
    assert service.offboarding(admin, source.user_id)["blocker_count"] == 1
    with pytest.raises(ConflictError):
        auth.remove_member(admin, source.user_id)


def test_transferred_current_assignee_is_not_blocked_by_immutable_old_snapshot(lifecycle, tmp_path):
    store, auth, admin, source, target, _, _, _, service = lifecycle
    processes = ProcessService(store, Runtime(store, SecretVault(tmp_path), tmp_path))
    definition = processes.create_definition(admin, {"name": "待办移交", "nodes": [
        {"id": "review", "type": "approval", "assignee_ids": [source.user_id], "next": "end"},
        {"id": "end", "type": "end"},
    ]})
    record = contract(lifecycle, owner=admin)
    instance = processes.start(admin, {"record_id": record["id"], "definition_id": definition["id"], "idempotency_key": "transfer"})
    updated = processes.act(source, instance["id"], {"action": "transfer", "version": instance["version"],
        "target_user_id": target.user_id, "comment": "离职前转交待办"})
    assert updated["definition_snapshot"]["nodes"][0]["assignee_ids"] == [source.user_id]
    assert service.offboarding(admin, source.user_id)["can_remove"] is True
    auth.remove_member(admin, source.user_id)
    assert processes.act(target, instance["id"], {"action": "approve", "version": updated["version"]})["status"] == "completed"


def test_policy_hidden_team_responsibilities_count_without_leaking_and_target_needs_full_read(lifecycle):
    _, auth, admin, source, target, _, _, _, service = lifecycle
    record = contract(lifecycle, title="受策略保护的标题")
    policy = AccessPolicy(service.store)
    rule = policy.save(admin, "contract", {"version": 0, "actions": {"read": [{"type": "user", "id": source.user_id}]}})
    preview = service.offboarding(admin, source.user_id)
    assert preview["blocker_count"] == preview["private_blocker_count"] == 1
    assert record["id"] not in json.dumps(preview, ensure_ascii=False)
    assert record["title"] not in json.dumps(preview, ensure_ascii=False)
    assert preview["handoverable_records"] == []
    with pytest.raises(AccessError):
        service.handover(admin, request(lifecycle, [record]))
    with pytest.raises(ConflictError):
        auth.remove_member(admin, source.user_id)
    policy.save(admin, "contract", {"version": rule["version"], "fields": {"amount": {
        "read": [{"type": "admin"}, {"type": "user", "id": source.user_id}]}}})
    with pytest.raises(AccessError, match="全部"):
        service.handover(admin, request(lifecycle, [record]))
    assert service.store.get(RECORDS, record["id"], source)["owner_id"] != target.user_id


def test_budget_reservation_survives_transfer_and_new_owner_can_legally_release(lifecycle, tmp_path):
    store, auth, admin, source, target, _, _, records, service = lifecycle
    for key in ("finance", "procurement"):
        records.install(admin, APP_BY_KEY[key])
    processes = ProcessService(store, Runtime(store, SecretVault(tmp_path), tmp_path))
    definition = processes.create_definition(admin, {"name": "预算批准", "nodes": [{"id": "end", "type": "end"}]})
    plan = records.create(admin, {"object_key": "budget_plan", "title": "团队预算", "scope": "team",
        "values": {"department": "业务部", "period": "2026", "planned_amount": "100", "purpose": "设备采购", "currency": "CNY"}})
    processes.start(admin, {"record_id": plan["id"], "definition_id": definition["id"], "idempotency_key": "budget"})
    purchase = records.create(source, {"object_key": "purchase_request", "title": "待交接采购", "scope": "team",
        "values": {"items": "设备", "reason": "生产使用", "quantity": 2, "unit": "台", "budget": "60", "currency": "CNY"}})
    procurement = ProcurementService(store)
    reserved = procurement.reserve(source, purchase["id"], {"version": purchase["version"],
        "budget_record_id": plan["id"], "idempotency_key": "reserve"})
    current = reserved["purchase"]
    service.handover(admin, request(lifecycle, [current]))
    transferred = store.get(RECORDS, current["id"], target)
    assert transferred["domain_locks"] == current["domain_locks"]
    assert procurement.summary(admin, plan["id"])["reserved_amount"] == "60"
    auth.remove_member(admin, source.user_id)
    procurement.release(target, transferred["id"], {"version": transferred["version"],
        "idempotency_key": "release", "reason": "接任后取消采购"})
    assert procurement.summary(admin, plan["id"])["reserved_amount"] == "0"


@pytest.mark.parametrize("changes", [
    {"extra": "not allowed"}, {"reason": " "}, {"records": []},
    {"records": [{"record_id": "x", "version": True}]},
    {"records": [{"record_id": "x", "version": 1}, {"record_id": "x", "version": 1}]},
])
def test_handover_contract_rejects_invalid_requests(lifecycle, changes):
    with pytest.raises(ValidationError):
        HandoverRequest.model_validate({**request(lifecycle, [{"id": "x", "version": 1}]), **changes})


def test_routes_expose_strict_handover_and_opaque_check(lifecycle):
    store, _, admin, source, *_ = lifecycle
    app = FastAPI()
    install_lifecycle_routes(app, store, lambda: admin)
    record = contract(lifecycle)
    with TestClient(app) as client:
        response = client.get(f"/api/enterprise/members/{source.user_id}/offboarding")
        assert response.status_code == 200
        assert response.json()["handoverable_records"][0]["record_id"] == record["id"]
        assert client.post("/api/enterprise/member-handovers", json=request(lifecycle, [record])).status_code == 200
        assert client.post("/api/enterprise/member-handovers", json={"unexpected": True}).status_code == 422
