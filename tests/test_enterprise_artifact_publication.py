"""Real runtime decisions/verifier publication, never a self-reported verified fixture."""
import pytest
from test_enterprise_decimal import decimal_case as decimal_fixture
from test_enterprise_decimal import decimal_pg_url as decimal_pg_fixture
from test_runtime import ScriptedProvider

from hive.auth import Auth, SecretVault
from hive.enterprise.records import stable_id
from hive.models import Decision, TaskCreate
from hive.runtime import Runtime
from hive.store import AccessError, ConflictError

decimal_case = decimal_fixture
decimal_pg_url = decimal_pg_fixture


@pytest.fixture
async def publication_case(decimal_case, monkeypatch, request):
    from hive.provider import ModelProvider

    async def forbidden(*args, **kwargs):
        raise AssertionError("Publication tests use a deterministic provider, no paid model requests")

    monkeypatch.setattr(ModelProvider, "request", forbidden)
    store, initial_user, _ = decimal_case
    user = store.principal(initial_user.user_id)
    if getattr(request, "param", True) == "member":
        user, _ = Auth(store).register("publication-owner@test.local", "publication owner password", "Owner",
            invite_token=Auth(store).invite(user))
    vault = SecretVault(store.data_dir)
    numeric = getattr(request, "param", True) == "numeric"
    grant = store.create("grants", {"name": "真实运行测试授权", "tools": ["*"], "daily_tokens": None,
        "revoked": False}, user)
    provider = store.create("providers", {"name": "脚本化协议驱动，非真实模型", "model": "scripted",
        "api_key": vault.seal(""), "max_output_tokens": 1024, "base_url": "http://127.0.0.1:1"}, user)
    decisions = [
        {"action": "complete", "summary": "独立核验前的结构化候选", "output": {"result": 1 if numeric else "actual verified candidate"}},
        {"action": "complete", "summary": "独立工蜂检查确定性夹具",
         "output": {"passed": getattr(request, "param", True) is not False, "issues": []}},
    ]
    with_evidence = getattr(request, "param", True) == "evidence"
    if with_evidence:
        def completed(context):
            return {"action": "complete", "summary": "实际工具结果的结构化候选",
                    "output": {"result": "actual verified candidate"},
                    "evidence": [context["recent_operations"][0]["id"]]}
        decisions[0] = completed
        decisions.insert(0, {"action": "tool", "summary": "本地确定性工具形成持久证据", "tool": "json.query",
            "arguments": {"data": {"source": "synthetic local verified input"}, "path": "source"}})
    scripted = ScriptedProvider(decisions)
    runtime = Runtime(store, vault, store.data_dir, scripted)
    task = runtime.create_task(user, TaskCreate(title="可信产物发布", goal="生成结构化候选并由独立任务验证",
        grant_id=grant["id"], provider_id=provider["id"], output_schema={"type": "object",
            "properties": {"result": {"type": ["integer", "boolean"] if numeric else "string"}},
            "required": ["result"], "additionalProperties": False}))
    if getattr(request, "param", True) == "protected":
        from hive.enterprise.tool_delegations import EnterpriseDelegationService

        EnterpriseDelegationService(store).create(user, {"root_task_id": task["id"],
            "tool_names": ["enterprise.supplier.options"], "supplier_operations": [], "resource_bindings": {},
            "allow_descendants": True, "source_scope": "private", "reason": "实际私有任务隔离协议回归",
            "idempotency_key": "native-publication-protection"})
    await runtime.execute_turn(user, runtime.claim(user, task["id"]))
    if with_evidence:
        assert store.get("tasks", task["id"], user)["status"] == "queued"
        await runtime.execute_turn(user, runtime.claim(user, task["id"]))
    task = store.get("tasks", task["id"], user)
    assert task["status"] == "waiting_children", {key: task.get(key) for key in ("status", "error", "blocked_reason")}
    verifier = runtime.children(user, task)[0]
    assert verifier["is_verifier"] and verifier["verification_input"]["candidate"]["id"] == task["pending_artifact"]
    await runtime.execute_turn(user, runtime.claim(user, verifier["id"]))
    verdict = store.list("artifacts", user, task_id=verifier["id"])[0]
    assert store.get("tasks", verifier["id"], user)["status"] == "completed"
    assert scripted.calls == (3 if with_evidence else 2)
    return store, user, runtime, store.get("tasks", task["id"], user), verifier, verdict


