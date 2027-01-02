"""Actual receipts, formal acceptance, private learning and isolated fixed cases."""

import os
from concurrent.futures import ThreadPoolExecutor

import pytest
from test_assistant_service import assistant as _assistant_fixture
from test_runtime import ScriptedProvider

from hive.assistant.learning import AssistantLearning, validate_skill_sources
from hive.assistant.worker import AssistantRunner
from hive.store import AccessError, ConflictError, NotFoundError

assistant = _assistant_fixture


async def completed_chat(environment, key, *, fail=False):
    service, _, runtime, actor, _, _, _, session, _, _ = environment
    submitted = service.submit_turn(actor, session["id"], {"content": "私人任务正文不可蒸馏"}, key)
    turn, task = service.claim(actor, submitted["turn"]["id"], "learning-fixture")
    await runtime.tools.execute(
        actor,
        task,
        "json.query",
        {"data": {"secret": "fixture-sensitive-value-never-learn"}, "path": "secret"},
        key + ":receipt",
    )
    service.finish(actor, turn["id"], "failed" if fail else "completed", generation=turn["generation"])
    return service.get_turn(actor, turn["id"])


async def verified_task(environment, key):
    service, store, runtime, actor, _, _, _, session, _, _ = environment
    submitted = service.submit_turn(actor, session["id"], {"content": "实际验收方法卡", "mode": "task"}, key)
    runner = AssistantRunner(service)
    turn, task = service.claim(actor, submitted["turn"]["id"], runner.worker_id)
    await runner.execute(actor, turn, task)
    turn = service.get_turn(actor, turn["id"])
    actual = store.get("tasks", turn["delegated_task_id"], actor)
    runtime.provider = ScriptedProvider(
        [
            {
                "action": "tool",
                "summary": "产生真实工具回执",
                "tool": "json.query",
                "arguments": {"data": {"secret": "fixture-sensitive-value-never-learn"}, "path": "secret"},
            },
            {"action": "complete", "summary": "结构化候选", "output": {"content": "本地夹具任务完成"}},
            {"action": "complete", "summary": "独立验收", "output": {"passed": True, "issues": []}},
        ]
    )
    await runtime.execute_turn(actor, runtime.claim(actor, actual["id"]))
    await runtime.execute_turn(actor, runtime.claim(actor, actual["id"]))
    actual = store.get("tasks", actual["id"], actor)
    verifier = runtime.children(actor, actual)[0]
    await runtime.execute_turn(actor, runtime.claim(actor, verifier["id"]))
    verdict = store.list("artifacts", actor, task_id=verifier["id"])[0]
    actual = store.get("tasks", actual["id"], actor)
    if actual["status"] != "completed":
        store.finalize_verified(
            actor,
            actual["id"],
            actual["version"],
            actual["pending_artifact"],
            verdict["id"],
            verdict["output"],
        )
    await runner.monitor(turn)
    return service.get_turn(actor, turn["id"])


@pytest.mark.asyncio
async def test_real_receipt_teaches_private_names_without_values_and_replay(assistant):
    service, store, _, actor, _, _, profile, _, _, _ = assistant
    turn = await completed_chat(assistant, "first-learning")
    learning = AssistantLearning(service)
    fact = learning.observe(actor, turn)["items"][0]
    replay = AssistantLearning(service).observe(actor, turn)["items"][0]
    assert fact["id"] == replay["id"] and replay["successes"] == 1
    assert len(store.list("assistant_learning_observations", actor)) == 1
    assert "observed_turn_ids" not in replay
    memory = service.features.list_memories(actor, profile["id"])[0]
    assert memory["scope"] == "private"
    assert "json.query(data,path)" in memory["content"]
    learned = str(
        [
            *store.list("assistant_learning", actor),
            memory,
            *store.list("assistant_learning_observations", actor),
        ]
    )
    assert "fixture-sensitive-value-never-learn" not in learned
    assert "私人任务正文不可蒸馏" not in learned
    assert not service.features.list_skills(actor, profile["id"])
    assert service.features.context(actor, profile["id"], turn["session_id"])["memories"]


@pytest.mark.asyncio
async def test_failed_result_degrades_learning_and_invalidates_old_context(assistant):
    service, _, _, actor, _, _, profile, session, _, _ = assistant
    learning = AssistantLearning(service)
    first = learning.observe(actor, await completed_chat(assistant, "success"))["items"][0]
    context = service.features.context(actor, profile["id"], session["id"])
    refs = service.features.source_refs(context)
    failed = learning.observe(actor, await completed_chat(assistant, "failure", fail=True))["items"][0]
    assert first["id"] == failed["id"] and failed["failures"] == 1 and failed["status"] == "degraded"
    assert not service.features.retrieve_memories(actor, profile["id"])
    with pytest.raises(AccessError):
        service.features.validate_context_sources(actor, refs)


