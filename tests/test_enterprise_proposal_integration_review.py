"""Independent native phase-race review; deterministic providers, never paid models."""
import asyncio
import uuid

import pytest
from test_enterprise_proposal_config import config_case  # noqa: F401
from test_enterprise_proposal_swarm_handoff import colony_adoption_case as colony_fixture
from test_enterprise_proposal_tasks import (  # noqa: F401
    decimal_case,
    decimal_pg_url,
    forbidden_model,
    prepare_case,
    supplier_context,
)
from test_enterprise_swarm_publication import actual_turn
from test_enterprise_swarm_publication import publish as publish_swarm

from hive.enterprise.artifact_proofs import read_verified_artifact
from hive.swarm import MAX_CONSECUTIVE_FAULTS

colony_adoption_case = colony_fixture


async def actual_candidate_and_three_reviews(c, monkeypatch):
    """Real local operation, candidate and frozen three-reviewer quorum."""
    runtime, user, mission, agents, _ = c.swarm
    forager = next(a for a in agents if a["caste"] == "forager")
    builder = next(a for a in agents if a["caste"] == "builder")
    await actual_turn(c.swarm, forager, "investigate", None, {
        "action": "tool", "summary": "生成用于真实回合隔离测试的内部声明",
        "tool": "files.write", "arguments": {"path": "late-turn-evidence.txt", "content": "Local synthetic evidence, not external certification"},
    })
    operation = c.store.list("operations", user, mission["id"])[0]
    assert operation["status"] == "completed"
    await actual_turn(c.swarm, builder, "propose", None, {
        "action": "propose", "summary": "真实工具原件支持的内部声明",
        "output": {"legal": "本地声明", "day": c.until}, "evidence": [operation["id"]],
    })
    candidate = next(row for row in c.store.list("cells", user, mission["id"]) if row["type"] == "candidate")
    with monkeypatch.context() as patch:
        # Defer only automatic scheduling; do not alter any actual vote or quorum.
        patch.setattr(runtime.colony_engine, "check_commitment", lambda *args, **kwargs: False)
        guards = [a for a in agents if a["caste"] == "guard"][:3]
        assert len(guards) == 3
        for guard in guards:
            await actual_turn(c.swarm, guard, "evaluate", candidate["id"], {
                "action": "critique", "summary": "真实持久核验", "stance": "support",
            })


@pytest.mark.asyncio
async def test_late_native_swarm_contract_errors_cannot_block_the_claimed_business_generation(colony_adoption_case, monkeypatch):
    c = colony_adoption_case
    runtime, user, mission, agents, brain = c.swarm
    engine = runtime.colony_engine
    await actual_candidate_and_three_reviews(c, monkeypatch)
    original = c.store.get("tasks", mission["id"], user)
    assert original["status"] == "running" and original["enterprise_proposal_state"] == "modeling"
    release = asyncio.Event()
    all_entered = asyncio.Event()
    entered = 0

    async def delayed_invalid_contract(provider, secret, system, context, contract):
        nonlocal entered
        brain.calls += 1
        entered += 1
        if entered == MAX_CONSECUTIVE_FAULTS:
            all_entered.set()
        await release.wait()
        # A real native turn is already awaiting its deterministic provider.
        # The parser raises its normal ValidationError after another turn publishes.
        return contract.model_validate({"action": "invalid_late_contract"})

    monkeypatch.setattr(brain, "complete", delayed_invalid_contract)
    late_turns = []
    late_agents = [agent for agent in agents if agent["caste"] in {"scout", "forager", "builder"}][:MAX_CONSECUTIVE_FAULTS]
    assert len(late_agents) == MAX_CONSECUTIVE_FAULTS
    for agent in late_agents:
        turn_id = uuid.uuid4().hex
        occupied = engine.colony.occupy(user.tenant_id, agent["id"], turn_id, mission["id"], "investigate", None, "phase-race")
        offer = {"mission": original, "principal": user, "work": "investigate", "focus_id": None, "lens": "evidence"}
        late_turns.append(asyncio.create_task(engine.turn(user.tenant_id, occupied, offer, turn_id)))
    try:
        await asyncio.wait_for(all_entered.wait(), timeout=20)
        published = publish_swarm(c.swarm)
        assert published["status"] == "waiting_proposal" and published["enterprise_proposal_state"] == "verified"
        with c.store._read_snapshot() as connection:
            proof = read_verified_artifact(c.store, connection, user, published["id"], published["verified_artifact"])
        assert proof.output == {"legal": "本地声明", "day": c.until}
        business = runtime.claim(user, published["id"])
        assert business["status"] == "running" and business["lease_epoch"] > original["lease_epoch"]
    finally:
        release.set()
        await asyncio.gather(*late_turns)
    current = c.store.get("tasks", mission["id"], user)
    assert entered == MAX_CONSECUTIVE_FAULTS
    assert current["status"] == "running", current.get("error")
    assert current["lease_epoch"] == business["lease_epoch"]
    assert current["enterprise_proposal_state"] == "verified"
    assert current.get("blocked_reason") == business.get("blocked_reason")


