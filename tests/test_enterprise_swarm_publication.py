"""Actual durable colony turns with a deterministic protocol provider, no paid models."""
import asyncio
import time
import uuid

import pytest
from test_enterprise_decimal import decimal_case as decimal_fixture
from test_enterprise_decimal import decimal_pg_url as decimal_pg_fixture
from test_runtime import ScriptedProvider

from hive.auth import SecretVault
from hive.models import TaskCreate
from hive.provider import ModelResult
from hive.runtime import Runtime
from hive.store import AccessError, ConflictError

decimal_case = decimal_fixture
decimal_pg_url = decimal_pg_fixture


class ProtocolProvider(ScriptedProvider):
    async def complete(self, provider, secret, system, context, contract):
        self.calls += 1
        item = self.decisions.pop(0)
        body = contract.model_validate(item(context) if callable(item) else item)
        return ModelResult(body, 17, {"deterministic_protocol_fixture": body.model_dump()})


@pytest.fixture
def swarm_case(decimal_case, monkeypatch):
    from hive.provider import ModelProvider

    async def forbidden(*args, **kwargs):
        raise AssertionError("No paid model or network request is permitted")

    monkeypatch.setattr(ModelProvider, "request", forbidden)
    store, initial, _ = decimal_case
    user = store.principal(initial.user_id)
    vault = SecretVault(store.data_dir)
    grant = store.create("grants", {"name": "Publication fixture", "tools": ["*"],
        "daily_tokens": None, "revoked": False}, user)
    provider = store.create("providers", {"name": "deterministic protocol fixture", "model": "scripted",
        "api_key": vault.seal(""), "base_url": "http://127.0.0.1:1", "max_output_tokens": 512}, user)
    brain = ProtocolProvider([])
    runtime = Runtime(store, vault, store.data_dir, brain)
    mission = runtime.create_task(user, TaskCreate(title="Actual swarm publication", goal="Produce a checked local answer",
        mode="colony", grant_id=grant["id"], provider_id=provider["id"], max_steps=100,
        output_schema={"type": "object", "properties": {"answer": {"type": "string"}},
            "required": ["answer"], "additionalProperties": False}))
    engine = runtime.colony_engine
    agents = engine.colony.ensure(user.tenant_id, user.user_id)
    mission = engine.seed(user, mission, agents)
    return runtime, user, mission, agents, brain


async def actual_turn(case, agent, work, focus_id, body):
    runtime, user, mission, _, brain = case
    engine = runtime.colony_engine
    mission = runtime.store.get("tasks", mission["id"], user)
    turn_id = uuid.uuid4().hex
    occupied = engine.colony.occupy(user.tenant_id, agent["id"], turn_id, mission["id"], work, focus_id, "fixture")
    brain.decisions.append(body)
    offer = {"mission": mission, "principal": user, "work": work, "focus_id": focus_id, "lens": "evidence"}
    await engine.turn(user.tenant_id, occupied, offer, turn_id)
    assert not brain.decisions
    records = runtime.store.list("contributions", user, mission["id"])
    record = records[-1]
    assert record["status"] == "applied", record
    return record


async def ready(case, monkeypatch, reviews=2):
    runtime, user, mission, agents, _ = case
    builder = next(a for a in agents if a["caste"] == "builder")
    guards = [a for a in agents if a["caste"] == "guard"][:2]
    await actual_turn(case, builder, "propose", None,
        {"action": "propose", "summary": "Actual durable candidate", "output": {"answer": "local checked result"}})
    candidate = next(c for c in runtime.store.list("cells", user, mission["id"]) if c["type"] == "candidate")
    # Suppress only the scheduler's automatic commitment to inject transaction
    # faults after real turns and real persisted votes, never fabricate proof.
    with monkeypatch.context() as patch:
        patch.setattr(runtime.colony_engine, "check_commitment", lambda *a, **k: False)
        for guard in guards[:reviews]:
            await actual_turn(case, guard, "evaluate", candidate["id"],
                {"action": "critique", "summary": "Checked deterministic fixture", "stance": "support"})
    return candidate


def publish(case):
    from hive.colony import vote_weight
    from hive.comb import View

    runtime, user, mission, _, _ = case
    mission = runtime.store.get("tasks", mission["id"], user)
    cells = runtime.store.list("cells", user, mission["id"])
    weights = {a["id"]: vote_weight(a) for a in runtime.colony_engine.colony.roster(user.tenant_id)}
    assert runtime.colony_engine.check_commitment(user, mission, View(cells), weights)
    return runtime.store.get("tasks", mission["id"], user)


