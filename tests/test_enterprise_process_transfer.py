"""Human approval responsibility transfers keep votes and immutable definitions."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest
from pydantic import ValidationError

from hive.auth import Auth, SecretVault
from hive.enterprise.apps import APP_BY_KEY
from hive.enterprise.permissions import AccessPolicy
from hive.enterprise.processes import DEFINITIONS, PROCESSES, ProcessAction, ProcessService
from hive.enterprise.records import RECORDS, RecordService
from hive.runtime import Runtime
from hive.store import AccessError, ConflictError, NotFoundError, Store


def transfer_people(store):
    auth = Auth(store)
    owner, _ = auth.register("transfer-owner@example.test", "a long enough password", "流程发起人")
    members = []
    for index, name in enumerate(("审批甲", "审批乙", "接任者")):
        person, _ = auth.register(f"transfer-{index}@example.test", "a long enough password", name,
                                  invite_token=auth.invite(owner))
        members.append(person)
    outsider, _ = auth.register("transfer-outside@example.test", "a long enough password", "其他企业")
    return owner, *members, outsider


def transfer_environment(store):
    owner, reviewer, second, target, outsider = transfer_people(store)
    records = RecordService(store)
    records.install(owner, APP_BY_KEY["contracts"])
    runtime = Runtime(store, SecretVault(store.data_dir), store.data_dir)
    return store, owner, reviewer, second, target, outsider, records, runtime, ProcessService(store, runtime)


@pytest.fixture
def transfers(tmp_path):
    return transfer_environment(Store(tmp_path))


def transfer_record(case, *, scope="team", title="待审批合同"):
    _, owner, _, _, _, _, records, _, _ = case
    return records.create(owner, {
        "object_key": "contract", "title": title, "scope": scope,
        "values": {"counterparty": "测试供应商", "terms": "交付后验收", "amount": "100", "currency": "CNY"},
    })


def transfer_process(case, *, assignees=None, approval="any", scope="team"):
    _, owner, reviewer, _, _, _, _, _, service = case
    assignees = [reviewer.user_id] if assignees is None else assignees
    definition = service.create_definition(owner, {
        "name": "合同审批", "nodes": [
            {"id": "review", "type": "approval", "assignee_ids": assignees,
             "approval": approval, "next": "done"},
            {"id": "done", "type": "end"},
        ],
    })
    record = transfer_record(case, scope=scope)
    process = service.start(owner, {
        "definition_id": definition["id"], "record_id": record["id"], "idempotency_key": record["id"],
    })
    return definition, record, process


def do_transfer(service, actor, process, target, reason="已协商，由接任者继续审核"):
    return service.act(actor, process["id"], {
        "action": "transfer", "version": process["version"], "target_user_id": target.user_id, "comment": reason,
    })


def test_transfer_moves_only_pending_duty_and_keeps_history_and_record_version(transfers):
    store, owner, reviewer, second, target, _, _, runtime, service = transfers
    definition, record, process = transfer_process(transfers)
    before_record = store.get(RECORDS, record["id"], owner)
    changed = do_transfer(service, reviewer, process, target)
    assert changed["status"] == "waiting_approval"
    assert changed["current_node"] == process["current_node"]
    assert changed["version"] == process["version"] + 1
    assert changed["assignee_ids"] == [target.user_id]
    assert reviewer.user_id in changed["participant_ids"]
    assert target.user_id in changed["participant_ids"]
    assert changed["definition_snapshot"] == process["definition_snapshot"]
    assert store.get(DEFINITIONS, definition["id"], owner) == definition
    assert store.get(RECORDS, record["id"], owner) == before_record
    assert service.list(reviewer, inbox=True) == []
    assert service.list(target, inbox=True)[0]["id"] == process["id"]
    assert service.list(second, inbox=True) == []
    history = changed["history"][-1]
    assert history["action"] == "transfer"
    assert history["actor_id"] == history["from_user_id"] == reviewer.user_id
    assert history["to_user_id"] == target.user_id
    assert history["from_name"] == reviewer.name
    assert history["to_name"] == target.name
    assert history["node_id"] == "review"
    assert history["comment"] == "已协商，由接任者继续审核"
    with pytest.raises(AccessError):
        service.act(reviewer, process["id"], {"action": "approve", "version": changed["version"]})
    restarted = ProcessService(store, runtime)
    assert restarted.tick() == 0
    saved = restarted.get(target, process["id"])
    completed = restarted.act(target, process["id"], {"action": "approve", "version": saved["version"]})
    assert completed["status"] == "completed"
    assert store.get(RECORDS, record["id"], owner)["status"] == "approved"


def test_all_approval_transfer_preserves_previous_vote_and_required_count(transfers):
    _, owner, reviewer, second, target, _, _, _, service = transfers
    _, _, process = transfer_process(transfers, assignees=[reviewer.user_id, second.user_id], approval="all")
    partially_approved = service.act(reviewer, process["id"], {"action": "approve", "version": process["version"]})
    moved = do_transfer(service, second, partially_approved, target)
    assert moved["assignee_ids"] == [reviewer.user_id, target.user_id]
    assert moved["approvals"]["review"] == [reviewer.user_id]
    assert moved["status"] == "waiting_approval"
    with pytest.raises(ConflictError):
        do_transfer(service, reviewer, moved, second)
    done = service.act(target, moved["id"], {"action": "approve", "version": moved["version"]})
    assert done["status"] == "completed"
    assert done["approvals"]["review"] == [reviewer.user_id, target.user_id]
    assert service.get(owner, done["id"])["status"] == "completed"


def test_non_assignee_admin_initiator_or_other_participant_cannot_transfer(transfers):
    _, owner, reviewer, second, target, _, _, _, service = transfers
    _, _, process = transfer_process(transfers)
    with pytest.raises(AccessError):
        do_transfer(service, owner, process, target)
    with pytest.raises(AccessError):
        do_transfer(service, second, process, target)
    moved = do_transfer(service, reviewer, process, target)
    with pytest.raises(AccessError):
        do_transfer(service, reviewer, moved, second)


@pytest.mark.parametrize("target_kind", ["self", "current", "approved", "outsider", "removed"])
def test_invalid_targets_leave_process_and_record_unchanged(transfers, target_kind):
    store, owner, reviewer, second, target, outsider, _, _, service = transfers
    _, record, process = transfer_process(
        transfers, assignees=[reviewer.user_id, second.user_id], approval="all",
    )
    if target_kind == "approved":
        process = service.act(second, process["id"], {"action": "approve", "version": process["version"]})
    chosen = {"self": reviewer, "current": second, "approved": second,
              "outsider": outsider, "removed": target}[target_kind]
    if target_kind == "removed":
        Auth(store).remove_member(owner, target.user_id)
    before = service.get(owner, process["id"])
    before_record = store.get(RECORDS, record["id"], owner)
    with pytest.raises((ValueError, AccessError, ConflictError)):
        do_transfer(service, reviewer, process, chosen)
    assert service.get(owner, process["id"]) == before
    assert store.get(RECORDS, record["id"], owner) == before_record


def test_private_record_cannot_gain_new_reader_by_transfer(transfers):
    store, owner, _, _, target, _, _, _, service = transfers
    _, record, process = transfer_process(transfers, assignees=[], scope="private")
    before = service.get(owner, process["id"])
    with pytest.raises(AccessError, match="私有"):
        do_transfer(service, owner, process, target)
    assert service.get(owner, process["id"]) == before
    assert store.get(RECORDS, record["id"], owner)["scope"] == "private"
    with pytest.raises(AccessError):
        service.get(target, process["id"])


def test_transfer_version_replay_and_foreign_tenant_access_do_not_mutate(transfers):
    _, owner, reviewer, second, target, outsider, _, _, service = transfers
    _, _, process = transfer_process(transfers)
    with pytest.raises(NotFoundError):
        do_transfer(service, outsider, process, target)
    changed = do_transfer(service, reviewer, process, target)
    with pytest.raises(ConflictError, match="版本"):
        do_transfer(service, reviewer, process, target)
    with pytest.raises(AccessError):
        do_transfer(service, reviewer, changed, second)
    assert service.get(owner, process["id"])["version"] == changed["version"]
    assert len([entry for entry in changed["history"] if entry["action"] == "transfer"]) == 1


@pytest.mark.parametrize("payload", [
    {"action": "transfer", "version": 1, "comment": "原因"},
    {"action": "transfer", "version": 1, "target_user_id": "some-id", "comment": "   "},
    {"action": "approve", "version": 1, "target_user_id": "some-id"},
    {"action": "transfer", "version": 1, "target_user_id": "some-id", "comment": "原因", "node_id": "other"},
])
def test_transfer_contract_requires_exact_target_and_reason(payload):
    with pytest.raises(ValidationError):
        ProcessAction.model_validate(payload)


def test_ai_nodes_and_terminal_instances_cannot_be_transferred(transfers):
    store, owner, reviewer, _, target, _, _, _, service = transfers
    grant = store.create("grants", {"revoked": False, "tools": ["files.read"]}, owner)
    provider = store.create("providers", {"enabled": True, "name": "未调用模型"}, owner)
    definition = service.create_definition(owner, {
        "name": "AI执行", "nodes": [{"id": "research", "type": "ai", "goal": "核查资料"}],
    })
    record = transfer_record(transfers)
    process = service.start(owner, {
        "definition_id": definition["id"], "record_id": record["id"], "idempotency_key": record["id"],
        "grant_id": grant["id"], "provider_id": provider["id"],
    })
    with pytest.raises(ConflictError, match="人工审批"):
        do_transfer(service, owner, process, target)
    service.tick()
    running = service.get(owner, process["id"])
    task_before = store.get("tasks", running["ai_task_id"], owner)
    assert running["status"] == "waiting_ai"
    with pytest.raises(ConflictError, match="人工审批"):
        do_transfer(service, owner, running, target)
    assert store.get("tasks", running["ai_task_id"], owner) == task_before
    _, _, human = transfer_process(transfers)
    done = service.act(reviewer, human["id"], {"action": "approve", "version": human["version"]})
    with pytest.raises(ConflictError, match="结束"):
        do_transfer(service, reviewer, done, target)


def test_transfer_notification_contains_only_authorized_pointer(transfers):
    store, owner, reviewer, second, target, _, _, _, service = transfers
    _, _, process = transfer_process(transfers)
    changed = do_transfer(service, reviewer, process, target)
    notifications = [event for event in store.events(target, limit=1000)
                     if event["type"] == "enterprise.process.assigned"]
    assert len(notifications) == 1
    assert notifications[0]["payload"] == {"process_id": process["id"], "node_id": "review"}
    assert not any(event["type"] == "enterprise.process.assigned" for event in store.events(second, limit=1000))
    assert service.get(reviewer, changed["id"])["history"][-1]["action"] == "transfer"
    assert service.get(owner, changed["id"])["version"] == changed["version"]


def test_transfer_does_not_change_other_instances_or_definition(transfers):
    store, owner, reviewer, _, target, _, _, _, service = transfers
    definition, _, process = transfer_process(transfers)
    another_record = transfer_record(transfers, title="第二份合同")
    another = service.start(owner, {
        "definition_id": definition["id"], "record_id": another_record["id"], "idempotency_key": another_record["id"],
    })
    do_transfer(service, reviewer, process, target)
    assert service.get(owner, another["id"]) == another
    assert store.get(DEFINITIONS, definition["id"], owner) == definition


def test_concurrent_approval_and_transfer_apply_exactly_one_change(transfers):
    _, owner, reviewer, _, target, _, _, _, service = transfers
    _, _, process = transfer_process(transfers)
    gate = Barrier(2)

    def attempt(choice):
        gate.wait(timeout=5)
        try:
            if choice == "transfer":
                return do_transfer(service, reviewer, process, target)
            return service.act(reviewer, process["id"], {"action": "approve", "version": process["version"]})
        except ConflictError:
            return None

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(attempt, ("approve", "transfer")))
    assert sum(result is not None for result in results) == 1
    saved = service.get(owner, process["id"])
    assert saved["version"] == process["version"] + 1
    assert sum(entry["action"] in {"approve", "transfer"} for entry in saved["history"]) == 1
    assert saved["status"] in {"completed", "waiting_approval"}


def test_process_start_requires_submit_and_full_visibility_for_all_approvers(transfers):
    store, owner, reviewer, _, _, _, _, _, service = transfers
    policy = AccessPolicy(store)
    definition = service.create_definition(owner, {
        "name": "受限审批", "nodes": [{"id": "review", "type": "approval", "assignee_ids": [reviewer.user_id]}],
    })
    record = transfer_record(transfers)
    request = {"definition_id": definition["id"], "record_id": record["id"], "idempotency_key": "policy-start"}
    saved = policy.save(owner, "contract", {"version": 0, "actions": {"submit": []}})
    with pytest.raises(AccessError):
        service.start(owner, request)
    policy.save(owner, "contract", {
        "version": saved["version"], "fields": {"amount": {"read": [{"type": "owner"}]}},
    })
    with pytest.raises(AccessError, match="字段"):
        service.start(owner, request)
    assert store.list(PROCESSES, owner) == []
    assert store.get(RECORDS, record["id"], owner)["status"] == "draft"


def test_hidden_fields_cannot_be_read_through_process_snapshot_or_approval(transfers):
    store, owner, reviewer, _, target, _, _, _, service = transfers
    _, record, process = transfer_process(transfers)
    AccessPolicy(store).save(owner, "contract", {
        "version": 0, "fields": {"amount": {"read": [{"type": "owner"}]}},
    })
    with pytest.raises(AccessError, match="字段"):
        service.get(reviewer, process["id"])
    assert service.list(reviewer) == []
    assert service.list(reviewer, inbox=True) == []
    with pytest.raises(AccessError, match="字段"):
        service.act(reviewer, process["id"], {"action": "approve", "version": process["version"]})
    with pytest.raises(AccessError, match="字段"):
        do_transfer(service, reviewer, process, target)
    assert store.system_get(PROCESSES, process["id"], owner.tenant_id)["version"] == process["version"]
    assert store.get(RECORDS, record["id"], owner)["status"] == "in_review"


def test_transfer_target_must_have_full_record_read_permission(transfers):
    store, owner, reviewer, _, target, _, _, _, service = transfers
    AccessPolicy(store).save(owner, "contract", {
        "version": 0, "fields": {"amount": {"read": [
            {"type": "owner"}, {"type": "user", "id": reviewer.user_id},
        ]}},
    })
    _, record, process = transfer_process(transfers)
    with pytest.raises(AccessError, match="字段"):
        do_transfer(service, reviewer, process, target)
    assert target.user_id not in service.get(owner, process["id"])["participant_ids"]
    assert service.list(target, inbox=True) == []
    assert store.get(RECORDS, record["id"], owner)["version"] == process["record_version"]


def test_team_ai_cannot_publish_restricted_fields_into_wider_task_audience(transfers):
    store, owner, _, _, _, _, _, _, service = transfers
    AccessPolicy(store).save(owner, "contract", {
        "version": 0, "fields": {"amount": {"read": [{"type": "owner"}]}},
    })
    grant = store.create("grants", {"revoked": False}, owner)
    provider = store.create("providers", {"enabled": True}, owner)
    definition = service.create_definition(owner, {
        "name": "限制字段AI", "nodes": [{"id": "ai", "type": "ai", "goal": "分析资料"}],
    })
    team = transfer_record(transfers)
    with pytest.raises(AccessError, match="字段"):
        service.start(owner, {
            "definition_id": definition["id"], "record_id": team["id"], "idempotency_key": "restricted-team",
            "grant_id": grant["id"], "provider_id": provider["id"],
        })
    private = transfer_record(transfers, scope="private")
    process = service.start(owner, {
        "definition_id": definition["id"], "record_id": private["id"], "idempotency_key": "restricted-private",
        "grant_id": grant["id"], "provider_id": provider["id"],
    })
    assert process["status"] == "dispatching_ai"
    service.tick()
    assert len(store.list("tasks", owner)) == 1
    assert store.list("tasks", owner)[0]["scope"] == "private"


def test_ai_completion_cannot_advance_when_current_authority_no_longer_allows_submit(transfers):
    store, owner, reviewer, _, _, _, _, _, service = transfers
    AccessPolicy(store).save(owner, "contract", {
        "version": 0, "actions": {"submit": [{"type": "admin"}]},
    })
    grant = store.create("grants", {"revoked": False}, owner)
    provider = store.create("providers", {"enabled": True}, owner)
    definition = service.create_definition(owner, {
        "name": "AI后审批", "nodes": [
            {"id": "ai", "type": "ai", "goal": "分析资料", "next": "review"},
            {"id": "review", "type": "approval", "assignee_ids": [reviewer.user_id]},
        ],
    })
    record = transfer_record(transfers)
    process = service.start(owner, {
        "definition_id": definition["id"], "record_id": record["id"], "idempotency_key": "authority-change",
        "grant_id": grant["id"], "provider_id": provider["id"],
    })
    service.tick()
    running = service.get(owner, process["id"])
    artifact = store.create("artifacts", {"status": "verified", "output": {}, "goal_version": 1},
                            owner, task_id=running["ai_task_id"])
    store.update("tasks", running["ai_task_id"], owner, {"status": "completed", "verified_artifact": artifact["id"]})
    with store._transaction() as connection:
        connection.execute("UPDATE users SET role=? WHERE id=?", ("member", owner.user_id))
    service.tick()
    saved = store.system_get(PROCESSES, process["id"], owner.tenant_id)
    assert saved["status"] == "blocked"
    assert saved["current_node"] == "ai"
    assert saved["results"] == {}
    assert service.list(reviewer, inbox=True) == []


@pytest.mark.parametrize("restriction", ["read", "field"])
def test_ai_poll_does_not_consume_verified_output_when_current_read_is_restricted(transfers, restriction):
    store, owner, _, _, _, _, _, _, service = transfers
    settings = ({"actions": {"read": [{"type": "admin"}]}} if restriction == "read" else {
        "fields": {"amount": {"read": [{"type": "admin"}]}},
    })
    AccessPolicy(store).save(owner, "contract", {"version": 0, **settings})
    grant = store.create("grants", {"revoked": False}, owner)
    provider = store.create("providers", {"enabled": True}, owner)
    definition = service.create_definition(owner, {
        "name": "受当前权限约束的AI", "nodes": [{"id": "ai", "type": "ai", "goal": "核查合同"}],
    })
    record = transfer_record(transfers, scope="private")
    process = service.start(owner, {
        "definition_id": definition["id"], "record_id": record["id"], "idempotency_key": "read-change",
        "grant_id": grant["id"], "provider_id": provider["id"],
    })
    service.tick()
    running = service.get(owner, process["id"])
    artifact = store.create("artifacts", {"status": "verified", "output": {}, "goal_version": 1},
                            owner, task_id=running["ai_task_id"])
    store.update("tasks", running["ai_task_id"], owner, {"status": "completed", "verified_artifact": artifact["id"]})
    # Runtime checks current role-derived access, not the earlier Principal or
    # a permissive snapshot from when the task was first dispatched.
    with store._transaction() as connection:
        connection.execute("UPDATE users SET role=? WHERE id=?", ("member", owner.user_id))
    service.tick()
    service.tick()
    saved = store.system_get(PROCESSES, process["id"], owner.tenant_id)
    assert saved["status"] == "blocked"
    assert saved["current_node"] == "ai"
    assert saved["results"] == {}
    assert store.get(RECORDS, record["id"], owner)["status"] == "in_review"
    with pytest.raises(AccessError):
        service.get(owner, process["id"])