@pytest.mark.asyncio
async def test_replaced_native_agent_turn_errors_cannot_fault_the_same_modeling_root(colony_adoption_case, monkeypatch):
    c = colony_adoption_case
    runtime, user, mission, agents, brain = c.swarm
    engine = runtime.colony_engine
    original = c.store.get("tasks", mission["id"], user)
    assert original["status"] == "running" and original["enterprise_proposal_state"] == "modeling"
    release = asyncio.Event()
    all_entered = asyncio.Event()
    entered = 0

    async def delayed_invalid_contract(provider, secret, system, context, contract):
        nonlocal entered
        brain.calls += 1
        entered += 1
        if entered == MAX_CONSECUTIVE_FAULTS:
            all_entered.set()
        await release.wait()
        return contract.model_validate({"action": "invalid_replaced_turn_contract"})

    monkeypatch.setattr(brain, "complete", delayed_invalid_contract)
    selected = [agent for agent in agents if agent["caste"] in {"scout", "forager", "builder"}][:MAX_CONSECUTIVE_FAULTS]
    assert len(selected) == MAX_CONSECUTIVE_FAULTS
    old_tokens = {}
    new_tokens = {}
    late_turns = []
    for agent in selected:
        token = uuid.uuid4().hex
        old_tokens[agent["id"]] = token
        occupied = engine.colony.occupy(user.tenant_id, agent["id"], token, mission["id"], "investigate", None, "old-model-turn")
        offer = {"mission": original, "principal": user, "work": "investigate", "focus_id": None, "lens": "evidence"}
        late_turns.append(asyncio.create_task(engine.turn(user.tenant_id, occupied, offer, token)))
    try:
        await asyncio.wait_for(all_entered.wait(), timeout=20)
        for agent in selected:
            engine.colony.release(user.tenant_id, agent["id"], old_tokens[agent["id"]], work="investigate", contribution=None)
            token = uuid.uuid4().hex
            new_tokens[agent["id"]] = token
            occupied = engine.colony.occupy(user.tenant_id, agent["id"], token, mission["id"], "investigate", None, "actual-replacement-turn")
            assert occupied["turn_id"] == token and token != old_tokens[agent["id"]]
        before = c.store.get("tasks", mission["id"], user)
        assert before["lease_epoch"] == original["lease_epoch"] and before["enterprise_proposal_state"] == "modeling"
    finally:
        release.set()
        await asyncio.gather(*late_turns)
    current = c.store.get("tasks", mission["id"], user)
    assert entered == MAX_CONSECUTIVE_FAULTS
    assert current["status"] == "running", current.get("error")
    assert current["lease_epoch"] == original["lease_epoch"]
    assert current["enterprise_proposal_state"] == "modeling"
    assert current.get("blocked_reason") == before.get("blocked_reason")
    for agent_id, token in new_tokens.items():
        assert engine.colony.get(user.tenant_id, agent_id)["turn_id"] == token
