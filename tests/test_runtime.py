import time

import pytest

from hive.models import Decision, TaskCreate
from hive.provider import ModelResult
from hive.runtime import Runtime
from hive.store import ConflictError


class ScriptedProvider:
    def __init__(self, decisions):
        self.decisions = list(decisions)
        self.calls = 0

    async def decide(self, configuration, api_key, system, context):
        self.calls += 1
        item = self.decisions.pop(0)
        if callable(item):
            item = item(context)
        decision = Decision.model_validate(item)
        return ModelResult(decision, 100, {"choices": [{"message": {"content": decision.model_dump_json()}}]})


@pytest.mark.asyncio
async def test_unavailable_public_source_allows_worker_to_change_method(environment, monkeypatch):
    import httpx

    runtime, store, user, task = setup_runtime(
        environment,
        [
            {
                "action": "tool",
                "summary": "Read source",
                "tool": "web.read",
                "arguments": {"url": "https://agency.gov/source"},
            },
            {
                "action": "tool",
                "summary": "Save fallback plan",
                "tool": "files.write",
                "arguments": {"path": "plan.txt", "content": "Use another official source"},
            },
        ],
    )

    async def denied(*args, **kwargs):
        httpx.Response(403, request=httpx.Request("GET", "https://8.8.8.8/source")).raise_for_status()

    monkeypatch.setattr(runtime.tools, "request", denied)
    current = await turn(runtime, user, task)
    assert current["status"] == "queued" and current["step"] == 1 and current["faults"] == 0
    operation = store.list("operations", user, task_id=task["id"])[0]
    assert operation["status"] == "failed" and operation.get("receipt")
    current = await turn(runtime, user, task)
    assert current["step"] == 2
    assert runtime.tools.scoped_path(task, "plan.txt").read_text() == "Use another official source"
    runtime.provider.decisions.append(
        {
            "action": "complete",
            "summary": "Cannot use a denial as factual evidence",
            "output": {"answer": "unsupported"},
            "evidence": [operation["id"]],
        }
    )
    current = await turn(runtime, user, task)
    assert current["step"] == 2 and "successful outcome" in current["error"]


def setup_runtime(environment, decisions):
    store, user, vault, grant, provider = environment
    runtime = Runtime(store, vault, store.data_dir, ScriptedProvider(decisions))
    task = runtime.create_task(
        user,
        TaskCreate(
            title="Task",
            goal="Produce a useful result",
            grant_id=grant["id"],
            provider_id=provider["id"],
            token_budget=200000,
        ),
    )
    return runtime, store, user, task


async def turn(runtime, user, task):
    await runtime.execute_turn(user, runtime.claim(user, task["id"]))
    return runtime.store.get("tasks", task["id"], user)


def test_resume_parent_retries_blocked_descendants_after_authorization_repair(environment):
    runtime, store, user, task = setup_runtime(environment, [])
    claimed = runtime.claim(user, task["id"])
    runtime.spawn_children(user, claimed, [{"title": "Research", "goal": "Verify current sources"}])
    child = runtime.children(user, task)[0]
    store.update("tasks", child["id"], user, {"status": "blocked", "error": "Missing web tools"})
    store.update(
        "tasks",
        task["id"],
        user,
        {"status": "blocked", "lease_until": 0, "error": "A dependent task requires intervention"},
    )
    resumed = runtime.control(user, task["id"], "resume")
    assert resumed["status"] == "waiting_children"
    assert resumed.get("error") is None
    assert store.get("tasks", child["id"], user)["status"] == "queued"


def test_inherited_context_dehydrates_growing_evidence_and_exposes_root_budget(environment):
    import json

    runtime, store, user, task = setup_runtime(environment, [])
    store.create(
        "memories",
        {
            "problem": task["goal"],
            "solution": "Reliable method",
            "status": "active",
            "evidence": [f"artifact-{index}" for index in range(2000)],
            "evaluations": [{"note": "history" * 10000}],
            "source_task_ids": [str(index) for index in range(2000)],
        },
        user,
    )
    store.update("tasks", task["id"], user, {"total_steps_used": 7, "tokens_used": 100})
    context = runtime.context(user, task)
    card = context["inherited_experience"][0]
    assert "evaluations" not in card and "source_task_ids" not in card
    assert len(card["evidence"]) == 3 and len(json.dumps(card)) < 1000
    assert context["remaining_root_steps"] == 53
    assert context["remaining_root_tokens"] == 199900