@pytest.mark.asyncio
async def test_actual_swarm_turns_publish_provenance_and_frozen_consensus(swarm_case, monkeypatch):
    runtime, user, mission, _, _ = swarm_case
    candidate = await ready(swarm_case, monkeypatch)
    final = publish(swarm_case)
    artifact = runtime.store.get("artifacts", final["verified_artifact"], user)
    assert artifact["goal_version"] == mission["goal_version"]
    assert artifact["publication"]["publisher"] == "swarm_consensus_v1"
    assert artifact["publication"]["consensus"]["candidate"]["id"] == candidate["id"]
    from hive.enterprise.artifact_proofs import read_verified_artifact

    with runtime.store._read_snapshot() as c:
        proof = read_verified_artifact(runtime.store, c, user, mission["id"], artifact["id"])
    assert proof.output == {"answer": "local checked result"}
    # Future reputation and budget/roster changes cannot rewrite past votes.
    for agent in runtime.colony_engine.colony.roster(user.tenant_id):
        runtime.colony_engine.colony.reward(user.tenant_id, agent["id"], False, amount=100)
    runtime.store.update("tasks", mission["id"], user, {"total_steps_used": 99})
    with runtime.store._read_snapshot() as c:
        assert read_verified_artifact(runtime.store, c, user, mission["id"], artifact["id"]).output == proof.output


@pytest.mark.asyncio
@pytest.mark.parametrize("damage", ["output", "contribution", "turn", "goal", "policy", "vote", "event"])
async def test_strong_reader_rejects_actual_swarm_chain_drift(swarm_case, monkeypatch, damage):
    runtime, user, mission, _, _ = swarm_case
    candidate = await ready(swarm_case, monkeypatch)
    final = publish(swarm_case)
    artifact = runtime.store.get("artifacts", final["verified_artifact"], user)
    cells = runtime.store.list("cells", user, mission["id"])
    critique = next(c for c in cells if c["type"] == "critique")
    target, changes = candidate, {}
    if damage == "output":
        changes = {"output": {"answer": "changed after votes"}}
    elif damage in {"goal", "policy"}:
        changes = {damage + "_version": 2}
    elif damage == "turn":
        changes = {"turn_proof": {}}
    elif damage == "vote":
        target, changes = critique, {"vote_snapshot": {"weight": 1.0}}
    elif damage == "contribution":
        record = runtime.store.get("contributions", candidate["contribution_id"], user)
        runtime.store.update("contributions", record["id"], user,
            {"contribution": {**record["contribution"], "output": {"answer": "different"}}})
    else:
        with runtime.store._transaction() as c:
            c.execute("DELETE FROM events WHERE tenant_id=? AND source_id=? AND event_type=?",
                (user.tenant_id, candidate["id"], "colony.cell.recorded"))
    if changes:
        runtime.store.update("cells", target["id"], user, changes)
    from hive.enterprise.artifact_proofs import read_verified_artifact

    with runtime.store._read_snapshot() as c, pytest.raises(ConflictError):
        read_verified_artifact(runtime.store, c, user, mission["id"], artifact["id"])


@pytest.mark.asyncio
async def test_publication_event_error_rolls_back_candidate_artifact_and_task(swarm_case, monkeypatch):
    runtime, user, mission, _, _ = swarm_case
    candidate = await ready(swarm_case, monkeypatch)
    prior = runtime.store.get("tasks", mission["id"], user)
    original = runtime.store._event

    def fail(c, actor, task_id, event_type, payload, **kwargs):
        if event_type == "artifact.published":
            raise OSError("Injected same-transaction publication fault")
        return original(c, actor, task_id, event_type, payload, **kwargs)

    monkeypatch.setattr(runtime.store, "_event", fail)
    with pytest.raises(OSError):
        publish(swarm_case)
    assert runtime.store.get("tasks", mission["id"], user) == prior
    assert runtime.store.get("cells", candidate["id"], user)["status"] == "open"
    assert runtime.store.list("artifacts", user, mission["id"]) == []


