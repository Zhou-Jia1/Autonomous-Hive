"""Colony mode: division of labour, stigmergic comb and quorum commitment."""

import asyncio
import random
import time

import pytest

from hive.colony import (
    DEFAULT_ROSTER,
    THRESHOLDS,
    Colony,
    engagement,
    entropy_of_labour,
    reinforce,
    vote_weight,
)
from hive.comb import EVAPORATION_SECONDS, View, deposit, quorum_for, strength, tally, verdict
from hive.models import TaskCreate
from hive.provider import ModelResult
from hive.runtime import Runtime
from hive.store import ConflictError

# ----------------------------------------------------------------------
# Pure dynamics
# ----------------------------------------------------------------------


def test_response_threshold_engagement_and_specialisation():
    assert engagement(0, 0.5) == 0
    assert engagement(1.0, 1.0) == pytest.approx(0.5)
    assert engagement(2.0, 0.4) > 0.95 and engagement(0.5, 3.0) < 0.05
    thresholds = dict(THRESHOLDS["scout"])
    learned = reinforce(thresholds, "investigate")
    assert learned["investigate"] < thresholds["investigate"]
    assert all(learned[work] > thresholds[work] for work in thresholds if work != "investigate")
    for _ in range(500):
        learned = reinforce(learned, "investigate")
    assert learned["investigate"] == pytest.approx(0.15) and max(learned.values()) <= 6.0


def test_pheromone_evaporates_and_deposits_are_bounded():
    now = 1000.0
    cell = {"pheromone": 2.0, "pheromone_t": now}
    assert strength(cell, now + EVAPORATION_SECONDS) == pytest.approx(2.0 / 2.718281828, rel=1e-3)
    assert deposit(cell, -50, now)["pheromone"] == 0.05
    assert deposit(cell, 50, now)["pheromone"] == 8.0


def test_quorum_tally_requires_independent_weighted_support():
    candidate = {"id": "c", "author_id": "a"}
    weights = {"a": 1.0, "g1": 0.8, "g2": 0.8, "g3": 0.3}
    reviews = [
        {"author_id": "a", "stance": "support"},  # self-review is ignored
        {"author_id": "g1", "stance": "support"},
    ]
    result = tally(candidate, reviews, weights)
    assert result["supporters"] == ["g1"] and verdict(result, 2) == "pending"
    reviews.append({"author_id": "g2", "stance": "support"})
    assert verdict(tally(candidate, reviews, weights), 2) == "commit"
    reviews.append({"author_id": "g3", "stance": "refute", "severity": "critical", "issues": ["Wrong year"]})
    blocked = tally(candidate, reviews, weights)
    assert blocked["critical"] and verdict(blocked, 2) == "pending" and blocked["issues"] == ["Wrong year"]
    rejected = tally(candidate, [{"author_id": g, "stance": "refute", "severity": "major", "issues": ["x"]} for g in ("g1", "g2")], weights)
    assert verdict(rejected, 2) == "refuted"


def test_quorum_policy_and_urgency():
    assert quorum_for({"acceptance": []}) == 2
    assert quorum_for({"acceptance": ["cite sources"]}) == 3
    assert quorum_for({"quorum": 5, "max_steps": 100, "total_steps_used": 85}) == 4


