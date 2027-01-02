from __future__ import annotations

import pytest
from pydantic import ValidationError

from hive.auth import Auth, SecretVault
from hive.enterprise.processes import (
    DEFINITIONS,
    PROCESSES,
    RECORDS,
    ProcessDefinition,
    ProcessService,
)
from hive.runtime import Runtime
from hive.store import AccessError, ConflictError, NotFoundError, Store


@pytest.fixture
def setup(tmp_path):
    store = Store(tmp_path)
    auth = Auth(store)
    owner, _ = auth.register("process-owner@example.com", "long enough password", "发起人")
    reviewer, _ = auth.register(
        "reviewer@example.com", "long enough password", "复核人", invite_token=auth.invite(owner)
    )
    second, _ = auth.register(
        "second@example.com", "long enough password", "第二复核人", invite_token=auth.invite(owner)
    )
    outsider, _ = auth.register("outside@example.com", "long enough password", "其他企业")
    runtime = Runtime(store, SecretVault(tmp_path), tmp_path)
    service = ProcessService(store, runtime)
    grant = store.create("grants", {"name": "当前授权", "tools": ["files.read"], "revoked": False}, owner)
    provider = store.create("providers", {"name": "测试连接", "enabled": True}, owner)
    return store, owner, reviewer, second, outsider, runtime, service, grant, provider


def record(store, owner, *, scope="team", **values):
    return store.create(
        RECORDS,
        {"object_key": "purchase", "title": "设备采购", "values": values or {"amount": 500},
         "schema_revision": 1, "status": "draft"},
        owner, scope=scope,
    )


def approval(service, owner, reviewers, *, all_required=False):
    return service.create_definition(owner, {
        "name": "采购审批", "object_key": "purchase",
        "nodes": [
            {"id": "review", "type": "approval", "title": "预算审核",
             "assignee_ids": [person.user_id for person in reviewers],
             "approval": "all" if all_required else "any", "next": "end"},
            {"id": "end", "type": "end"},
        ],
    })


def start(service, owner, definition, business_record, key="request-1", **extra):
    return service.start(owner, {
        "definition_id": definition["id"], "record_id": business_record["id"],
        "idempotency_key": key, **extra,
    })


def action(service, person, instance, choice="approve"):
    return service.act(person, instance["id"], {"action": choice, "version": instance["version"]})


def ai_definition(service, owner, reviewer=None):
    nodes = [{"id": "research", "type": "ai", "goal": "核对采购资料并提交结果", "next": "end",
              "output_schema": {"type": "object", "properties": {"ok": {"type": "boolean"}},
                                "required": ["ok"], "additionalProperties": False}}]
    if reviewer:
        nodes[0]["next"] = "review"
        nodes.append({"id": "review", "type": "approval", "assignee_ids": [reviewer.user_id], "next": "end"})
    nodes.append({"id": "end", "type": "end"})
    return service.create_definition(owner, {"name": "资料核验", "nodes": nodes})


def complete_task(store, owner, task_id, *, output=None, status="verified", goal_version=1):
    artifact = store.create("artifacts", {
        "status": status, "output": {"ok": True} if output is None else output,
        "summary": "核验完成", "goal_version": goal_version,
    }, owner, task_id=task_id)
    store.update("tasks", task_id, owner, {"status": "completed", "verified_artifact": artifact["id"]})
    return artifact


def test_all_approval_is_assigned_versioned_and_survives_service_restart(setup):
    store, owner, reviewer, second, _, runtime, service, _, _ = setup
    definition = approval(service, owner, [reviewer, second], all_required=True)
    business_record = record(store, owner)
    process = start(service, owner, definition, business_record)
    assert process["status"] == "waiting_approval"
    assert service.list(reviewer, inbox=True)[0]["id"] == process["id"]
    with pytest.raises(AccessError):
        action(service, owner, process)
    updated = action(service, reviewer, process)
    assert updated["status"] == "waiting_approval"
    assert service.list(reviewer, inbox=True) == []
    with pytest.raises(ConflictError):
        action(service, reviewer, process)
    restarted = ProcessService(store, runtime)
    result = action(restarted, second, updated)
    assert result["status"] == "completed"
    saved_record = store.get(RECORDS, business_record["id"], owner)
    assert saved_record["status"] == "approved"
    assert saved_record["active_process_id"] is None
    assert result["history"][0]["actor_id"] == reviewer.user_id