@pytest.mark.asyncio
async def test_old_goal_cells_do_not_participate_or_complete_new_goal(swarm_case, monkeypatch):
    runtime, user, mission, agents, _ = swarm_case
    await ready(swarm_case, monkeypatch)
    runtime.store.update("tasks", mission["id"], user, {"goal_version": 2, "goal": "Different goal"})
    current = runtime.store.get("tasks", mission["id"], user)
    agent = next(a for a in agents if a["caste"] == "builder")
    context, view, weights = runtime.colony_engine.perceive(user, agent, current,
        {"work": "propose", "focus_id": None})
    assert not view.candidates and not context["comb"]["candidates"]
    assert not runtime.colony_engine.check_commitment(user, current, view, weights)
    assert runtime.store.get("tasks", mission["id"], user)["status"] == "running"
    assert len(runtime.store.list("cells", user, mission["id"])) >= 4


@pytest.mark.asyncio
@pytest.mark.parametrize("stop", ["pause", "cancel", "grant", "lease", "policy", "goal"])
async def test_ready_votes_cannot_revive_stopped_or_changed_execution(swarm_case, monkeypatch, stop):
    from hive.enterprise.swarm_publication import publish as commit

    runtime, user, mission, _, _ = swarm_case
    candidate = await ready(swarm_case, monkeypatch)
    if stop in {"pause", "cancel"}:
        runtime.control(user, mission["id"], stop)
    elif stop == "grant":
        runtime.store.update("grants", mission["grant_id"], user, {"revoked": True})
    else:
        key = {"lease": "lease_epoch", "policy": "policy_version", "goal": "goal_version"}[stop]
        runtime.store.update("tasks", mission["id"], user, {key: mission[key] + 1})
    before = runtime.store.get("tasks", mission["id"], user)
    with pytest.raises((AccessError, ConflictError)):
        commit(runtime, user, mission, candidate["id"])
    assert runtime.store.get("tasks", mission["id"], user) == before
    assert runtime.store.get("cells", candidate["id"], user)["status"] == "open"
    assert runtime.store.list("artifacts", user, mission["id"]) == []


@pytest.mark.asyncio
async def test_concurrent_publishers_commit_exactly_one_artifact_event_and_pointer(swarm_case, monkeypatch):
    from hive.enterprise.swarm_publication import publish as commit

    runtime, user, mission, _, _ = swarm_case
    candidate = await ready(swarm_case, monkeypatch)
    results = await asyncio.gather(*(asyncio.to_thread(commit, runtime, user, mission, candidate["id"]) for _ in range(2)),
        return_exceptions=True)
    assert sum(isinstance(value, tuple) for value in results) == 1
    assert sum(isinstance(value, ConflictError) for value in results) == 1
    artifacts = runtime.store.list("artifacts", user, mission["id"])
    assert len(artifacts) == 1
    current = runtime.store.get("tasks", mission["id"], user)
    assert current["status"] == "completed" and current["verified_artifact"] == artifacts[0]["id"]
    with runtime.store._read_snapshot() as c:
        events = list(c.execute("SELECT id FROM events WHERE task_id=? AND event_type=?", (mission["id"], "artifact.published")))
    assert len(events) == 1


@pytest.mark.asyncio
async def test_future_step_pressure_cannot_silently_lower_existing_candidate_quorum(swarm_case, monkeypatch):
    from hive.comb import View

    runtime, user, mission, agents, _ = swarm_case
    candidate = await ready(swarm_case, monkeypatch, reviews=1)
    runtime.store.update("tasks", mission["id"], user, {"total_steps_used": 85})
    current = runtime.store.get("tasks", mission["id"], user)
    assert not runtime.colony_engine.check_commitment(user, current,
        View(runtime.store.list("cells", user, mission["id"])), {})
    guard = [a for a in agents if a["caste"] == "guard"][1]
    await actual_turn(swarm_case, guard, "evaluate", candidate["id"],
        {"action": "critique", "summary": "Second real frozen review", "stance": "support"})
    current = runtime.store.get("tasks", mission["id"], user)
    artifact = runtime.store.get("artifacts", current["verified_artifact"], user)
    snapshot = artifact["publication"]["consensus"]["quorum_snapshot"]
    assert snapshot["effective_quorum"] == 2 and snapshot["total_steps_used"] == 1