@pytest.mark.asyncio
async def test_completion_requires_independent_verifier_and_distills(environment):
    runtime, store, user, task = setup_runtime(
        environment,
        [
            {"action": "complete", "summary": "Result produced", "output": {"answer": 42}},
            {"action": "complete", "summary": "Result checked", "output": {"passed": True, "issues": []}},
        ],
    )
    task = await turn(runtime, user, task)
    assert task["status"] == "waiting_children"
    verifier = next(child for child in store.list("tasks", user) if child.get("is_verifier"))
    await turn(runtime, user, verifier)
    runtime.maintenance()
    assert store.get("tasks", task["id"], user)["status"] == "completed"
    assert store.list("artifacts", user, task_id=task["id"])[0]["status"] == "verified"
    assert store.list("memories", user)[0]["status"] == "candidate"
    root = store.get("tasks", task["id"], user)
    assert root["tokens_used"] == 200
    assert root["tokens_reserved"] == 0


@pytest.mark.asyncio
async def test_budget_exhaustion_is_visible_and_releases_lease(environment):
    runtime, store, user, task = setup_runtime(environment, [])
    store.update("tasks", task["id"], user, {"token_budget": 100})
    task = await turn(runtime, user, task)
    assert task["status"] == "blocked"
    assert "budget" in task["error"].lower()
    assert task["lease_until"] == 0


@pytest.mark.asyncio
async def test_mode_switch_commits_at_next_claim(environment):
    runtime, store, user, task = setup_runtime(
        environment,
        [
            {"action": "wait", "summary": "Waiting for a new observation", "wake_after_seconds": 1},
        ],
    )
    runtime.control(user, task["id"], "mode", "hive")
    claimed = runtime.claim(user, task["id"])
    assert claimed["mode"] == "hive"
    assert claimed["policy_version"] == 2
    await runtime.execute_turn(user, claimed)
    assert store.get("tasks", task["id"], user)["status"] == "sleeping"


def test_cancel_fences_old_worker(environment):
    runtime, store, user, task = setup_runtime(environment, [])
    claimed = runtime.claim(user, task["id"])
    runtime.control(user, task["id"], "cancel")
    with pytest.raises(ConflictError):
        runtime.commit(user, claimed, {"status": "completed"})
    assert store.get("tasks", task["id"], user)["status"] == "cancelled"


@pytest.mark.asyncio
async def test_recursive_spawn_inherits_root_and_authorization(environment):
    runtime, store, user, task = setup_runtime(
        environment,
        [
            {
                "action": "spawn",
                "summary": "Collect separate evidence",
                "children": [
                    {"title": "Inspect A", "goal": "Collect evidence about A"},
                    {"title": "Inspect B", "goal": "Collect evidence about B"},
                ],
            },
        ],
    )
    await turn(runtime, user, task)
    children = [child for child in store.list("tasks", user) if child.get("parent_id") == task["id"]]
    assert len(children) == 2
    assert all(child["root_id"] == task["id"] and child["grant_id"] == task["grant_id"] for child in children)
    assert store.get("tasks", task["id"], user)["status"] == "waiting_children"


def test_goal_trigger_deduplication(environment):
    runtime, store, user, _ = setup_runtime(environment, [])
    grant, provider = environment[3:]
    goal = store.create(
        "goals",
        {
            "name": "Watch",
            "objective": "Investigate relevant changes",
            "mode": "hybrid",
            "enabled": True,
            "event_type": "document.changed",
            "grant_id": grant["id"],
            "provider_id": provider["id"],
        },
        user,
    )
    first = runtime.launch_goal(user, goal, "change-123")
    assert first is not None
    assert runtime.launch_goal(user, goal, "change-123") is None