def test_process_access_preserves_tenant_private_and_participant_boundaries(setup):
    store, owner, reviewer, second, outsider, _, service, _, _ = setup
    definition = approval(service, owner, [reviewer])
    process = start(service, owner, definition, record(store, owner))
    with pytest.raises(AccessError):
        service.get(second, process["id"])
    assert service.list(second) == []
    with pytest.raises(NotFoundError):
        service.get(outsider, process["id"])
    private_record = record(store, owner, scope="private")
    with pytest.raises(AccessError, match="私有记录"):
        start(service, owner, definition, private_record, "private")
    assert store.get(RECORDS, private_record["id"], owner)["status"] == "draft"
    assert store.list(PROCESSES, reviewer) == []  # Generic document ACL cannot expose process snapshots.


def test_start_idempotency_and_record_version_fencing(setup):
    store, owner, reviewer, _, _, _, service, _, _ = setup
    definition = approval(service, owner, [reviewer])
    business_record = record(store, owner)
    process = start(service, owner, definition, business_record)
    duplicate = start(service, owner, definition, business_record)
    assert duplicate["id"] == process["id"]
    assert duplicate["version"] == process["version"]
    assert len(store.list(PROCESSES, owner)) == 1
    other_record = record(store, owner)
    with pytest.raises(ConflictError, match="幂等键"):
        start(service, owner, definition, other_record)
    with pytest.raises(ConflictError):
        start(service, owner, definition, business_record, "different-key")
    store.update(RECORDS, business_record["id"], owner, {"values": {"amount": 999}})
    with pytest.raises(ConflictError, match="业务记录版本"):
        action(service, reviewer, process)
    assert service.get(owner, process["id"])["status"] == "waiting_approval"


def test_definition_and_business_values_are_fixed_for_running_instance(setup):
    store, owner, reviewer, second, _, _, service, _, _ = setup
    definition = approval(service, owner, [reviewer])
    business_record = record(store, owner, amount=123)
    process = start(service, owner, definition, business_record)
    changed = [{"id": "new", "type": "approval", "assignee_ids": [second.user_id]}]
    store.update(DEFINITIONS, definition["id"], owner, {"nodes": changed, "start_node": "new"})
    saved = service.get(reviewer, process["id"])
    assert saved["current_node"] == "review"
    assert saved["snapshot"] == {"amount": 123}
    assert action(service, reviewer, saved)["status"] == "completed"


def test_condition_routing_and_rejection_commit_business_state(setup):
    store, owner, reviewer, _, _, _, service, _, _ = setup
    definition = service.create_definition(owner, {
        "name": "按金额路由", "nodes": [
            {"id": "amount", "type": "condition", "condition": {
                "field": "amount", "op": "gt", "value": 100, "true_next": "review", "false_next": "end"}},
            {"id": "review", "type": "approval", "assignee_ids": [reviewer.user_id], "next": "end"},
            {"id": "end", "type": "end"},
        ],
    })
    small = record(store, owner, amount=50)
    assert start(service, owner, definition, small)["status"] == "completed"
    big = record(store, owner, amount=500)
    process = start(service, owner, definition, big, "big")
    assert process["current_node"] == "review"
    assert action(service, reviewer, process, "reject")["status"] == "rejected"
    assert store.get(RECORDS, big["id"], owner)["status"] == "rejected"


def test_reject_branch_end_does_not_turn_rejection_into_approval(setup):
    store, owner, reviewer, _, _, _, service, _, _ = setup
    spec = {
        "name": "明确驳回结束", "nodes": [
            {"id": "review", "type": "approval", "assignee_ids": [reviewer.user_id],
             "next": "yes", "reject_next": "no"},
            {"id": "yes", "type": "end"},
            {"id": "no", "type": "end", "outcome": "rejected"},
        ],
    }
    definition = service.create_definition(owner, spec)
    business_record = record(store, owner)
    process = start(service, owner, definition, business_record)
    result = action(service, reviewer, process, "reject")
    assert result["status"] == "rejected"
    assert store.get(RECORDS, business_record["id"], owner)["status"] == "rejected"
    revisions = store.list("enterprise_record_revisions", owner)
    assert [entry["action"] for entry in revisions] == ["submitted", "rejected"]
    assert [entry["status"] for entry in revisions] == ["in_review", "rejected"]
    spec["nodes"][2].pop("outcome")
    with pytest.raises(ValidationError, match="rejected"):
        ProcessDefinition.model_validate(spec)