def test_comb_offers_follow_the_state_of_collective_work():
    now = time.time()
    root = {"id": "q0", "type": "question", "text": "Goal", "status": "open", "pheromone": 2.0, "pheromone_t": now}
    mission = {"id": "m", "acceptance": []}
    first = View([root], now).offers(mission, {})
    assert {offer["work"] for offer in first} == {"decompose", "investigate"}
    sub = {**root, "id": "q1", "text": "Sub", "parent_id": "q0", "pheromone": 1.2}
    finding = {"id": "f1", "type": "finding", "question_id": "q1", "status": "active", "author_id": "s1", "evidence": ["op"]}
    candidate = {"id": "c1", "type": "candidate", "status": "open", "author_id": "b1", "pheromone": 1.3, "pheromone_t": now}
    offers = View([root, sub, finding, candidate], now).offers(mission, {})
    evaluate = next(offer for offer in offers if offer["work"] == "evaluate")
    assert evaluate["author_id"] == "b1" and evaluate["lens"] == "evidence"
    assert not any(offer["work"] == "propose" for offer in offers), "no re-proposals while a candidate is under review"
    fresh = View([root, sub, finding], now).offers(mission, {})
    assert next(offer for offer in fresh if offer["work"] == "propose")["capacity"] == 2, "two independent alternatives"
    refute = {"id": "k1", "type": "critique", "candidate_id": "c1", "author_id": "g1", "stance": "refute", "severity": "critical", "issues": ["gap"]}
    offers = View([root, sub, finding, candidate, refute], now).offers(mission, {"g1": 1.0})
    refine = next(offer for offer in offers if offer["work"] == "refine")
    assert refine["prefer_id"] == "b1"
    assert next(offer for offer in offers if offer["work"] == "evaluate")["reviewed_by"] == ["g1"]


# ----------------------------------------------------------------------
# Colony roster
# ----------------------------------------------------------------------


def test_colony_bootstrap_lifecycle_and_brood_regulation(environment):
    store, user, *_ = environment
    colony = Colony(store, seed=1)
    roster = colony.ensure(user.tenant_id, user.user_id)
    assert len(roster) == sum(DEFAULT_ROSTER.values())
    assert len(colony.ensure(user.tenant_id, user.user_id)) == len(roster)  # idempotent
    assert roster[0]["handle"] == "orc-01" and {agent["caste"] for agent in roster} == set(DEFAULT_ROSTER)

    scout = next(agent for agent in roster if agent["caste"] == "scout")
    turn = colony.occupy(user.tenant_id, scout["id"], "t1", "m1", "investigate", "q1", "Investigating")
    with pytest.raises(ConflictError):
        colony.occupy(user.tenant_id, scout["id"], "t2", "m1", "investigate", "q1", "again")
    released = colony.release(user.tenant_id, scout["id"], turn["turn_id"], work="investigate", contribution="report", tokens=99)
    assert released["state"] == "idle" and released["stats"]["tokens"] == 99
    assert released["thresholds"]["investigate"] < THRESHOLDS["scout"]["investigate"]

    with pytest.raises(ConflictError):  # castes keep their minimum
        colony.retire(user.tenant_id, roster[0]["id"])
    paused = colony.set_paused(user.tenant_id, scout["id"], True)
    assert paused["state"] == "paused"
    colony.set_paused(user.tenant_id, scout["id"], False)

    base = time.time()
    scouts = lambda: [a for a in colony.roster(user.tenant_id) if a["caste"] == "scout"]
    before = len(scouts())
    for step in range(3):
        colony.regulate(user.tenant_id, {"scout": 30.0}, now=base + step * 5)
    assert len(scouts()) == before + 1
    events = [event["type"] for event in store.events(user, after=0, limit=1000)]
    assert "colony.agent.joined" in events


# ----------------------------------------------------------------------
# A full mission solved by the colony
# ----------------------------------------------------------------------