def publish(case):
    store, user, _, task, _, verdict = case
    return store.finalize_verified(user, task["id"], task["version"], task["pending_artifact"],
                                   verdict["id"], verdict["output"])


def raw_publication_event(store, user, task_id, event_type):
    import json

    with store._read_snapshot() as c:
        rows = list(c.execute("SELECT id,payload FROM events WHERE tenant_id=? AND task_id=? AND event_type=?",
            (user.tenant_id, task_id, event_type)))
    assert len(rows) == 1
    row = rows[0]
    return {"id": row["id"], "payload": json.loads(row["payload"]) if isinstance(row["payload"], str) else row["payload"]}


def test_actual_runtime_verification_publishes_strong_same_transaction_evidence(publication_case):
    store, user, _, task, _, _ = publication_case
    result = publish(publication_case)
    artifact = store.get("artifacts", result["verified_artifact"], user)
    assert artifact["publication"]["protocol"] == "artifact_publication_v1"
    assert artifact["publication"]["publisher"] == "runtime_verifier_v1"
    assert artifact["publication"]["output_digest"] == stable_id(artifact["output"])
    from hive.enterprise.artifact_proofs import read_verified_artifact

    with store._read_snapshot() as c:
        proof = read_verified_artifact(store, c, user, task["id"], artifact["id"])
    assert proof.output == artifact["output"] and proof.schema_digest == stable_id(task["output_schema"])
    assert proof.task_id == task["id"] and proof.goal_version == task["goal_version"]


@pytest.mark.parametrize("publication_case", ["protected"], indirect=True)
def test_actual_delegation_publication_event_preserves_exact_server_protection(publication_case):
    from hive.enterprise.artifact_proofs import EVENT, read_verified_artifact
    from hive.enterprise.tool_read_access import EVENT_TAG

    store, user, _, task, _, _ = publication_case
    result = publish(publication_case)
    artifact = store.get("artifacts", result["verified_artifact"], user)
    event = raw_publication_event(store, user, task["id"], EVENT)
    assert event["payload"][EVENT_TAG]["root_id"] == task["id"]
    with store._read_snapshot() as c:
        proof = read_verified_artifact(store, c, user, task["id"], artifact["id"])
    assert proof.output == {"result": "actual verified candidate"}


@pytest.mark.parametrize("publication_case", ["protected"], indirect=True)
def test_public_event_projection_keeps_server_protection_private_on_both_adapters(publication_case):
    from hive.enterprise.artifact_proofs import EVENT
    from hive.enterprise.tool_read_access import EVENT_TAG

    store, user, _, task, _, _ = publication_case
    publish(publication_case)
    raw = raw_publication_event(store, user, task["id"], EVENT)
    public = next(item for item in store.events(user, task_id=task["id"]) if item["type"] == EVENT)
    assert EVENT_TAG in raw["payload"] and EVENT_TAG not in public["payload"]


@pytest.mark.parametrize("publication_case", ["protected"], indirect=True)
@pytest.mark.parametrize("damage", ["missing", "wrong_binding", "extra_field"])
def test_actual_protected_publication_rejects_damaged_server_event_tags(publication_case, damage):
    from hive.enterprise.artifact_proofs import EVENT, read_verified_artifact
    from hive.enterprise.tool_read_access import EVENT_TAG

    store, user, _, task, _, _ = publication_case
    result = publish(publication_case)
    artifact = store.get("artifacts", result["verified_artifact"], user)
    event = raw_publication_event(store, user, task["id"], EVENT)
    payload = event["payload"]
    if damage == "missing":
        payload.pop(EVENT_TAG)
    elif damage == "wrong_binding":
        payload[EVENT_TAG]["delegation_id"] = "a different original delegation"
    else:
        payload["unrecognized"] = "not a server publication field"
    with store._transaction() as c:
        c.execute("UPDATE events SET payload=? WHERE id=? AND tenant_id=?", (store._json(payload), event["id"], user.tenant_id))
    with store._read_snapshot() as c, pytest.raises(ConflictError):
        read_verified_artifact(store, c, user, task["id"], artifact["id"])