@pytest.mark.asyncio
async def test_correction_is_current_version_private_atomic_and_idempotent(assistant):
    service, store, _, actor, outsider, peer, _, _, _, _ = assistant
    learning = AssistantLearning(service)
    fact = learning.observe(actor, await completed_chat(assistant, "correct"))["items"][0]
    body = {"version": fact["version"], "action": "disable", "reason": "这张方法卡不适合我的任务"}
    corrected = learning.correct(actor, fact["id"], body, "feedback-1")
    assert corrected["status"] == "disabled" and corrected["corrections"] == 1
    assert learning.correct(actor, fact["id"], body, "feedback-1")["corrections"] == 1
    assert len(store.list("assistant_learning_corrections", actor)) == 1
    with pytest.raises(ConflictError):
        learning.correct(actor, fact["id"], {**body, "action": "downrank"}, "feedback-1")
    with pytest.raises(ConflictError):
        learning.correct(actor, fact["id"], body, "new-stale-key")
    for stranger in (peer, outsider):
        assert learning.list(stranger) == []
        with pytest.raises((AccessError, NotFoundError)):
            learning.correct(stranger, fact["id"], body, "steal")


@pytest.mark.asyncio
@pytest.mark.parametrize("action", ["downrank", "disable"])
async def test_three_actual_independent_publications_plus_isolated_evaluation_publish_private(
    assistant, action
):
    service, store, _, actor, _, _, profile, session, _, _ = assistant
    learning = AssistantLearning(service)
    for index in range(3):
        turn = await verified_task(assistant, "verified-" + str(index))
        fact = learning.observe(actor, turn)["items"][0]
        if index < 2:
            assert fact["skill_id"] is None
    assert fact["verified_samples"] == 3 and len(fact["verified_task_ids"]) == 3
    assert fact["status"] == "published_private"
    skill = service.features.list_skills(actor, profile["id"])[0]
    assert skill["publication_scope"] == "private" and skill["scope"] == "private"
    assert skill["published_version_id"]
    evaluation = store.get("assistant_learning_evaluations", fact["evaluation_id"], actor)
    assert evaluation["evaluator_pid"] != os.getpid() and evaluation["passed"]
    assert all(case["passed"] for case in evaluation["cases"])
    assert "不评价业务成功率" in evaluation["evaluation_scope"]
    assert not store.list("assistant_skill_public", actor)
    validate_skill_sources(service, actor, skill)
    if action == "downrank":
        company = service.identity.bootstrap(actor, {"company_name": "学习团队测试"})
        skill = service.features.publish_skill(
            actor,
            skill["id"],
            {
                "version": skill["version"],
                "target_version_id": skill["published_version_id"],
                "scope": "team",
                "assignment_id": company["assignment"]["id"],
                "reviewed_for_team": True,
            },
        )
        assert store.list("assistant_skill_public", actor)
    old_refs = [{"kind": "assistant_skill", "id": skill["id"]}]
    active = service.submit_turn(actor, session["id"], {"content": "正在复用已发布方法"}, "active-learning")
    active_turn, active_task = service.claim(actor, active["turn"]["id"], "learning-consumer")
    AssistantRunner(service).messages(actor, active_turn)
    service.authorize_run(actor, active_turn, task=active_task)
    learning.correct(
        actor,
        fact["id"],
        {"version": fact["version"], "action": action, "reason": "停止复用"},
        action,
    )
    with pytest.raises(AccessError):
        validate_skill_sources(service, actor, skill)
    with pytest.raises(AccessError):
        service.features.validate_context_sources(actor, old_refs)
    with pytest.raises(AccessError):
        service.authorize_run(actor, active_turn, task=active_task)
    with pytest.raises(AccessError):
        store.get("assistant_skills", skill["id"], actor)
    with store._read_snapshot() as c:
        unpublished = store._document(
            c.execute(
                "SELECT * FROM documents WHERE kind='assistant_skills' AND id=?", (skill["id"],)
            ).fetchone()
        )
    assert unpublished["published_version_id"] is None
    assert all(
        not item.get("published_version_id") and not item.get("content")
        for item in store.list("assistant_skill_public", actor)
    )
    assert not service.features.context(actor, profile["id"], session["id"])["skills"]
    assert learning.list(actor)[0]["status"] == ("disabled" if action == "disable" else "degraded")


@pytest.mark.asyncio
async def test_status_labels_cannot_replace_formal_acceptance_or_create_skill(assistant):
    service, store, _, actor, _, _, _, _, _, _ = assistant
    learning = AssistantLearning(service)
    for index in range(3):
        turn = await completed_chat(assistant, "unverified-" + str(index))
        forged = store.create(
            "artifacts", {"status": "verified", "verification_id": "invented"}, actor, task_id=turn["task_id"]
        )
        store.update("tasks", turn["task_id"], actor, {"verified_artifact": forged["id"]})
        fact = learning.observe(actor, turn)["items"][0]
    assert fact["successes"] == 3 and fact["verified_samples"] == 0
    assert not fact["skill_id"] and not store.list("assistant_learning_evaluations", actor)