def test_rejection_through_condition_remains_rejected_without_new_approval(setup):
    store, owner, reviewer, _, _, _, service, _, _ = setup
    definition = service.create_definition(owner, {
        "name": "条件归档", "nodes": [
            {"id": "review", "type": "approval", "assignee_ids": [reviewer.user_id],
             "next": "end", "reject_next": "route"},
            {"id": "route", "type": "condition", "condition": {
                "field": "amount", "op": "gt", "value": 0, "true_next": "end", "false_next": "end"}},
            {"id": "end", "type": "end"},
        ],
    })
    business_record = record(store, owner)
    process = start(service, owner, definition, business_record)
    assert action(service, reviewer, process, "reject")["status"] == "rejected"
    assert store.get(RECORDS, business_record["id"], owner)["status"] == "rejected"


def test_definition_publication_and_graph_validation(setup):
    _, owner, reviewer, _, outsider, _, service, _, _ = setup
    with pytest.raises(AccessError):
        service.create_definition(reviewer, {"name": "越权发布", "nodes": [{"id": "end", "type": "end"}]})
    with pytest.raises(ValueError, match="有效成员"):
        approval(service, owner, [outsider])
    with pytest.raises(ValidationError):
        ProcessDefinition.model_validate({
            "name": "循环", "nodes": [{"id": "a", "type": "approval", "next": "a"}],
        })
    with pytest.raises(ValidationError):
        ProcessDefinition.model_validate({
            "name": "坏引用", "nodes": [{"id": "a", "type": "approval", "next": "missing"}],
        })
    with pytest.raises(ValidationError):
        ProcessDefinition.model_validate({
            "name": "不支持字段", "nodes": [{"id": "a", "type": "end", "script": "unsafe"}],
        })


def test_ai_dispatch_is_durable_deduplicated_and_requires_verified_artifact(setup):
    store, owner, reviewer, _, _, runtime, service, grant, provider = setup
    definition = ai_definition(service, owner, reviewer)
    business_record = record(store, owner)
    process = start(service, owner, definition, business_record,
                    grant_id=grant["id"], provider_id=provider["id"])
    assert process["status"] == "dispatching_ai"
    assert store.list("tasks", owner) == []
    service.tick()
    current = service.get(owner, process["id"])
    task_id = current["ai_task_id"]
    assert store.get("tasks", task_id, owner)["status"] == "queued"
    assert store.get("tasks", task_id, owner)["scope"] == "team"
    source = store.create("knowledge_sources", {"name": "个人资料"}, owner, scope="private")
    from hive.models import TaskCreate

    with pytest.raises(AccessError, match="shared knowledge"):
        runtime.create_task(owner, TaskCreate(
            title="禁止向团队传播私有资料", goal="核验", scope="team", knowledge_source_ids=[source["id"]]
        ))
    restarted = ProcessService(store, runtime)
    restarted.tick()
    assert len(store.list("tasks", owner)) == 1
    store.update("tasks", task_id, owner, {"status": "completed", "pending_artifact": "not-verified"})
    restarted.tick()
    blocked = service.get(owner, process["id"])
    assert blocked["status"] == "blocked"
    assert "已验证成果" in blocked["error"]
    artifact = complete_task(store, owner, task_id)
    resumed = action(service, owner, blocked, "retry")
    restarted.tick()
    current = service.get(owner, resumed["id"])
    assert current["status"] == "waiting_approval"
    assert current["results"]["research"]["artifact_id"] == artifact["id"]
    assert store.get(RECORDS, business_record["id"], owner)["status"] == "in_review"
    assert action(service, reviewer, current)["status"] == "completed"


def test_dispatch_crash_after_creation_reuses_same_paused_task(setup, monkeypatch):
    store, owner, _, _, _, runtime, service, grant, provider = setup
    definition = ai_definition(service, owner)
    process = start(service, owner, definition, record(store, owner),
                    grant_id=grant["id"], provider_id=provider["id"])
    create = runtime.create_task

    def crash(*args, **kwargs):
        create(*args, **kwargs)
        raise RuntimeError("simulated process interruption")

    monkeypatch.setattr(runtime, "create_task", crash)
    service.tick()
    task = store.list("tasks", owner)[0]
    assert task["status"] == "paused"
    store.update(PROCESSES, process["id"], owner, {"dispatch_until": 0})
    monkeypatch.setattr(runtime, "create_task", create)
    ProcessService(store, runtime).tick()
    assert len(store.list("tasks", owner)) == 1
    assert service.get(owner, process["id"])["ai_task_id"] == task["id"]
    assert store.get("tasks", task["id"], owner)["status"] == "queued"


def test_revoked_authority_blocks_dispatch_without_new_tasks(setup):
    store, owner, _, _, _, _, service, grant, provider = setup
    definition = ai_definition(service, owner)
    process = start(service, owner, definition, record(store, owner),
                    grant_id=grant["id"], provider_id=provider["id"])
    store.update("grants", grant["id"], owner, {"revoked": True})
    service.tick()
    assert store.list("tasks", owner) == []
    assert service.get(owner, process["id"])["status"] == "blocked"
    assert store.get("grants", grant["id"], owner)["revoked"] is True