class ColonyBrain:
    """Deterministic stand-in for a model that behaves like a sensible agent of each role.

    Every first revision of a candidate receives a critical rejection, which forces the
    colony through refinement before it can reach quorum.
    """

    def __init__(self, reject_first=True, always_reject=False):
        self.reject_first = reject_first
        self.always_reject = always_reject
        self.calls = []

    async def complete(self, configuration, api_key, system, context, contract):
        you, focus, comb = context["you"], context["focus"], context["comb"]
        work = you["work"]
        self.calls.append((you["agent"], you["role"], work, (focus or {}).get("id")))
        assert "Contribution schema" in system and you["role"] in system
        if work == "decompose":
            known = {question["text"] for question in comb["questions"]}
            asks = [text for text in ("Which options exist?", "What evidence favours each option?") if text not in known]
            data = (
                {"action": "ask", "summary": "Split the mission", "questions": [{"text": text} for text in asks]}
                if asks
                else {"action": "rest", "summary": "Questions already cover the mission"}
            )
        elif work == "investigate":
            done = [op for op in context["your_recent_operations"] if op["status"] == "completed"]
            if not done:
                data = {
                    "action": "tool",
                    "summary": "Record working notes",
                    "tool": "files.write",
                    "arguments": {"path": f"notes/{focus['id'][:10]}.txt", "content": f"Notes: {focus['text']}"},
                }
            else:
                data = {
                    "action": "report",
                    "summary": "Answered the question",
                    "findings": [{"claim": f"Answer to: {focus['text'][:80]}", "evidence": [done[-1]["id"]], "confidence": 0.8}],
                }
        elif work == "propose":
            data = {
                "action": "propose",
                "summary": "Combined recommendation",
                "output": {"answer": "combined"},
                "builds_on": [finding["id"] for finding in comb["findings"]],
            }
        elif work == "evaluate":
            if self.always_reject or (self.reject_first and focus.get("revision", 1) == 1):
                data = {
                    "action": "critique",
                    "summary": "The comparison is missing",
                    "stance": "refute",
                    "severity": "critical",
                    "issues": ["No comparison between the options"],
                }
            else:
                data = {"action": "critique", "summary": "Claims are supported", "stance": "support"}
        else:  # refine
            data = {
                "action": "refine",
                "summary": "Added the comparison",
                "output": {"answer": "combined, with comparison"},
                "builds_on": [finding["id"] for finding in comb["findings"]],
            }
        decision = contract.model_validate(data)
        return ModelResult(decision, 120, {"choices": [{"message": {"content": decision.model_dump_json()}}]})


def colony_runtime(environment, brain, **task):
    store, user, vault, grant, provider = environment
    runtime = Runtime(store, vault, store.data_dir, brain)
    runtime.colony_engine.rng = random.Random(3)
    runtime.colony_engine.colony.rng = random.Random(4)
    mission = runtime.create_task(
        user,
        TaskCreate(
            title="Pick an option",
            goal="Recommend the best option with evidence",
            mode="colony",
            grant_id=grant["id"],
            provider_id=provider["id"],
            **task,
        ),
    )
    return runtime, store, user, mission


async def run(runtime, user, mission, ticks=120):
    engine = runtime.colony_engine
    for _ in range(ticks):
        await engine.tick(time.time(), 4)
        if engine.inflight:
            await asyncio.gather(*engine.inflight.values())
        current = runtime.store.get("tasks", mission["id"], user)
        if current["status"] not in {"queued", "running"}:
            return current
    return runtime.store.get("tasks", mission["id"], user)