@pytest.mark.asyncio
async def test_failed_decision_is_replaced_instead_of_blind_replay(environment):
    runtime, _store, user, task = setup_runtime(
        environment,
        [
            {"action": "tool", "summary": "Wrong tool", "tool": "unknown.tool"},
            {"action": "wait", "summary": "Changed approach", "wake_after_seconds": 2},
        ],
    )
    task = await turn(runtime, user, task)
    assert task["faults"] == 1
    task = await turn(runtime, user, task)
    assert task["status"] == "sleeping"
    assert runtime.provider.calls == 2


def test_expired_worker_can_be_reclaimed_after_restart(environment):
    runtime, store, user, task = setup_runtime(environment, [])
    old = runtime.claim(user, task["id"])
    store.update("tasks", task["id"], user, {"lease_until": time.time() - 1})
    replacement = Runtime(store, environment[2], store.data_dir)
    new = replacement.claim(user, task["id"])
    assert new["lease_epoch"] > old["lease_epoch"]
    with pytest.raises(ConflictError):
        runtime.commit(user, old, {"status": "completed"})


def test_pause_resume_restores_tree_and_dependency_states(environment):
    runtime, store, user, task = setup_runtime(environment, [])
    claimed = runtime.claim(user, task["id"])
    runtime.spawn_children(
        user,
        claimed,
        [
            {"id": "a", "goal": "Investigate A"},
            {"id": "b", "goal": "Use A to investigate B", "depends_on": ["a"]},
        ],
    )
    runtime.commit(user, claimed, {"status": "waiting_children", "lease_until": 0})
    runtime.control(user, task["id"], "pause")
    runtime.control(user, task["id"], "resume")
    children = store.query("tasks", user, filters={"parent_id": task["id"]})
    assert {child["workflow_step"]: child["status"] for child in children} == {
        "a": "queued",
        "b": "waiting_dependencies",
    }
    assert store.get("tasks", task["id"], user)["status"] == "waiting_children"


def test_cancel_prevents_stale_descendant_creation(environment):
    runtime, store, user, task = setup_runtime(environment, [])
    claimed = runtime.claim(user, task["id"])
    runtime.control(user, task["id"], "cancel")
    with pytest.raises(ConflictError):
        runtime.spawn_children(user, claimed, [{"goal": "A distinct goal"}])
    assert not store.query("tasks", user, filters={"parent_id": task["id"]})


@pytest.mark.asyncio
async def test_completion_replay_reuses_artifact_and_verifier(environment, monkeypatch):
    runtime, store, user, task = setup_runtime(
        environment, [{"action": "complete", "summary": "Candidate result", "output": {"answer": 42}}]
    )
    claimed = runtime.claim(user, task["id"])
    decision = await runtime.decide(user, claimed)
    original_commit = runtime.commit

    def crash_before_parent_commit(*args, **kwargs):
        raise RuntimeError("Simulated process death after child commit")

    monkeypatch.setattr(runtime, "commit", crash_before_parent_commit)
    with pytest.raises(RuntimeError):
        await runtime.apply(user, claimed, decision)
    monkeypatch.setattr(runtime, "commit", original_commit)
    await runtime.apply(user, claimed, decision)
    assert len(store.list("artifacts", user, task_id=task["id"])) == 1
    assert len(store.query("tasks", user, filters={"parent_id": task["id"]})) == 1


@pytest.mark.asyncio
async def test_cancelled_parent_cannot_publish_verification_or_memory(environment):
    runtime, store, user, task = setup_runtime(
        environment,
        [
            {"action": "complete", "summary": "Candidate", "output": {"answer": 42}},
            {"action": "complete", "summary": "Checked", "output": {"passed": True, "issues": []}},
        ],
    )
    task = await turn(runtime, user, task)
    verifier = store.query("tasks", user, filters={"parent_id": task["id"]})[0]
    await turn(runtime, user, verifier)
    verdict = store.list("artifacts", user, task_id=verifier["id"])[0]
    runtime.control(user, task["id"], "cancel")
    with pytest.raises(ConflictError):
        store.finalize_verified(
            user, task["id"], task["version"], task["pending_artifact"], verdict["id"], verdict["output"]
        )
    assert store.list("artifacts", user, task_id=task["id"])[0]["status"] == "schema_validated"
    assert store.list("memories", user) == []