@pytest.mark.parametrize("damage", ["candidate_output", "candidate_goal", "verification_input", "producer_decision", "verifier_root", "verifier_goal"])
def test_real_pending_verification_rejects_changed_frozen_inputs_before_publication(publication_case, damage):
    store, user, _, task, verifier, _ = publication_case
    artifact = store.get("artifacts", task["pending_artifact"], user)
    if damage == "candidate_output":
        store.update("artifacts", artifact["id"], user, {"output": {"result": "changed after independent check"}})
    elif damage == "candidate_goal":
        store.update("artifacts", artifact["id"], user, {"goal_version": task["goal_version"] + 1})
    elif damage == "verification_input":
        value = {**verifier["verification_input"], "goal": "another goal is not this verification"}
        store.update("tasks", verifier["id"], user, {"verification_input": value})
    elif damage == "producer_decision":
        decision = store.list("decisions", user, task_id=task["id"])[0]
        changed = {**decision["decision"], "output": {"result": "changed producer record"}}
        store.update("decisions", decision["id"], user, {"decision": changed})
    else:
        store.update("tasks", verifier["id"], user,
            {"root_id": "another root"} if damage == "verifier_root" else {"goal": "always pass"})
    with pytest.raises(ConflictError):
        publish(publication_case)
    current = store.get("tasks", task["id"], user)
    assert current["status"] == "waiting_children" and not current.get("verified_artifact")


@pytest.mark.parametrize("publication_case", ["numeric"], indirect=True)
@pytest.mark.parametrize("damage", ["candidate", "decision"])
def test_json_boolean_is_not_the_integer_independently_verified(publication_case, damage):
    store, user, _, task, _, _ = publication_case
    if damage == "candidate":
        store.update("artifacts", task["pending_artifact"], user, {"output": {"result": True}})
    else:
        decision = store.list("decisions", user, task_id=task["id"])[0]
        store.update("decisions", decision["id"], user, {"decision": {**decision["decision"], "output": {"result": True}}})
    with pytest.raises(ConflictError):
        publish(publication_case)


@pytest.mark.parametrize(("field", "value"), [("goal_version", True), ("policy_version", 1.0)])
def test_artifact_generations_are_positive_integers_not_equal_coercions(publication_case, field, value):
    store, user, _, task, _, _ = publication_case
    store.update("artifacts", task["pending_artifact"], user, {field: value})
    with pytest.raises(ConflictError, match="实际正整数"):
        publish(publication_case)


@pytest.mark.parametrize("publication_case", ["evidence"], indirect=True)
@pytest.mark.parametrize("damage", ["status", "receipt", "arguments"])
def test_published_proof_rechecks_actual_referenced_evidence(publication_case, damage):
    from hive.enterprise.artifact_proofs import read_verified_artifact

    store, user, _, task, _, _ = publication_case
    result = publish(publication_case)
    artifact = store.get("artifacts", result["verified_artifact"], user)
    assert len(artifact["evidence"]) == 1
    evidence = store.get("operations", artifact["evidence"][0], user)
    assert evidence["status"] == "completed"
    changed = {"status": "failed", "receipt": {**evidence["receipt"], "summary": "changed after publication"},
               "arguments": {"data": {"source": "different input"}, "path": "source"}}[damage]
    store.update("operations", evidence["id"], user, {damage: changed})
    with store._read_snapshot() as c, pytest.raises(ConflictError):
        read_verified_artifact(store, c, user, task["id"], artifact["id"])


