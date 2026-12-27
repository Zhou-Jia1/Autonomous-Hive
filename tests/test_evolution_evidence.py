"""No mock database or external providers. Simulate only persisted verifier decisions."""

from concurrent.futures import ThreadPoolExecutor

import pytest

from hive.auth import Auth
from hive.models import TaskCreate
from hive.runtime import Runtime
from hive.store import AccessError


@pytest.fixture
def lab(environment):
    store, user, vault, grant, provider = environment
    runtime = Runtime(store, vault, store.data_dir)

    def source(method="核对总账与分项", *, goal="合并月度销售明细", criteria=None, status="verified", root_id=None,
               lessons=None):
        task = runtime.create_task(
            user,
            TaskCreate(title="月份合并", goal=goal, acceptance=criteria or [],
                       provider_id=provider["id"], grant_id=grant["id"]),
            **({"root_id": root_id, "parent_id": root_id} if root_id else {}),
        )
        artifact = store.create(
            "artifacts",
            {"status": status, "output": {}, "summary": method, "lessons": lessons or [],
             "goal_version": 1, "policy_version": 1,
             "schema": task["output_schema"], "acceptance": task["acceptance"]},
            user, task_id=task["id"],
        )
        if status == "verified":
            task = store.update("tasks", task["id"], user,
                                {"status": "completed", "verified_artifact": artifact["id"]})
        return task, artifact

    return runtime, store, user, source


def test_distillation_reloads_both_documents_and_refuses_wrong_provenance(lab):
    runtime, store, user, source = lab
    task, artifact = source()
    another, candidate = source(status="schema_validated")
    with pytest.raises(ValueError):
        runtime.memory.distill(user, another, {**candidate, "status": "verified"})
    with pytest.raises(ValueError):
        runtime.memory.distill(user, another, {**artifact, "task_id": another["id"]})
    assert not store.list("memories", user)
    card = runtime.memory.distill(user, {**task, "goal": "伪造"}, {**artifact, "summary": "伪造方法"})
    assert card["problem"] == task["goal"] and card["solution"] == artifact["summary"]
    store.update("tasks", task["id"], user, {"goal_version": 2})
    with pytest.raises(ValueError):
        runtime.memory.distill(user, task, artifact)


def test_independent_roots_required_and_conflicting_results_separate(lab):
    runtime, _, user, source = lab
    task, artifact = source()
    candidate = runtime.memory.distill(user, task, artifact)
    sibling = source(root_id=task["id"])
    assert runtime.memory.distill(user, *sibling) == candidate
    alternative = runtime.memory.distill(user, *source("另一种算法"))
    alternative_scope = runtime.memory.distill(user, *source(criteria=["包含小计"]))
    assert len({card["id"] for card in [candidate, alternative, alternative_scope]}) == 3
    assert runtime.memory.retrieve(user, task["goal"]) == []
    second = source()
    with ThreadPoolExecutor(2) as pool:
        results = list(pool.map(lambda _: runtime.memory.distill(user, *second), range(2)))
    assert results[0] == results[1]
    card = results[0]
    assert card["successes"] == 2 and card["version"] == 2 and card["status"] == "active"
    assert runtime.memory.retrieve(user, task["goal"], task=task) == []
    assert runtime.memory.retrieve(user, task["goal"], task=sibling[0]) == []
    fresh = source()[0]
    assert runtime.memory.retrieve(user, fresh["goal"], task=fresh) == [card]
    assert runtime.memory.retrieve(user, "采购月表", task={**fresh, "goal": "采购月表"}) == []
    assert runtime.memory.retrieve(user, fresh["goal"], task={**fresh, "is_verifier": True}) == []


def test_recheck_evidence_and_grant_before_reuse(lab):
    runtime, store, user, source = lab
    task, artifact = source()
    runtime.memory.distill(user, task, artifact)
    card = runtime.memory.distill(user, *source())
    fresh = source()[0]
    assert runtime.context(user, fresh)["inherited_experience"][0]["id"] == card["id"]
    store.update("grants", task["grant_id"], user, {"revoked": True})
    assert runtime.memory.retrieve(user, fresh["goal"], task=fresh) == []
    with pytest.raises(AccessError):
        runtime.memory.distill(user, task, artifact)


@pytest.mark.parametrize("alter", ["artifact", "task", "solution", "counters"])
def test_changed_facts_cannot_inject_old_success(lab, alter):
    runtime, store, user, source = lab
    task, artifact = source()
    runtime.memory.distill(user, task, artifact)
    card = runtime.memory.distill(user, *source())
    if alter == "artifact":
        store.update("artifacts", artifact["id"], user, {"status": "rejected"})
    elif alter == "task":
        store.update("tasks", task["id"], user, {"policy_version": 2})
    elif alter == "solution":
        store.update("memories", card["id"], user, {"solution": "篡改方法"})
    else:
        store.update("memories", card["id"], user, {"successes": 5000})
    assert runtime.memory.retrieve(user, task["goal"]) == []