def test_isolated_fixed_cases_reject_unsafe_candidate_and_parameter_values():
    card = AssistantLearning._card({"tool": "files.write", "argument_names": ["content", "path"]})
    valid = AssistantLearning.evaluate(card)
    assert valid["passed"] and len(valid["cases"]) >= 9
    broken = {**card, "policy": {**card["policy"], "current_authorization": False}}
    result = AssistantLearning.evaluate(broken)
    assert not result["passed"]
    assert not AssistantLearning.evaluate({**card, "parameter_values": {"path": "secret"}})["passed"]


@pytest.mark.asyncio
async def test_concurrent_observers_commit_exactly_one_observation_and_memory(assistant):
    service, store, _, actor, _, _, _, _, _, _ = assistant
    turn = await completed_chat(assistant, "concurrent-learning")

    def observe(_):
        return AssistantLearning(service).observe(actor, turn)["items"][0]

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(observe, range(2)))
    assert results[0]["id"] == results[1]["id"]
    assert AssistantLearning(service).list(actor)[0]["successes"] == 1
    assert len(store.list("assistant_learning_observations", actor)) == 1
    assert len(service.features.list_memories(actor)) == 1


@pytest.mark.asyncio
async def test_cleanup_cannot_unpublish_an_unrelated_owned_skill(assistant):
    service, store, _, actor, _, _, profile, _, _, _ = assistant
    learning = AssistantLearning(service)
    fact = learning.observe(actor, await completed_chat(assistant, "narrow-cleanup"))["items"][0]
    skill = service.features.create_skill(
        actor, {"assistant_id": profile["id"], "name": "其他技能", "content": "保持"}
    )
    skill = service.features.add_skill_version(
        actor,
        skill["id"],
        {
            "version": skill["version"],
            "content": "独立人工评测",
            "evaluation": {"passed": True, "evidence": "无关夹具验证"},
        },
    )
    skill = service.features.publish_skill(
        actor, skill["id"], {"version": skill["version"], "target_version_id": skill["active_version_id"]}
    )
    fact = store.update("assistant_learning", fact["id"], actor, {"skill_id": skill["id"]})
    with pytest.raises(AccessError):
        learning.correct(
            actor,
            fact["id"],
            {"version": fact["version"], "action": "disable", "reason": "错误绑定"},
            "wrong-binding",
        )
    assert store.get("assistant_skills", skill["id"], actor)["published_version_id"]
    assert store.get("assistant_learning", fact["id"], actor)["status"] == "observed"
    assert not store.list("assistant_learning_corrections", actor)


@pytest.mark.asyncio
async def test_source_revocation_removes_learning_and_derived_memory(assistant):
    service, _, runtime, actor, _, _, profile, session, _, _ = assistant
    source = service.features.create_memory(
        actor, {"assistant_id": profile["id"], "content": "受保护原始经验"}
    )
    submitted = service.submit_turn(actor, session["id"], {"content": "私有来源任务"}, "source-learning")
    turn, task = service.claim(actor, submitted["turn"]["id"], "source-worker")
    runner = AssistantRunner(service)
    runner.messages(actor, turn)  # Actual context-injection path records source identities.
    await runtime.tools.execute(actor, task, "json.query", {"data": {"a": 1}, "path": "a"}, "source-op")
    service.finish(actor, turn["id"], "completed", generation=turn["generation"])
    turn = service.get_turn(actor, turn["id"])
    learning = AssistantLearning(service)
    fact = learning.observe(actor, turn)["items"][0]
    assert fact["memory_id"] and learning.list(actor)
    service.features.delete_memory(actor, source["id"], source["version"])
    assert learning.list(actor) == []
    assert not service.features.retrieve_memories(actor, profile["id"])
    assert learning.safe_observe(actor, turn)["items"] == []


@pytest.mark.asyncio
async def test_evaluation_failure_keeps_candidate_unpublished_and_expires_memory(assistant, monkeypatch):
    service, _, _, actor, _, _, profile, _, _, _ = assistant
    learning = AssistantLearning(service)
    # Invoke the observer explicitly here; production's post-delivery observer
    # would legitimately invalidate this turn's already-injected method memory.
    monkeypatch.setattr(service.learning, "safe_observe", lambda *args, **kwargs: None)
    monkeypatch.setattr(
        AssistantLearning,
        "evaluate",
        staticmethod(
            lambda card: {
                "protocol": "assistant_method_safety_eval_v1",
                "card_hash": "fixture-failed-evaluation",
                "passed": False,
                "cases": [{"name": "current_permission_required", "passed": False}],
                "evaluation_scope": "负向夹具",
            }
        ),
    )
    for index in range(3):
        fact = learning.observe(actor, await verified_task(assistant, "failed-eval-" + str(index)))["items"][
            0
        ]
    assert fact["status"] == "degraded" and not fact["skill_id"]
    assert not service.features.retrieve_memories(actor, profile["id"])
    assert not service.features.list_skills(actor, profile["id"])