@pytest.mark.asyncio
async def test_uncertain_write_blocks_new_decisions_and_replays_after_reconcile(environment, monkeypatch):
    runtime, store, user, task = setup_runtime(
        environment,
        [
            {
                "action": "tool",
                "summary": "Send external write",
                "tool": "http.request",
                "arguments": {"url": "https://example.com/write", "method": "POST", "body": {"value": 1}},
            }
        ],
    )
    calls = []

    async def external_write(*args):
        calls.append(1)
        raise TimeoutError("Acknowledgement lost")

    monkeypatch.setattr(runtime.tools, "_dispatch", external_write)
    task = await turn(runtime, user, task)
    assert task["status"] == "blocked"
    operation = store.list("operations", user, task_id=task["id"])[0]
    assert operation["status"] == "unknown"
    runtime.control(user, task["id"], "resume")
    task = await turn(runtime, user, task)
    assert task["status"] == "blocked" and runtime.provider.calls == 1
    store.update(
        "operations",
        operation["id"],
        user,
        {"status": "completed", "receipt": {"summary": "External status confirmed"}},
    )
    runtime.control(user, task["id"], "resume")
    task = await turn(runtime, user, task)
    assert task["step"] == 1 and len(calls) == 1 and runtime.provider.calls == 1


def test_strict_workflow_inherits_orchestrated_policy(environment):
    runtime, store, user, task = setup_runtime(environment, [])
    store.update(
        "tasks",
        task["id"],
        user,
        {
            "mode": "orchestrated",
            "workflow": {
                "steps": [{"id": "one", "goal": "Inspect one thing", "mode": "hive", "depends_on": []}]
            },
        },
    )
    claimed = runtime.claim(user, task["id"])
    runtime.prepare_workflow(user, claimed)
    child = store.query("tasks", user, filters={"parent_id": task["id"]})[0]
    assert child["mode"] == "orchestrated" and child["is_workflow_step"] is True


def test_resume_blocked_dependency_does_not_bypass_upstream(environment):
    runtime, store, user, task = setup_runtime(environment, [])
    claimed = runtime.claim(user, task["id"])
    runtime.spawn_children(
        user,
        claimed,
        [{"id": "a", "goal": "Upstream"}, {"id": "b", "goal": "Downstream", "depends_on": ["a"]}],
    )
    children = store.query("tasks", user, filters={"parent_id": task["id"]})
    upstream = next(child for child in children if child["workflow_step"] == "a")
    downstream = next(child for child in children if child["workflow_step"] == "b")
    store.update("tasks", upstream["id"], user, {"status": "blocked"})
    runtime.maintenance()
    assert store.get("tasks", downstream["id"], user)["status"] == "blocked"
    assert runtime.control(user, downstream["id"], "resume")["status"] == "waiting_dependencies"
    with pytest.raises(ConflictError):
        runtime.claim(user, downstream["id"])


def test_resume_waits_for_own_children_before_completed_upstream(environment):
    runtime, store, user, task = setup_runtime(environment, [])
    claimed = runtime.claim(user, task["id"])
    runtime.spawn_children(
        user,
        claimed,
        [{"id": "a", "goal": "Upstream"}, {"id": "b", "goal": "Downstream", "depends_on": ["a"]}],
    )
    children = store.query("tasks", user, filters={"parent_id": task["id"]})
    upstream = next(child for child in children if child["workflow_step"] == "a")
    downstream = next(child for child in children if child["workflow_step"] == "b")
    store.update("tasks", upstream["id"], user, {"status": "completed"})
    store.update("tasks", downstream["id"], user, {"status": "queued"})
    child_claim = runtime.claim(user, downstream["id"])
    runtime.spawn_children(user, child_claim, [{"goal": "Nested independent investigation"}])
    nested = store.query("tasks", user, filters={"parent_id": downstream["id"]})[0]
    store.update("tasks", nested["id"], user, {"status": "blocked"})
    runtime.commit(user, child_claim, {"status": "blocked", "lease_until": 0})
    assert runtime.control(user, downstream["id"], "resume")["status"] == "waiting_children"
    runtime.maintenance()
    assert store.get("tasks", downstream["id"], user)["status"] == "waiting_children"
    assert store.get("tasks", nested["id"], user)["status"] == "queued"
    store.update("tasks", nested["id"], user, {"status": "completed"})
    runtime.maintenance()
    assert store.get("tasks", downstream["id"], user)["status"] == "queued"