def test_evaluation_is_independent_cannot_vote_twice_and_negative_feedback_sticks(lab):
    runtime, store, user, source = lab
    task, artifact = source()
    candidate = runtime.memory.distill(user, task, artifact)
    with pytest.raises(ValueError):
        runtime.memory.evaluate(user, candidate["id"], True, [artifact["id"]])
    with pytest.raises(ValueError):
        runtime.memory.evaluate(user, candidate["id"], True, [source("相反的验证方法")[1]["id"]])
    with pytest.raises(ValueError):
        runtime.memory.evaluate(user, candidate["id"], False, [source(goal="其他任务")[1]["id"]])
    support = source()
    active = runtime.memory.evaluate(user, candidate["id"], True, [support[1]["id"]])
    assert active["status"] == "active" and active["successes"] == 2
    assert runtime.memory.distill(user, *support) == active
    counterexample = source("发现漏项")[1]["id"]
    with pytest.raises(ValueError):
        runtime.memory.evaluate(user, active["id"], False, [counterexample, support[1]["id"]])
    assert store.get("memories", active["id"], user) == active
    demoted = runtime.memory.evaluate(user, active["id"], False, [counterexample])
    assert demoted["status"] == "candidate" and not runtime.memory.retrieve(user, task["goal"])
    revoked = runtime.memory.evaluate(user, active["id"], False, [source("再次发现漏项")[1]["id"]])
    assert revoked["status"] == "revoked" and revoked["failures"] == 2
    assert runtime.memory.distill(user, *source()) == revoked


def test_private_team_and_cross_tenant_boundaries(lab):
    runtime, store, user, source = lab
    auth = Auth(store)
    peer, _ = auth.register("peer@example.com", "sufficiently long secret", "Peer", invite_token=auth.invite(user))
    outside, _ = auth.register("elsewhere@example.com", "sufficiently long secret", "Outside")
    task, artifact = source()
    runtime.memory.distill(user, task, artifact)
    card = runtime.memory.distill(user, *source())
    assert not runtime.memory.retrieve(peer, task["goal"])
    assert not runtime.memory.retrieve(outside, task["goal"])
    team_task = runtime.create_task(user, TaskCreate(title="团队", goal=task["goal"], scope="team"))
    assert not runtime.memory.retrieve(user, task["goal"], task=team_task)
    shared = store.update("memories", card["id"], user, {"scope": "team"})
    assert runtime.memory.retrieve(peer, task["goal"]) == [shared]
    assert task["grant_id"] not in str(shared)
    assert not runtime.memory.retrieve(outside, task["goal"])
    assert runtime.memory.distill(user, *source()) == shared
    with pytest.raises(AccessError):
        runtime.memory.evaluate(peer, shared["id"], True, [artifact["id"]])
    store.update("grants", task["grant_id"], user, {"revoked": True})
    assert not runtime.memory.retrieve(peer, task["goal"])


def test_colony_contract_exposes_experience_only_to_non_reviewers(lab):
    from hive.swarm import _norm

    runtime, _, user, source = lab
    task, artifact = source()
    runtime.memory.distill(user, task, artifact)
    card = runtime.memory.distill(user, *source())
    engine = runtime.colony_engine
    agents = engine.colony.ensure(user.tenant_id, user.user_id)
    mission = runtime.create_task(user, TaskCreate(
        title="验证黑板", mode="colony", goal=task["goal"], grant_id=task["grant_id"],
        provider_id=task["provider_id"],
    ))
    mission = engine.seed(user, mission, agents)
    work = {"work": "decompose", "focus_id": None}
    context, _, _ = engine.perceive(user, agents[0], mission, work)
    assert context["inherited_experience"][0]["version"] == card["version"]
    contract = engine.instructions(agents[0], work, context)
    assert mission["id"] in contract and card["id"] in contract and card["solution"] not in contract
    review, _, _ = engine.perceive(user, agents[1], mission, {"work": "evaluate", "focus_id": None})
    assert review["inherited_experience"] == []
    assert _norm("核对 Ａ 表？") == _norm("核对 a 表!")


def test_pre_upgrade_revocation_is_not_lost(lab):
    import hashlib
    import json

    runtime, store, user, source = lab
    task, artifact = source()
    old_hash = hashlib.sha256(json.dumps({
        "goal": task["goal"].strip().casefold(), "schema": task["output_schema"],
    }, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
    old, _ = store.create_once("memories", {
        "status": "revoked", "fingerprint": old_hash, "problem": task["goal"], "solution": artifact["summary"],
    }, user, "experience:" + old_hash)
    assert runtime.memory.distill(user, task, artifact) == old
    assert runtime.memory.distill(user, *source()) == old
    assert len(store.list("memories", user)) == 1


def test_explicit_problem_and_method_can_transfer_to_a_new_period(lab):
    runtime, _, user, source = lab
    lesson = {"problem": "月度销售明细合并", "root_cause": "跨月退货被重复统计",
              "solution": "按退货编号去重并核对归属月份", "conditions": ["具备原始退货编号"]}
    first = source("十月结果", goal="合并十月销售明细", lessons=[lesson])
    second = source("十一月结果", goal="合并十一月销售明细", lessons=[lesson])
    runtime.memory.distill(user, *first)
    active = runtime.memory.distill(user, *second)
    target = source(goal="合并十二月销售明细")[0]
    refs = runtime.context(user, target)["inherited_experience"]
    assert len(refs) == 1 and refs[0]["id"] == active["id"]
    assert refs[0]["applicability"] == lesson["conditions"]
    assert refs[0]["problem"] == lesson["problem"] and refs[0]["solution"] == lesson["solution"]
    assert "十月结果" not in str(refs) and "十一月结果" not in str(refs)
    different = runtime.memory.distill(user, *source(goal="合并九月销售明细",
        lessons=[{**lesson, "conditions": ["仅有月度合计"]}]))
    assert different["status"] == "candidate" and different["id"] != active["id"]