@pytest.mark.asyncio
async def test_final_task_write_failure_rolls_back_already_written_artifact_and_event(swarm_case, monkeypatch):
    runtime, user, mission, _, _ = swarm_case
    candidate = await ready(swarm_case, monkeypatch)
    before = runtime.store.get("tasks", mission["id"], user)
    update = runtime.store._update

    def fail(c, document, actor, changes, *args, **kwargs):
        if document["kind"] == "tasks" and changes.get("status") == "completed":
            raise OSError("Injected final Task pointer storage fault")
        return update(c, document, actor, changes, *args, **kwargs)

    monkeypatch.setattr(runtime.store, "_update", fail)
    with pytest.raises(OSError):
        publish(swarm_case)
    assert runtime.store.get("tasks", mission["id"], user) == before
    assert runtime.store.get("cells", candidate["id"], user)["status"] == "open"
    assert not runtime.store.list("artifacts", user, mission["id"])
    with runtime.store._read_snapshot() as c:
        assert not list(c.execute("SELECT id FROM events WHERE task_id=? AND event_type=?", (mission["id"], "artifact.published")))


@pytest.mark.asyncio
async def test_legacy_running_mission_receives_new_native_seed_without_relabeling_old_records(swarm_case):
    runtime, user, mission, agents, _ = swarm_case
    store = runtime.store
    with store._transaction() as c:
        c.execute("DELETE FROM events WHERE task_id=? AND event_type=?", (mission["id"], "colony.cell.recorded"))
        c.execute("DELETE FROM documents WHERE task_id=? AND kind=?", (mission["id"], "cells"))
    old, _ = store.create_once("cells", {"type": "question", "text": mission["goal"], "status": "open",
        "author_handle": "legacy", "parent_id": None}, user, f"colony-root:{mission['id']}:1", task_id=mission["id"])
    assert await runtime.colony_engine.tick(time.time(), 0) == 0
    current = store.get("tasks", mission["id"], user)
    _, view, _ = runtime.colony_engine.perceive(user, agents[0], current, {"work": "decompose", "focus_id": None})
    assert view.root and view.root["cell_protocol"] == "swarm_seed_v1" and view.root["id"] != old["id"]
    assert store.get("cells", old["id"], user) == old


@pytest.mark.asyncio
async def test_forged_native_header_without_actual_handoff_event_never_enters_model_context(swarm_case):
    from hive.enterprise.artifact_proofs import task_input_digest

    runtime, user, mission, agents, _ = swarm_case
    fake = runtime.store.create("cells", {"type": "candidate", "status": "open", "output": {"answer": "forged"},
        "cell_protocol": "swarm_cell_v1", "goal_version": 1, "policy_version": 1,
        "task_input_digest": task_input_digest(mission)}, user, task_id=mission["id"])
    context, view, _ = runtime.colony_engine.perceive(user, agents[0], mission, {"work": "propose", "focus_id": None})
    assert fake["id"] not in view.by_id and not context["comb"]["candidates"]
    assert runtime.store.get("cells", fake["id"], user) == fake


@pytest.mark.asyncio
async def test_actual_refinement_findings_tool_receipts_and_independent_reviews_have_dual_database_proof(swarm_case):
    from test_colony import ColonyBrain, run

    from hive.enterprise.artifact_proofs import read_verified_artifact

    runtime, user, mission, _, _ = swarm_case
    runtime.provider = ColonyBrain()
    final = await run(runtime, user, mission, ticks=160)
    assert final["status"] == "completed", final.get("error")
    artifact = runtime.store.get("artifacts", final["verified_artifact"], user)
    assert artifact["consensus"]["revision"] == 2 and artifact["evidence"]
    assert artifact["publication"]["consensus"]["cells"]
    with runtime.store._read_snapshot() as c:
        assert read_verified_artifact(runtime.store, c, user, mission["id"], artifact["id"]).output == artifact["output"]