def test_new_due_sleeper_is_not_hidden_by_thousands_of_future_sleepers(environment):
    runtime, store, user, _task = setup_runtime(environment, [])
    with store._transaction() as connection:
        for index in range(5001):
            store._create(
                connection,
                "tasks",
                {"status": "sleeping", "next_run_at": time.time() + 3600, "title": f"Future {index}"},
                user,
                "private",
                None,
            )
    task = runtime.create_task(user, TaskCreate(title="New due task", goal="Wake promptly"))
    store.update("tasks", task["id"], user, {"status": "sleeping", "next_run_at": time.time() - 1})
    runtime.maintenance()
    assert store.get("tasks", task["id"], user)["status"] == "queued"


def test_ready_queue_fairness_across_users(environment):
    from hive.auth import Auth

    store, alice, vault, _, _ = environment
    auth = Auth(store)
    bob, _ = auth.register("bob@example.com", "a long password", "Bob", invite_token=auth.invite(alice))
    runtime = Runtime(store, vault, store.data_dir)
    for index in range(5):
        runtime.create_task(alice, TaskCreate(title=f"Alice {index}", goal="Background batch", priority=10))
    bob_task = runtime.create_task(bob, TaskCreate(title="Bob task", goal="Independent work", priority=-10))
    assert store.ready_tasks(time.time())[1]["id"] == bob_task["id"]


@pytest.mark.parametrize("pre_pause_status", ["queued", "waiting_children", "waiting_dependencies"])
def test_goal_feedback_fences_descendants_and_supplies_parent_context(environment, pre_pause_status):
    runtime, store, user, task = setup_runtime(environment, [])
    claimed = runtime.claim(user, task["id"])
    runtime.spawn_children(user, claimed, [{"goal": "Collect focused evidence"}])
    old_child = store.query("tasks", user, filters={"parent_id": task["id"]})[0]
    assert runtime.context(user, old_child)["parent_goal"] == task["goal"]
    changed = store.append_feedback(user, task["id"], "Use the updated source material")
    assert changed["goal_version"] == 2
    assert store.get("tasks", old_child["id"], user)["status"] == "cancelled"
    assert runtime.children(user, changed) == []
    runtime.control(user, task["id"], "pause")
    store.update("tasks", task["id"], user, {"pre_pause_status": pre_pause_status})
    runtime.control(user, task["id"], "resume")
    assert store.get("tasks", task["id"], user)["status"] == "queued"
    with pytest.raises(ConflictError):
        runtime.commit(user, claimed, {"status": "completed"})


@pytest.mark.asyncio
async def test_auto_provider_falls_back_after_rate_limit(environment):
    from hive.provider import ProviderError

    store, user, vault, grant, primary = environment
    store.update("providers", primary["id"], user, {"priority": 10})
    secondary = store.create(
        "providers",
        {
            "name": "Fallback",
            "model": "fallback",
            "api_key": vault.seal(""),
            "base_url": "http://127.0.0.1:1",
            "max_output_tokens": 1024,
            "priority": 0,
        },
        user,
    )

    class RoutingProvider:
        async def decide(self, configuration, api_key, system, context):
            if configuration["id"] == primary["id"]:
                error = ProviderError("Rate limited", retry_after=60, transient=True)
                error.billable_tokens = 0
                raise error
            return ModelResult(Decision(action="wait", summary="Fallback accepted work"), 100, {})

    runtime = Runtime(store, vault, store.data_dir, RoutingProvider())
    task = runtime.create_task(
        user,
        TaskCreate(
            title="Auto route", goal="Choose available model", grant_id=grant["id"], token_budget=100000
        ),
    )
    task = await turn(runtime, user, task)
    assert task["status"] == "sleeping"
    runtime.control(user, task["id"], "resume")
    await turn(runtime, user, task)
    assert store.list("decisions", user, task_id=task["id"])[0]["provider_id"] == secondary["id"]