def test_expired_or_orphaned_shared_authority_cannot_start_ai(setup):
    store, owner, reviewer, _, _, _, service, grant, provider = setup
    definition = ai_definition(service, owner)
    store.update("grants", grant["id"], owner, {"expires_at": 0})
    with pytest.raises(AccessError, match="过期"):
        start(service, owner, definition, record(store, owner),
              grant_id=grant["id"], provider_id=provider["id"])
    shared = store.create("grants", {"name": "成员共享授权", "revoked": False}, reviewer, scope="team")
    with pytest.raises(ConflictError):
        Auth(store).remove_member(owner, reviewer.user_id)
    assert store.principal(reviewer.user_id).user_id == reviewer.user_id
    # The public lifecycle guard prevents creating this orphan now. Simulate a
    # historical database left by an older version to test defensive loading.
    with store._transaction() as connection:
        connection.execute("DELETE FROM users WHERE id=?", (reviewer.user_id,))
    with pytest.raises(AccessError, match="所有者"):
        start(service, owner, definition, record(store, owner), "orphaned",
              grant_id=shared["id"], provider_id=provider["id"])


def test_two_maintenance_instances_do_not_duplicate_ai_dispatch(setup):
    from concurrent.futures import ThreadPoolExecutor

    store, owner, _, _, _, runtime, service, grant, provider = setup
    process = start(service, owner, ai_definition(service, owner), record(store, owner),
                    grant_id=grant["id"], provider_id=provider["id"])
    another = ProcessService(store, runtime)
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = [pool.submit(worker.tick) for worker in (service, another)]
        for result in results:
            result.result()
    service.tick()
    tasks = store.list("tasks", owner)
    assert len(tasks) == 1
    assert service.get(owner, process["id"])["ai_task_id"] == tasks[0]["id"]


def test_authority_revoked_during_dispatch_keeps_task_paused_and_attached(setup, monkeypatch):
    store, owner, _, _, _, runtime, service, grant, provider = setup
    process = start(service, owner, ai_definition(service, owner), record(store, owner),
                    grant_id=grant["id"], provider_id=provider["id"])
    create = runtime.create_task

    def revoke_after_creation(*args, **kwargs):
        task = create(*args, **kwargs)
        store.update("grants", grant["id"], owner, {"revoked": True})
        return task

    monkeypatch.setattr(runtime, "create_task", revoke_after_creation)
    service.tick()
    blocked = service.get(owner, process["id"])
    assert blocked["status"] == "blocked"
    assert blocked["ai_task_id"] == store.list("tasks", owner)[0]["id"]
    assert store.get("tasks", blocked["ai_task_id"], owner)["status"] == "paused"
    action(service, owner, blocked, "cancel")
    service.tick()
    assert store.get("tasks", blocked["ai_task_id"], owner)["status"] == "cancelled"


def test_ai_dependency_recovery_resumes_process_without_replaying_task(setup):
    store, owner, _, _, _, _, service, grant, provider = setup
    process = start(service, owner, ai_definition(service, owner), record(store, owner),
                    grant_id=grant["id"], provider_id=provider["id"])
    service.tick()
    task_id = service.get(owner, process["id"])["ai_task_id"]
    store.update("tasks", task_id, owner, {"status": "blocked", "error": "依赖暂不可用"})
    service.tick()
    assert service.get(owner, process["id"])["status"] == "blocked"
    complete_task(store, owner, task_id)
    service.tick()  # Observe that the independently verified runtime task has recovered.
    service.tick()  # Consume its verified artifact.
    assert service.get(owner, process["id"])["status"] == "completed"
    assert len(store.list("tasks", owner)) == 1


def test_private_ai_business_record_keeps_private_task_scope(setup):
    store, owner, _, _, _, _, service, grant, provider = setup
    process = start(service, owner, ai_definition(service, owner), record(store, owner, scope="private"),
                    grant_id=grant["id"], provider_id=provider["id"])
    service.tick()
    current = service.get(owner, process["id"])
    assert current["record_scope"] == "private"
    assert store.get("tasks", current["ai_task_id"], owner)["scope"] == "private"