@pytest.mark.asyncio
@pytest.mark.parametrize("takeover", [False, True])
async def test_model_return_from_expired_or_replaced_actual_agent_turn_cannot_post_candidate(swarm_case, takeover):
    runtime, user, mission, agents, brain = swarm_case
    agent = next(a for a in agents if a["caste"] == "builder")
    engine = runtime.colony_engine
    turn_id = uuid.uuid4().hex
    occupied = engine.colony.occupy(user.tenant_id, agent["id"], turn_id, mission["id"], "propose", None, "actual old turn")

    def expires_in_flight(context):
        runtime.store.system_mutate("agents", agent["id"], user.tenant_id, lambda a: {"lease_until": time.time() - 1})
        if takeover:
            engine.colony.occupy(user.tenant_id, agent["id"], "actual-new-turn", mission["id"], "propose", None, "actual takeover")
        return {"action": "propose", "summary": "Old turn cannot publish", "output": {"answer": "late result"}}

    brain.decisions.append(expires_in_flight)
    await engine.turn(user.tenant_id, occupied,
        {"mission": mission, "principal": user, "work": "propose", "focus_id": None}, turn_id)
    assert not any(cell["type"] == "candidate" for cell in runtime.store.list("cells", user, mission["id"]))
    assert runtime.store.get("tasks", mission["id"], user)["status"] == "running"
    assert engine.mission_faults[mission["id"]] == 0
    if takeover:
        assert engine.colony.get(user.tenant_id, agent["id"])["turn_id"] == "actual-new-turn"


@pytest.mark.asyncio
async def test_ordinary_team_colony_still_completes_atomically_without_claiming_private_strong_proof(swarm_case, monkeypatch):
    from hive.enterprise.artifact_proofs import read_verified_artifact

    runtime, user, original, agents, brain = swarm_case
    task = runtime.create_task(user, TaskCreate(title="Existing team colony", goal="Keep existing team completion",
        scope="team", mode="colony", grant_id=original["grant_id"], provider_id=original["provider_id"]))
    task = runtime.colony_engine.seed(user, task, agents)
    team_case = runtime, user, task, agents, brain
    await ready(team_case, monkeypatch)
    final = publish(team_case)
    artifact = runtime.store.get("artifacts", final["verified_artifact"], user)
    assert final["status"] == "completed" and artifact["scope"] == "team" and artifact["status"] == "verified"
    assert "publication" not in artifact
    with runtime.store._read_snapshot() as c:
        assert not list(c.execute("SELECT id FROM events WHERE task_id=? AND event_type=?", (task["id"], "artifact.published")))
        with pytest.raises(ConflictError):
            read_verified_artifact(runtime.store, c, user, task["id"], artifact["id"])


@pytest.mark.asyncio
async def test_swarm_strong_read_checks_actual_chain_without_mutating_any_document_or_event(swarm_case, monkeypatch):
    from hive.enterprise.artifact_proofs import read_verified_artifact

    runtime, user, mission, _, _ = swarm_case
    await ready(swarm_case, monkeypatch)
    final = publish(swarm_case)

    def raw():
        with runtime.store._read_snapshot() as c:
            return [dict(row) for row in c.execute("SELECT * FROM documents ORDER BY kind,id")], [
                dict(row) for row in c.execute("SELECT * FROM events ORDER BY id")]

    before = raw()
    for _ in range(2):
        with runtime.store._read_snapshot() as c:
            assert read_verified_artifact(runtime.store, c, user, mission["id"], final["verified_artifact"]).output
    assert raw() == before


@pytest.mark.asyncio
async def test_actual_enterprise_delegation_preserves_server_event_protection_in_swarm_publication(swarm_case, monkeypatch):
    from hive.enterprise.apps import APP_BY_KEY
    from hive.enterprise.artifact_proofs import read_verified_artifact
    from hive.enterprise.records import RecordService
    from hive.enterprise.tool_delegations import EnterpriseDelegationService
    from hive.enterprise.tool_models import TOOL_NAMES

    runtime, user, mission, agents, brain = swarm_case
    store = runtime.store
    runtime.control(user, mission["id"], "pause")
    records = RecordService(store)
    records.install(user, APP_BY_KEY["procurement"])
    supplier = records.create(user, {"object_key": "supplier", "title": "Private current resource", "scope": "private",
        "values": {"supplier_code": uuid.uuid4().hex, "company_name": "Declared fixture company", "qualification": "local fixture"}})
    delegation = EnterpriseDelegationService(store).create(user, {"root_task_id": mission["id"],
        "tool_names": list(TOOL_NAMES[:1]), "supplier_operations": ["registration"],
        "resource_bindings": {"supplier_ids": [supplier["id"]]}, "source_scope": "private",
        "allow_descendants": True, "reason": "Actual owner delegation, fixture only", "idempotency_key": uuid.uuid4().hex})
    runtime.control(user, mission["id"], "resume")
    mission = runtime.colony_engine.seed(user, store.get("tasks", mission["id"], user), agents)
    protected = runtime, user, mission, agents, brain
    await ready(protected, monkeypatch)
    final = publish(protected)
    artifact = store.get("artifacts", final["verified_artifact"], user)
    with store._read_snapshot() as c:
        rows = list(c.execute("SELECT payload FROM events WHERE source_id=? AND event_type=?", (artifact["id"], "artifact.published")))
        import json

        assert json.loads(rows[0]["payload"])["_enterprise_task_protection"]["delegation_id"] == delegation["id"]
        assert read_verified_artifact(store, c, user, mission["id"], artifact["id"]).output == artifact["output"]