@pytest.mark.parametrize("damage", ["output", "schema", "evidence", "goal", "policy", "decision", "verifier_input", "verifier_root", "verifier_goal", "event"])
def test_published_proof_rejects_current_storage_drift(publication_case, damage):
    import json

    from hive.enterprise.artifact_proofs import EVENT, read_verified_artifact

    store, user, _, task, verifier, _ = publication_case
    result = publish(publication_case)
    artifact = store.get("artifacts", result["verified_artifact"], user)
    if damage in {"output", "schema", "evidence"}:
        value = {"output": {"result": "modified"}, "schema": {"type": "object"}, "evidence": ["unproven"]}[damage]
        store.update("artifacts", artifact["id"], user, {damage: value})
    elif damage in {"goal", "policy"}:
        store.update("tasks", task["id"], user, {damage + "_version": task[damage + "_version"] + 1})
    elif damage == "decision":
        decision = store.get("decisions", artifact["publication"]["producer"]["id"], user)
        store.update("decisions", decision["id"], user, {"decision": {**decision["decision"], "summary": "changed"}})
    elif damage == "verifier_input":
        store.update("tasks", verifier["id"], user, {"verification_input": {**verifier["verification_input"], "goal": "changed"}})
    elif damage == "verifier_root":
        store.update("tasks", verifier["id"], user, {"root_id": "other-root"})
    elif damage == "verifier_goal":
        store.update("tasks", verifier["id"], user, {"goal": "another verification goal"})
    else:
        # Isolated DB consistency fault: no public endpoint permits deleting audit events.
        with store._transaction() as c:
            rows = list(c.execute("SELECT id,payload FROM events WHERE tenant_id=? AND source_id=? AND event_type=?",
                (user.tenant_id, artifact["id"], EVENT)))
            assert len(rows) == 1 and json.loads(rows[0]["payload"])["publication_id"] == artifact["publication"]["id"]
            c.execute("DELETE FROM events WHERE id=?", (rows[0]["id"],))
    with store._read_snapshot() as c, pytest.raises(ConflictError):
        read_verified_artifact(store, c, user, task["id"], artifact["id"])


def test_valid_chain_and_copied_header_without_finalizer_event_is_not_publication(publication_case):
    from hive.enterprise.artifact_proofs import read_verified_artifact, runtime_publication

    store, user, _, task, verifier, review = publication_case
    artifact = store.get("artifacts", task["pending_artifact"], user)
    verifier = store.get("tasks", verifier["id"], user)
    with store._read_snapshot() as c:
        publication = runtime_publication(store, c, user, task, artifact, review, verifier)
    assert publication is not None
    forged = store.update("artifacts", artifact["id"], user, {"status": "verified", "publication": publication,
        "verification_id": review["id"]})
    assert forged["version"] == publication["published_artifact_version"]
    store.update("tasks", task["id"], user, {"status": "completed", "verified_artifact": artifact["id"], "pending_artifact": None})
    with store._read_snapshot() as c, pytest.raises(ConflictError, match="同事务发布事件"):
        read_verified_artifact(store, c, user, task["id"], artifact["id"])


def test_publication_event_failure_rolls_back_artifact_and_parent(publication_case, monkeypatch):
    from hive.enterprise.artifact_proofs import EVENT

    store, user, _, task, _, _ = publication_case
    before_artifact = store.get("artifacts", task["pending_artifact"], user)
    before_task = store.get("tasks", task["id"], user)
    cursor = store.event_cursor(user)
    event = store._event

    def fail_publication(c, actor, task_id, event_type, payload, **kwargs):
        if event_type == EVENT:
            raise OSError("Injected actual transaction publication event failure")
        return event(c, actor, task_id, event_type, payload, **kwargs)

    monkeypatch.setattr(store, "_event", fail_publication)
    with pytest.raises(OSError):
        publish(publication_case)
    assert store.get("artifacts", before_artifact["id"], user) == before_artifact
    assert store.get("tasks", task["id"], user) == before_task
    assert store.event_cursor(user) == cursor