def test_unknown_external_operation_is_not_replayed_by_retry(setup):
    store, owner, _, _, _, _, service, grant, provider = setup
    definition = ai_definition(service, owner)
    process = start(service, owner, definition, record(store, owner),
                    grant_id=grant["id"], provider_id=provider["id"])
    service.tick()
    current = service.get(owner, process["id"])
    task_id = current["ai_task_id"]
    store.update("tasks", task_id, owner, {"status": "blocked", "error": "外部结果待核对"})
    store.create("operations", {"status": "unknown", "tool": "external.write"}, owner, task_id=task_id)
    service.tick()
    blocked = service.get(owner, process["id"])
    assert blocked["status"] == "blocked"
    action(service, owner, blocked, "retry")
    service.tick()
    assert store.get("tasks", task_id, owner)["status"] == "blocked"
    assert "不确定" in service.get(owner, process["id"])["error"]
    assert len(store.list("tasks", owner)) == 1


def test_cancel_releases_record_and_cleans_up_ai_after_restart(setup):
    store, owner, _, _, _, runtime, service, grant, provider = setup
    process = start(service, owner, ai_definition(service, owner), record(store, owner),
                    grant_id=grant["id"], provider_id=provider["id"])
    service.tick()
    current = service.get(owner, process["id"])
    cancelled = action(service, owner, current, "cancel")
    assert cancelled["status"] == "cancelled"
    assert store.get(RECORDS, process["record_id"], owner)["status"] == "draft"
    ProcessService(store, runtime).tick()
    assert store.get("tasks", current["ai_task_id"], owner)["status"] == "cancelled"
    assert not service.get(owner, process["id"])["cancellation_pending"]


@pytest.mark.parametrize("operation_status,replay_safe,can_cancel", [
    ("unknown", False, False), ("started", False, False), ("started", True, True),
])
def test_cancel_checks_entire_ai_subtree_before_releasing_business_lock(
    setup, operation_status, replay_safe, can_cancel,
):
    store, owner, _, _, _, runtime, service, grant, provider = setup
    process = start(service, owner, ai_definition(service, owner), record(store, owner),
                    grant_id=grant["id"], provider_id=provider["id"])
    service.tick()
    current = service.get(owner, process["id"])
    root_id = current["ai_task_id"]
    child = runtime.create_task(owner, {"title": "子工蜂", "goal": "处理", "mode": "hybrid"},
                                parent_id=root_id, root_id=root_id)
    grandchild = runtime.create_task(owner, {"title": "孙工蜂", "goal": "处理", "mode": "hybrid"},
                                     parent_id=child["id"], root_id=root_id)
    store.create("operations", {"status": operation_status, "replay_safe": replay_safe},
                 owner, task_id=grandchild["id"])
    if not can_cancel:
        with pytest.raises(ConflictError, match="子工蜂"):
            action(service, owner, current, "cancel")
        assert store.get(RECORDS, process["record_id"], owner)["active_process_id"] == process["id"]
        assert service.get(owner, process["id"])["status"] == "waiting_ai"
        assert store.get("tasks", root_id, owner)["status"] == "queued"
    else:
        assert action(service, owner, current, "cancel")["status"] == "cancelled"
        for task_id in (root_id, child["id"], grandchild["id"]):
            assert store.get("tasks", task_id, owner)["status"] == "cancelled"


@pytest.mark.parametrize("mode", ["orchestrated", "hybrid", "hive", "colony"])
def test_ai_node_execution_mode_is_not_hardcoded(setup, mode):
    store, owner, _, _, _, _, service, grant, provider = setup
    definition = service.create_definition(owner, {
        "name": "模式选择", "nodes": [{"id": "work", "type": "ai", "goal": "核验", "mode": mode}],
    })
    process = start(service, owner, definition, record(store, owner),
                    grant_id=grant["id"], provider_id=provider["id"])
    service.tick()
    task_id = service.get(owner, process["id"])["ai_task_id"]
    assert store.get("tasks", task_id, owner)["mode"] == mode


@pytest.mark.parametrize("output,artifact_status,goal_version", [
    ({"ok": "yes"}, "verified", 1), ({"ok": True}, "schema_validated", 1),
    ({"ok": True}, "verified", 0),
])
def test_invalid_or_stale_ai_output_cannot_complete_business(setup, output, artifact_status, goal_version):
    store, owner, _, _, _, _, service, grant, provider = setup
    process = start(service, owner, ai_definition(service, owner), record(store, owner),
                    grant_id=grant["id"], provider_id=provider["id"])
    service.tick()
    current = service.get(owner, process["id"])
    complete_task(store, owner, current["ai_task_id"], output=output,
                  status=artifact_status, goal_version=goal_version)
    service.tick()
    assert service.get(owner, process["id"])["status"] == "blocked"
    assert store.get(RECORDS, process["record_id"], owner)["status"] == "in_review"