@pytest.mark.asyncio
@pytest.mark.parametrize("decimal_case", ["postgres"], indirect=True)
async def test_actual_postgres_single_connection_pool_can_publish_and_read_without_nested_connection(swarm_case, monkeypatch):
    from hive.enterprise.artifact_proofs import read_verified_artifact
    from hive.postgres import PostgresStore

    original, user, mission, agents, brain = swarm_case
    small = PostgresStore(original.store.data_dir, original.store.database_url, pool_size=1)
    try:
        runtime = Runtime(small, original.vault, small.data_dir, brain)
        case = runtime, user, mission, agents, brain
        await ready(case, monkeypatch)
        final = publish(case)
        with small._read_snapshot() as c:
            assert read_verified_artifact(small, c, user, mission["id"], final["verified_artifact"]).output
    finally:
        small.close()


@pytest.mark.asyncio
async def test_late_review_after_valid_refutation_is_recorded_without_fault_or_vote(swarm_case, monkeypatch):
    """An already-admitted reviewer sees an open candidate, but returns after the quorum."""
    runtime, user, mission, agents, brain = swarm_case
    store, engine = runtime.store, runtime.colony_engine
    guards = [agent for agent in agents if agent["caste"] == "guard"]
    last = guards[-1]
    candidate = await ready(swarm_case, monkeypatch, reviews=0)
    original_apply = engine.apply

    async def other_reviews_first(principal, tenant, agent, current, offer, move, record, view, weights, turn_id):
        if agent["id"] == last["id"]:
            assert view.by_id[candidate["id"]]["status"] == "open"
            for guard in guards[:-1]:
                await actual_turn(swarm_case, guard, "evaluate", candidate["id"], {
                    "action": "critique", "stance": "refute", "severity": "critical",
                    "summary": "Independent evidence check failed", "issues": ["Missing evidence"],
                })
                if store.get("cells", candidate["id"], user)["status"] == "refuted":
                    break
            assert store.get("cells", candidate["id"], user)["status"] == "refuted"
        return await original_apply(principal, tenant, agent, current, offer, move, record, view, weights, turn_id)

    monkeypatch.setattr(engine, "apply", other_reviews_first)
    turn_id = uuid.uuid4().hex
    mission = store.get("tasks", mission["id"], user)
    occupied = engine.colony.occupy(user.tenant_id, last["id"], turn_id, mission["id"], "evaluate",
                                   candidate["id"], "late review")
    brain.decisions.append({"action": "critique", "summary": "Review still in flight", "stance": "support"})
    await engine.turn(user.tenant_id, occupied, {
        "mission": mission, "principal": user, "work": "evaluate", "focus_id": candidate["id"], "lens": "evidence",
    }, turn_id)
    matching = [row for row in store.list("contributions", user, mission["id"]) if row["turn_id"] == turn_id]
    assert len(matching) == 1 and matching[0]["status"] == "superseded"
    assert engine.mission_faults[mission["id"]] == 0
    assert store.get("tasks", mission["id"], user)["status"] == "running"
    assert store.get("cells", candidate["id"], user)["status"] == "refuted"
    assert not [c for c in store.list("cells", user, mission["id"])
                if c.get("type") == "critique" and c.get("author_id") == last["id"]]
    released = engine.colony.get(user.tenant_id, last["id"])
    assert not released["turn_id"] and released["stats"]["failed"] == 0
    assert released["stats"]["tokens"] == 17 and not released["stats"].get("work", {}).get("evaluate")
    with store._read_snapshot() as c:
        assert not list(c.execute("SELECT id FROM events WHERE task_id=? AND event_type=?",
                                  (mission["id"], "worker.fault")))