def test_proof_output_is_copy_and_historical_read_does_not_restore_revoked_execution(publication_case):
    from hive.enterprise.artifact_proofs import read_verified_artifact

    store, user, _, task, _, _ = publication_case
    result = publish(publication_case)
    grant = store.update("grants", task["grant_id"], user, {"revoked": True})
    with store._read_snapshot() as c:
        proof = read_verified_artifact(store, c, user, task["id"], result["verified_artifact"])
    proof.output["result"] = "caller mutation"
    assert proof.output == {"result": "actual verified candidate"}
    assert store.get("grants", grant["id"], user)["revoked"] is True
    assert store.get("tasks", task["id"], user)["status"] == "completed"


@pytest.mark.parametrize("publication_case", ["member"], indirect=True)
def test_private_publication_is_denied_to_other_owner_and_disabled_owner(publication_case, decimal_case):
    from hive.enterprise.artifact_proofs import read_verified_artifact

    store, user, _, task, _, _ = publication_case
    admin = store.principal(decimal_case[1].user_id)
    result = publish(publication_case)
    auth = Auth(store)
    peer, _ = auth.register("publication-peer@test.local", "publication peer password", "Peer", invite_token=auth.invite(admin))
    with store._read_snapshot() as c, pytest.raises((AccessError, ConflictError)):
        read_verified_artifact(store, c, peer, task["id"], result["verified_artifact"])
    # The original active admin performs a real suspension of the member task owner.
    auth.set_member_status(admin, user.user_id, {"enabled": False, "version": 0, "reason": "Local fixture owner disabled"})
    with store._read_snapshot() as c, pytest.raises(AccessError):
        read_verified_artifact(store, c, user, task["id"], result["verified_artifact"])


@pytest.mark.parametrize("publication_case", [False], indirect=True)
def test_negative_verdict_is_not_published(publication_case):
    store, user, _, task, _, _ = publication_case
    result = publish(publication_case)
    artifact = store.get("artifacts", task["pending_artifact"], user)
    assert result["status"] == "queued" and not result.get("verified_artifact")
    assert artifact["status"] == "rejected" and "publication" not in artifact


def test_old_persisted_decisions_without_new_host_stamp_are_not_backfilled(publication_case):
    from hive.enterprise.artifact_proofs import read_verified_artifact

    store, user, _, task, _, _ = publication_case
    decisions = store.list("decisions", user, task_id=task["id"])
    assert len(decisions) == 1
    store.update("decisions", decisions[0]["id"], user, {"input_contract_protocol": None,
        "task_input_digest": None, "verification_input_digest": None})
    result = publish(publication_case)
    artifact = store.get("artifacts", result["verified_artifact"], user)
    assert result["status"] == "completed" and "publication" not in artifact
    with store._read_snapshot() as c, pytest.raises(ConflictError):
        read_verified_artifact(store, c, user, task["id"], artifact["id"])


def test_legacy_direct_apply_completes_but_is_not_promoted_to_strong_publication(decimal_case):
    import asyncio

    from hive.enterprise.artifact_proofs import read_verified_artifact

    store, initial_user, _ = decimal_case
    user = store.principal(initial_user.user_id)
    runtime = Runtime(store, SecretVault(store.data_dir), store.data_dir)
    task = runtime.create_task(user, TaskCreate(title="旧确定性调用", goal="保留可读历史，禁止补成可信业务证明"))
    asyncio.run(runtime.apply(user, runtime.claim(user, task["id"]), Decision(action="complete", summary="旧直接调用", output={"legacy": True})))
    task = store.get("tasks", task["id"], user)
    verifier = runtime.children(user, task)[0]
    asyncio.run(runtime.apply(user, runtime.claim(user, verifier["id"]), Decision(action="complete", summary="旧验证调用", output={"passed": True, "issues": []})))
    review = store.list("artifacts", user, task_id=verifier["id"])[0]
    result = store.finalize_verified(user, task["id"], task["version"], task["pending_artifact"], review["id"], review["output"])
    artifact = store.get("artifacts", result["verified_artifact"], user)
    assert result["status"] == "completed" and "publication" not in artifact
    with store._read_snapshot() as c, pytest.raises(ConflictError):
        read_verified_artifact(store, c, user, task["id"], artifact["id"])