@pytest.mark.asyncio
async def test_colony_solves_mission_through_refinement_and_quorum(environment):
    brain = ColonyBrain()
    runtime, store, user, mission = colony_runtime(environment, brain, max_steps=120)
    final = await run(runtime, user, mission)
    assert final["status"] == "completed", final.get("error")

    artifact = store.get("artifacts", final["verified_artifact"], user)
    assert artifact["status"] == "verified" and artifact["output"] == {"answer": "combined, with comparison"}
    consensus = artifact["consensus"]
    assert consensus["revision"] == 2 and len(consensus["supporters"]) >= consensus["quorum"] == 2
    assert artifact["evidence"], "the deliverable inherits the findings' receipts"

    cells = store.list("cells", user, task_id=mission["id"])
    candidates = {cell["id"]: cell for cell in cells if cell["type"] == "candidate"}
    critiques = [cell for cell in cells if cell["type"] == "critique"]
    assert {cell["status"] for cell in candidates.values()} >= {"superseded", "committed"}
    assert all(critique["author_id"] != candidates[critique["candidate_id"]]["author_id"] for critique in critiques)
    assert len(critiques) == len({(c["author_id"], c["candidate_id"]) for c in critiques}), "one review per agent per version"
    findings = [cell for cell in cells if cell["type"] == "finding"]
    assert findings and all(finding["evidence"] for finding in findings)

    works = {work for _, _, work, _ in brain.calls}
    assert works == {"decompose", "investigate", "propose", "evaluate", "refine"}
    contributors = {agent for agent, *_ in brain.calls}
    assert len(contributors) >= 5, "a colony, not one agent with a hive label"
    reviewers = {agent for agent, _, work, _ in brain.calls if work == "evaluate"}
    builders = {agent for agent, _, work, _ in brain.calls if work in {"propose", "refine"}}
    assert not reviewers & {candidates[cid]["author_handle"] for cid in candidates}, "no self-review"
    assert builders and reviewers

    # every model call was budgeted on the mission
    contributions = store.list("contributions", user, task_id=mission["id"])
    assert len(contributions) == len(brain.calls) == final["total_steps_used"]
    assert final["tokens_used"] == 120 * len(brain.calls)

    # learning: reputations and thresholds moved
    colony = runtime.colony_engine.colony
    agents = {agent["id"]: agent for agent in colony.roster(user.tenant_id)}
    for supporter in consensus["supporters"]:
        assert agents[supporter]["reputation"]["alpha"] > 2.0
    performed = [agent for agent in agents.values() if agent["stats"].get("work")]
    assert performed
    for agent in performed:  # doing a kind of work makes an agent more responsive to it
        assert any(agent["thresholds"][work] < THRESHOLDS[agent["caste"]][work] for work in agent["stats"]["work"])
    assert 0 <= entropy_of_labour(list(agents.values())) <= 1

    events = [event["type"] for event in store.events(user, after=0, limit=1000)]
    for kind in ("colony.consensus.opened", "colony.consensus.vote", "colony.consensus.closed", "colony.message"):
        assert kind in events
    closed = [e["payload"] for e in store.events(user, after=0, limit=1000) if e["type"] == "colony.consensus.closed"]
    assert {"approved", "no-quorum"} <= {item["outcome"] for item in closed}

    # experience was distilled from the verified result
    assert store.query("memories", user, limit=10)
    # all agents are free again
    assert all(not agent.get("turn_id") for agent in agents.values())


@pytest.mark.asyncio
async def test_budget_exhaustion_keeps_best_candidate_unverified(environment):
    runtime, store, user, mission = colony_runtime(environment, ColonyBrain(always_reject=True), max_steps=26)
    final = await run(runtime, user, mission)
    assert final["status"] == "blocked" and final["blocked_reason"] == "execution_budget"
    assert "without reaching quorum" in final["error"]
    artifacts = store.list("artifacts", user, task_id=mission["id"])
    assert artifacts and all(item["status"] != "verified" for item in artifacts)


@pytest.mark.asyncio
async def test_invalid_contributions_never_reach_the_comb(environment):
    class Liar(ColonyBrain):
        async def complete(self, configuration, api_key, system, context, contract):
            if context["you"]["work"] == "investigate":
                decision = contract.model_validate(
                    {"action": "report", "summary": "Made up", "findings": [{"claim": "Invented", "evidence": ["no-such-operation"]}]}
                )
                return ModelResult(decision, 50, {})
            return await super().complete(configuration, api_key, system, context, contract)

    runtime, store, user, mission = colony_runtime(environment, Liar(), max_steps=30)
    await run(runtime, user, mission, ticks=12)
    cells = store.list("cells", user, task_id=mission["id"])
    assert not [cell for cell in cells if cell["type"] == "finding"]
    rejected = [item for item in store.list("contributions", user, task_id=mission["id"]) if item["status"] == "rejected"]
    assert rejected and "not found" in rejected[0]["error"]


def test_mode_switch_into_or_out_of_colony_is_refused(environment):
    runtime, _store, user, mission = colony_runtime(environment, ColonyBrain())
    with pytest.raises(ValueError, match="different execution models"):
        runtime.control(user, mission["id"], "mode", "hive")


def test_vote_weight_is_bounded():
    assert vote_weight(None) == 0.5
    assert vote_weight({"reputation": {"alpha": 1, "beta": 99}}) == 0.25
    assert vote_weight({"reputation": {"alpha": 99, "beta": 1}}) == 0.99