@pytest.mark.asyncio
async def test_queued_review_that_closed_before_dispatch_does_not_spend_or_penalise(swarm_case, monkeypatch):
    """A valid offer can become stale while its worker is waiting for a CPU slot."""
    runtime, user, mission, agents, brain = swarm_case
    store, engine = runtime.store, runtime.colony_engine
    guards = [agent for agent in agents if agent["caste"] == "guard"]
    last = guards[-1]
    candidate = await ready(swarm_case, monkeypatch, reviews=0)
    turn_id = uuid.uuid4().hex
    mission = store.get("tasks", mission["id"], user)
    occupied = engine.colony.occupy(user.tenant_id, last["id"], turn_id, mission["id"], "evaluate",
                                   candidate["id"], "waiting to review")
    for guard in guards[:-1]:
        await actual_turn(swarm_case, guard, "evaluate", candidate["id"], {
            "action": "critique", "stance": "refute", "severity": "critical",
            "summary": "Independent evidence check failed", "issues": ["Missing evidence"],
        })
        if store.get("cells", candidate["id"], user)["status"] == "refuted":
            break
    assert store.get("cells", candidate["id"], user)["status"] == "refuted"
    calls = brain.calls
    before = store.get("tasks", mission["id"], user)
    brain.decisions.append({"action": "critique", "summary": "Do not dispatch", "stance": "support"})
    await engine.turn(user.tenant_id, occupied, {
        "mission": mission, "principal": user, "work": "evaluate", "focus_id": candidate["id"], "lens": "evidence",
    }, turn_id)
    assert brain.calls == calls and len(brain.decisions) == 1
    assert not [c for c in store.list("contributions", user, mission["id"]) if c["turn_id"] == turn_id]
    after = store.get("tasks", mission["id"], user)
    for field in ("status", "total_steps_used", "tokens_used"):
        assert before.get(field) == after.get(field)
    released = engine.colony.get(user.tenant_id, last["id"])
    assert not released["turn_id"] and released["stats"]["failed"] == 0
    assert released["stats"]["tokens"] == 0 and released["thresholds"] == occupied["thresholds"]
    with store._read_snapshot() as c:
        assert not list(c.execute("SELECT id FROM events WHERE task_id=? AND event_type=?",
                                  (mission["id"], "worker.fault")))


@pytest.mark.asyncio
async def test_finalized_mission_cannot_reward_a_late_review(swarm_case, monkeypatch):
    # Two independent approvals arrive first. A third reviewer has already
    # consumed model tokens when the delivery is sealed.
    runtime, user, mission, agents, brain = swarm_case
    store, engine = runtime.store, runtime.colony_engine
    candidate = await ready(swarm_case, monkeypatch, reviews=2)
    guard = [item for item in agents if item["caste"] == "guard"][-1]
    original_apply = engine.apply
    final_id = []

    async def finish_first(*args):
        final_id.append(publish(swarm_case)["verified_artifact"])
        return await original_apply(*args)

    monkeypatch.setattr(engine, "apply", finish_first)
    turn_id = uuid.uuid4().hex
    mission = store.get("tasks", mission["id"], user)
    occupied = engine.colony.occupy(user.tenant_id, guard["id"], turn_id, mission["id"], "evaluate",
                                   candidate["id"], "last reviewer")
    brain.decisions.append({"action": "critique", "summary": "Returned after completion", "stance": "support"})
    await engine.turn(user.tenant_id, occupied, {
        "mission": mission, "principal": user, "work": "evaluate", "focus_id": candidate["id"], "lens": "evidence",
    }, turn_id)
    final = store.get("tasks", mission["id"], user)
    assert final["status"] == "completed" and final_id == [final["verified_artifact"]]
    reviews = [c for c in store.list("cells", user, mission["id"]) if c.get("type") == "critique"]
    assert len(reviews) == 2 and guard["id"] not in {r["author_id"] for r in reviews}
    received = [r for r in store.list("contributions", user, mission["id"]) if r.get("turn_id") == turn_id]
    assert len(received) == 1 and received[0]["status"] == "recorded"
    released = engine.colony.get(user.tenant_id, guard["id"])
    assert not released["turn_id"] and released["stats"]["tokens"] == 17
    assert released["stats"]["failed"] == 0 and released["thresholds"] == occupied["thresholds"]
    assert not released["stats"]["contributions"] and not released["stats"]["work"]
