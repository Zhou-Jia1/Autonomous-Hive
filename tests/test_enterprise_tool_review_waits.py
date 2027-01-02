"""Persisted synthetic decisions and real domain approvals; no model/API calls."""
import asyncio
import hashlib
import json

import pytest
from test_enterprise_tool_adapter_support import adapter_case as adapter_fixture
from test_enterprise_tool_adapter_support import supplier_context  # noqa: F401
from test_enterprise_tool_adapters import create, attach, approve
from test_supplier_support import decimal_case, decimal_pg_url  # noqa: F401

from hive.models import Decision
from hive.runtime import Runtime
from hive.store import AccessError, ConflictError

adapter_case = adapter_fixture


def prepared(c, name="a"):
    _, _, _, source = create(c, "register-" + name)
    _, _, _, source = attach(c, source, "attach-" + name)
    return source


def decision(c, source, name="await-real-review", task_id=None):
    task = c.c.store.get("tasks", task_id or c.task["id"], c.user)
    value = Decision(action="tool", tool="enterprise.review.submit", arguments={
        "intent_id": name, "source_id": source["id"], "source_version": source["version"]}, summary="提交实际人工审核")
    record = c.c.store.create("decisions", {"status": "recorded", "goal_version": task.get("goal_version", 1),
        "policy_version": task.get("policy_version", 1), "step": task["step"], "decision": value.model_dump()},
        c.user, task_id=task["id"])
    value._record_id = record["id"]
    return task, value


def actual_runtime(c):
    runtime = Runtime(c.c.store, None, c.c.store.data_dir)
    async def forbidden(*args, **kwargs):
        pytest.fail("等待/唤醒测试禁止调用付费模型")
    runtime.provider.complete = forbidden
    return runtime


def test_runtime_real_submission_releases_lease_and_waits_without_model(adapter_case):
    c = adapter_case
    source = prepared(c)
    runtime = actual_runtime(c)
    task, value = decision(c, source)
    asyncio.run(runtime.apply(c.user, task, value))
    current = c.c.store.get("tasks", task["id"], c.user)
    assert current["status"] == "waiting_review"
    assert current["lease_until"] == 0 and current["step"] == 1
    assert current.get("faults", 0) == 0
    processes = [row for row in c.c.processes.list(c.user) if row["record_id"] == source["id"]]
    assert len(processes) == 1 and processes[0]["status"] == "waiting_approval"


def waiting(c, runtime=None):
    source = prepared(c)
    runtime = runtime or actual_runtime(c)
    task, value = decision(c, source)
    asyncio.run(runtime.apply(c.user, task, value))
    from hive.enterprise.tool_review_waits import WATCHES
    watch = c.c.store.list(WATCHES, c.user, task_id=task["id"])[0]
    process = c.c.processes.get(c.user, watch["process_id"])
    return runtime, source, task, watch, process


@pytest.mark.parametrize("action,outcome", [("approve", "committed"), ("reject", "rejected"), ("cancel", "needs_revision")])
def test_actual_standard_process_event_wakes_once_and_preserves_outcome(adapter_case, action, outcome):
    c = adapter_case
    runtime, source, task, watch, process = waiting(c)
    before = c.c.store.get("tasks", task["id"], c.user)
    for _ in range(2):
        runtime.enterprise_review_waits.tick(limit=1)
    assert c.c.store.get("tasks", task["id"], c.user)["status"] == "waiting_review"
    approve(c, process, action=action)
    runtime.enterprise_review_waits.tick(limit=100)
    current = c.c.store.get("tasks", task["id"], c.user)
    assert current["status"] == "queued" and current["step"] == before["step"]
    assert current.get("tokens_used", 0) == before.get("tokens_used", 0)
    from hive.enterprise.tool_review_waits import WATCHES
    saved = c.c.store.get(WATCHES, watch["id"], c.user)
    assert saved["status"] == outcome and saved["delivered"] is True
    stable = current["version"], saved["version"]
    runtime.enterprise_review_waits.tick(limit=100)
    assert stable == (c.c.store.get("tasks", task["id"], c.user)["version"], c.c.store.get(WATCHES, watch["id"], c.user)["version"])
    events = c.c.store.events(c.user, task["id"], limit=1000)
    assert len([event for event in events if event["type"] == "task.review.ready"]) == 1


def test_actual_submit_timeout_uses_original_committed_intent_without_redispatch(adapter_case, monkeypatch):
    c = adapter_case
    source = prepared(c)
    runtime = actual_runtime(c)
    task, value = decision(c, source)
    archive = runtime.tools.archive
    def lose_response(task, operation_id, result):
        if isinstance(result, dict) and result.get("status") == "waiting_review":
            raise TimeoutError("实际domain commit之后模拟传输结果丢失")
        return archive(task, operation_id, result)
    monkeypatch.setattr(runtime.tools, "archive", lose_response)
    asyncio.run(runtime.apply(c.user, task, value))
    assert c.c.store.get("tasks", task["id"], c.user)["status"] == "waiting_review"
    from hive.enterprise.tool_review_waits import WATCHES
    watch = c.c.store.list(WATCHES, c.user, task_id=task["id"])[0]
    operation = c.c.store.get("operations", watch["operation_id"], c.user)
    assert operation["status"] == "completed"
    assert operation["operation_key"] == hashlib.sha256(f"{task['id']}:{value._record_id}".encode()).hexdigest()
    assert operation["execution_outcome"] == "confirmed_domain_commit"
    assert operation["receipt"]["enterprise_reference"]["protected"] is True
    assert len([row for row in c.c.processes.list(c.user) if row["record_id"] == source["id"]]) == 1


@pytest.mark.parametrize("change", ["lease", "goal", "policy", "delegation", "pause", "cancel"])
def test_changed_authority_or_control_never_blindly_wakes(adapter_case, change):
    c = adapter_case
    runtime, source, task, watch, process = waiting(c)
    approve(c, process)
    current = c.c.store.get("tasks", task["id"], c.user)
    update = {"lease": {"lease_epoch": current["lease_epoch"] + 1}, "goal": {"goal_version": 2},
        "policy": {"policy_version": 2}, "pause": {"status": "paused"}, "cancel": {"status": "cancelled"}}
    if change == "delegation":
        from hive.enterprise.tool_delegations import DELEGATIONS
        delegated = c.c.store.get(DELEGATIONS, c.delegation["id"], c.user)
        c.c.store.update(DELEGATIONS, delegated["id"], c.user, {"authority_epoch": delegated["authority_epoch"] + 1})
    else:
        c.c.store.update("tasks", task["id"], c.user, update[change])
    runtime.enterprise_review_waits.tick(limit=100)
    raw = c.c.store.system_get("tasks", task["id"], c.user.tenant_id)
    assert raw["status"] == ({"pause": "paused", "cancel": "cancelled"}.get(change, "waiting_review"))
    from hive.enterprise.tool_review_waits import WATCHES
    assert not c.c.store.system_get(WATCHES, watch["id"], c.user.tenant_id)["delivered"]


def test_missed_events_and_two_workers_keyset_compensation_are_idempotent(adapter_case):
    from concurrent.futures import ThreadPoolExecutor
    from hive.enterprise.tool_review_waits import EnterpriseReviewWaits, WATCHES
    c = adapter_case
    runtime, source, task, watch, process = waiting(c)
    approve(c, process)
    services = [EnterpriseReviewWaits(c.c.store), EnterpriseReviewWaits(c.c.store)]
    for service in services:
        service._event_cursor = 2**62  # skip every hint; only real watch keyset repair remains
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda service: service.tick(limit=1), services))
    assert all(row["errors"] == 0 for row in results)
    saved = c.c.store.get(WATCHES, watch["id"], c.user)
    assert saved["delivered"] and c.c.store.get("tasks", task["id"], c.user)["status"] == "queued"
    assert len([event for event in c.c.store.events(c.user, task["id"], limit=1000) if event["type"] == "task.review.ready"]) == 1


def colony_wait(c, independent=False, *, source=None, deferred=False):
    from hive.comb import CELLS, QUESTION, MAX_SUBQUESTIONS, View
    from hive.enterprise import swarm_publication as publication
    from hive.models import Contribution
    import time
    source = source or prepared(c)
    runtime = actual_runtime(c)
    task = c.c.store.update("tasks", c.task["id"], c.user, {"mode": "colony", "lease_until": 0})
    engine = runtime.colony_engine
    agents = engine.colony.ensure(c.user.tenant_id, c.user.user_id)
    root = publication.seed(runtime, c.user, task)
    c.c.store.update(CELLS, root["id"], c.user, {"status": "closed"})
    # Explicit synthetic setup contributions, actual occupied turns and native
    # apply transactions. No provider is called; its forbidden hook is intact.
    asker = next(item for item in agents if item["caste"] == "orchestrator")
    for start in range(0, MAX_SUBQUESTIONS, 3):
        setup_turn = f"native-wait-fixture-{start}"
        setup_agent = engine.colony.occupy(c.user.tenant_id, asker["id"], setup_turn, task["id"],
            "decompose", root["id"], "持久测试贡献，不调用模型", time.time())
        setup_contribution = Contribution(action="ask", summary="显式合成的待审工作布置",
            questions=[{"text": f"独立实际工作{index}"} for index in range(start, min(start + 3, MAX_SUBQUESTIONS))])
        setup_record = c.c.store.create("contributions", {"agent_id": asker["id"], "turn_id": setup_turn,
            "work": "decompose", "focus_id": root["id"], "contribution": setup_contribution.model_dump(),
            "status": "recorded", "goal_version": task["goal_version"], "policy_version": task["policy_version"],
            "input_contract_protocol": publication.INPUT_PROTOCOL, "task_input_digest": publication.task_input_digest(task),
            "step": task["step"]}, c.user, task_id=task["id"])
        asyncio.run(engine.apply(c.user, c.user.tenant_id, setup_agent, task,
            {"work": "decompose", "focus_id": root["id"]}, setup_contribution, setup_record,
            View(c.c.store.list(CELLS, c.user, task["id"])), {}, setup_turn))
        engine._mark(c.user, setup_record, "applied")
        engine.colony.release(c.user.tenant_id, asker["id"], setup_turn, work="decompose", contribution="ask")
    by_text = {cell["text"]: cell for cell in c.c.store.list(CELLS, c.user, task["id"]) if cell["type"] == QUESTION}
    focuses = [by_text[f"独立实际工作{index}"] for index in range(MAX_SUBQUESTIONS)]
    for index in range(MAX_SUBQUESTIONS):
        focuses[index] = c.c.store.update(CELLS, focuses[index]["id"], c.user,
            {"status": "open" if index == 0 or (independent and index == 1) else "closed",
             "pheromone": 2, "pheromone_t": time.time()})
    offer = {"work": "investigate", "focus_id": focuses[0]["id"]}
    agent = next(agent for agent in agents if agent["caste"] == "forager")
    occupied = engine.colony.occupy(c.user.tenant_id, agent["id"], "actual-turn", task["id"], offer["work"], offer["focus_id"], "实际提交审核", time.time())
    contribution = Contribution(action="tool", tool="enterprise.review.submit", arguments={"intent_id": "colony-submit", "source_id": source["id"], "source_version": source["version"]}, summary="提交实际原件")
    record = c.c.store.create("contributions", {"agent_id": agent["id"], "work": offer["work"], "focus_id": offer["focus_id"],
        "contribution": contribution.model_dump(), "status": "recorded", "goal_version": 1, "policy_version": 1, "step": 0}, c.user, task_id=task["id"])
    if deferred:
        return locals()
    result = asyncio.run(engine.apply(c.user, c.user.tenant_id, occupied, task, offer, contribution, record,
        View(c.c.store.list(CELLS, c.user, task["id"])), {}, "actual-turn"))
    engine.colony.release(c.user.tenant_id, agent["id"], "actual-turn", work=offer["work"], contribution="tool", **result)
    return runtime, task, offer, agents, record


@pytest.mark.parametrize("independent", [False, True])
def test_real_swarm_contribution_waits_locally_and_only_all_waiting_parks_root(adapter_case, independent):
    import time
    c = adapter_case
    runtime, task, offer, agents, record = colony_wait(c, independent)
    engine = runtime.colony_engine
    assert c.c.store.get("tasks", task["id"], c.user)["status"] == "running"
    assert (offer["work"], offer["focus_id"]) in runtime.enterprise_review_waits.pending_focuses(c.user, task["id"])
    asyncio.run(engine.tick_tenant(c.user.tenant_id, [task], time.time(), 0))
    current = c.c.store.get("tasks", task["id"], c.user)
    assert current["status"] == ("running" if independent else "waiting_review")
    assert not engine.inflight and not engine.mission_faults
    from hive.enterprise.tool_review_waits import WATCHES
    watch = c.c.store.list(WATCHES, c.user, task_id=task["id"])[0]
    approve(c, c.c.processes.get(c.user, watch["process_id"]))
    runtime.enterprise_review_waits.tick(limit=100)
    assert c.c.store.get("tasks", task["id"], c.user)["status"] == "running"
    assert not runtime.enterprise_review_waits.pending_focuses(c.user, task["id"])
    assert all(not engine.colony.get(c.user.tenant_id, a["id"]).get("turn_id") for a in agents)


def allow_children(c):
    from hive.enterprise.tool_delegations import DELEGATIONS
    return c.c.store.update(DELEGATIONS, c.delegation["id"], c.user, {"allow_descendants": True})


def child(c, title, *, status="running", parent=None):
    return c.c.store.create("tasks", {"title": title, "goal": "SECRET-CHILD-GOAL-" + title,
        "mode": "hybrid", "status": status, "grant_id": c.grant["id"], "parent_id": parent or c.task["id"],
        "root_id": c.task["id"], "parent_goal_version": 1, "goal_version": 1, "policy_version": 1,
        "step": 0, "lease_epoch": 1, "lease_until": 0}, c.user)


def test_tree_child_review_does_not_block_parallel_child_or_unrelated_root(adapter_case):
    c = adapter_case
    source = prepared(c)
    allow_children(c)
    first, second = child(c, "待审"), child(c, "独立工作", status="queued")
    unrelated = c.c.store.create("tasks", {"title": "别的宇宙", "goal": "独立目标", "mode": "hybrid", "status": "queued"}, c.user)
    c.c.store.update("tasks", c.task["id"], c.user, {"status": "waiting_children"})
    runtime = actual_runtime(c)
    task, value = decision(c, source, task_id=first["id"])
    asyncio.run(runtime.apply(c.user, task, value))
    assert c.c.store.get("tasks", first["id"], c.user)["status"] == "waiting_review"
    assert c.c.store.get("tasks", second["id"], c.user)["status"] == "queued"
    assert c.c.store.get("tasks", unrelated["id"], c.user)["status"] == "queued"
    assert c.c.store.get("tasks", c.task["id"], c.user)["status"] == "waiting_children"


@pytest.mark.parametrize("action", ["pause", "cancel"])
def test_runtime_lost_read_control_is_metadata_only_complete_tree_and_versioned(adapter_case, action):
    c = adapter_case
    allow_children(c)
    descendants = [child(c, f"child-{index}", status="queued") for index in range(205)]
    grandchild = child(c, "grandchild", parent=descendants[0]["id"])
    outsider = c.c.store.create("tasks", {"title": "独立本人任务", "goal": "KEEP-INDEPENDENT", "mode": "hybrid", "status": "queued"}, c.user)
    original = c.c.store.get("tasks", c.task["id"], c.user)
    c.c.store.update("grants", c.grant["id"], c.user, {"revoked": True})
    with pytest.raises(AccessError):
        c.c.store.get("tasks", c.task["id"], c.user)
    runtime = actual_runtime(c)
    result = runtime.control(c.user, c.task["id"], action, expected_version=original["version"])
    assert not any(field in result for field in {"goal", "title", "receipt", "arguments", "progress", "last_summary"})
    expected = "paused" if action == "pause" else "cancelled"
    for item in [original, *descendants, grandchild]:
        raw = c.c.store.system_get("tasks", item["id"], c.user.tenant_id)
        assert raw["status"] == expected and raw["lease_until"] == 0
        assert raw["goal"] == item["goal"]
        assert raw["lease_epoch"] == item["lease_epoch"] + 1
    assert c.c.store.get("tasks", outsider["id"], c.user)["status"] == "queued"
    with pytest.raises(ConflictError):
        runtime.control(c.user, c.task["id"], action, expected_version=original["version"])
    with pytest.raises(AccessError):
        runtime.control(c.user, c.task["id"], "resume")
    with pytest.raises(AccessError):
        runtime.control(c.user, c.task["id"], "mode", mode="hybrid")


def test_explicit_pause_and_current_authorized_resume_rebind_only_control_lease(adapter_case):
    c = adapter_case
    runtime, source, task, watch, process = waiting(c)
    current = c.c.store.get("tasks", task["id"], c.user)
    runtime.control(c.user, task["id"], "pause", expected_version=current["version"])
    approve(c, process)
    runtime.enterprise_review_waits.tick()
    assert c.c.store.get("tasks", task["id"], c.user)["status"] == "paused"
    paused = c.c.store.get("tasks", task["id"], c.user)
    runtime.control(c.user, task["id"], "resume", expected_version=paused["version"])
    runtime.enterprise_review_waits.tick()
    assert c.c.store.get("tasks", task["id"], c.user)["status"] == "queued"


def test_formal_delegation_with_all_damaged_tags_remains_stoppable_metadata_only(adapter_case):
    c = adapter_case
    from hive.enterprise.tool_read_access import TAG_FIELDS
    original = c.c.store.get("tasks", c.task["id"], c.user)
    with c.c.store._transaction() as connection:
        row = connection.execute("SELECT data FROM documents WHERE kind=? AND id=?", ("tasks", original["id"])).fetchone()
        data = json.loads(row["data"])
        for field in TAG_FIELDS:
            data.pop(field, None)
        connection.execute("UPDATE documents SET data=? WHERE kind=? AND id=?", (c.c.store._json(data), "tasks", original["id"]))
    with pytest.raises(AccessError):
        c.c.store.get("tasks", original["id"], c.user)
    runtime = actual_runtime(c)
    result = runtime.control(c.user, original["id"], "cancel", expected_version=original["version"])
    assert "goal" not in result and result["status"] == "cancelled"
    raw = c.c.store.system_get("tasks", original["id"], c.user.tenant_id)
    assert raw["goal"] == original["goal"] and not any(field in raw for field in TAG_FIELDS)


def test_changed_delegation_epoch_resume_fails_without_mutating_the_paused_task(adapter_case):
    c = adapter_case
    runtime, source, task, watch, process = waiting(c)
    runtime.control(c.user, task["id"], "pause")
    from hive.enterprise.tool_delegations import DELEGATIONS
    delegated = c.c.store.get(DELEGATIONS, c.delegation["id"], c.user)
    c.c.store.update(DELEGATIONS, delegated["id"], c.user, {"authority_epoch": delegated["authority_epoch"] + 1})
    paused = c.c.store.get("tasks", task["id"], c.user)
    with pytest.raises(AccessError):
        runtime.control(c.user, task["id"], "resume", expected_version=paused["version"])
    assert c.c.store.get("tasks", task["id"], c.user) == paused


def test_crash_after_domain_commit_is_repaired_before_a_new_claim(adapter_case):
    from test_enterprise_tool_adapters import submit
    c = adapter_case
    source = prepared(c)
    _, _, _, process = submit(c, source)
    runtime = actual_runtime(c)
    with pytest.raises(ConflictError):
        runtime.claim(c.user, c.task["id"])
    current = c.c.store.get("tasks", c.task["id"], c.user)
    assert current["status"] == "waiting_review" and current["lease_epoch"] == 1 and current["step"] == 1
    from hive.enterprise.tool_review_waits import WATCHES
    watch = c.c.store.list(WATCHES, c.user, task_id=c.task["id"])[0]
    assert c.c.store.get("operations", watch["operation_id"], c.user)["status"] == "completed"
    assert len([row for row in c.c.processes.list(c.user) if row["record_id"] == source["id"]]) == 1


def test_actual_committed_review_can_repair_only_its_own_external_write_block(adapter_case):
    from test_enterprise_tool_adapters import submit
    c = adapter_case
    source = prepared(c)
    submit(c, source)
    c.c.store.update("tasks", c.task["id"], c.user, {"status": "blocked", "blocked_reason": "external_write", "error": "unknown outcome"})
    runtime = actual_runtime(c)
    assert runtime.enterprise_review_waits.tick()["errors"] == 0
    current = c.c.store.get("tasks", c.task["id"], c.user)
    assert current["status"] == "waiting_review" and current["error"] is None and current["blocked_reason"] is None


def test_normal_worker_enterprise_loop_compensates_missed_event_without_model(adapter_case):
    c = adapter_case
    runtime, source, task, watch, process = waiting(c)
    runtime.enterprise_review_waits._event_cursor = 2**62
    async def run():
        loop = asyncio.create_task(runtime.run_enterprise_loop())
        try:
            await asyncio.sleep(0.05)
            await asyncio.to_thread(approve, c, process)
            for _ in range(50):
                current = await asyncio.to_thread(c.c.store.get, "tasks", task["id"], c.user)
                if current["status"] == "queued":
                    return current
                await asyncio.sleep(0.1)
            pytest.fail("真实normal Worker企业维护循环未补偿待审唤醒")
        finally:
            runtime.stopping = True
            loop.cancel()
            await asyncio.gather(loop, return_exceptions=True)
    current = asyncio.run(run())
    assert current["step"] == 1 and current.get("tokens_used", 0) == 0


def test_actual_review_watch_is_new_protocol_carrier_for_independent_release_fence(adapter_case, tmp_path):
    from test_release_enterprise_tool_bridge import require_old_refused_new_accepted
    c = adapter_case
    runtime, source, task, watch, process = waiting(c)
    assert watch["kind"] == "enterprise_tool_review_watches"
    with c.c.store._transaction() as connection:
        connection.execute("DELETE FROM documents WHERE kind<>?", (watch["kind"],))
        connection.execute("DELETE FROM events")
    require_old_refused_new_accepted(c.c.store, tmp_path / "actual-review-watch-fence")


def test_standard_process_events_wake_even_when_watch_scan_has_no_rows(adapter_case):
    c = adapter_case
    runtime, source, task, watch, process = waiting(c)
    with c.c.store._read_snapshot() as connection:
        runtime.enterprise_review_waits._event_cursor = connection.execute("SELECT MAX(id) AS n FROM events").fetchone()["n"]
    runtime.enterprise_review_waits._watch_cursor = "z"
    approve(c, process)
    result = runtime.enterprise_review_waits.tick(limit=100)
    assert result["events"] > 0 and result["settled"] == 1
    assert c.c.store.get("tasks", task["id"], c.user)["status"] == "queued"


def test_keyset_advances_past_one_real_watch_without_a_fixed_total_cap(adapter_case):
    c = adapter_case
    sources = [prepared(c, "first"), prepared(c, "second")]
    allow_children(c)
    children = [child(c, "first"), child(c, "second")]
    runtime = actual_runtime(c)
    from hive.enterprise.tool_review_waits import WATCHES
    for source, item in zip(sources, children):
        task, value = decision(c, source, name="submit-" + item["id"], task_id=item["id"])
        asyncio.run(runtime.apply(c.user, task, value))
        watch = c.c.store.list(WATCHES, c.user, task_id=item["id"])[0]
        approve(c, c.c.processes.get(c.user, watch["process_id"]))
    runtime.enterprise_review_waits._event_cursor = 2**62
    assert runtime.enterprise_review_waits.tick(limit=1)["checked"] == 1
    first_cursor = runtime.enterprise_review_waits._watch_cursor
    assert first_cursor
    assert runtime.enterprise_review_waits.tick(limit=1)["checked"] == 1
    assert runtime.enterprise_review_waits._watch_cursor > first_cursor
    assert all(c.c.store.get("tasks", item["id"], c.user)["status"] == "queued" for item in children)


def test_concurrent_real_colony_submitters_share_one_active_focus_wait(adapter_case):
    import time
    from hive.comb import CELLS, View
    from hive.models import Contribution
    from hive.enterprise.tool_review_waits import WATCHES
    c = adapter_case
    sources = [prepared(c, "first"), prepared(c, "second")]
    setup = colony_wait(c, source=sources[0], deferred=True)
    runtime, engine, task, offer = (setup[name] for name in ["runtime", "engine", "task", "offer"])
    agent2 = next(agent for agent in setup["agents"] if agent["id"] != setup["agent"]["id"] and agent["caste"] == "forager")
    occupied2 = engine.colony.occupy(c.user.tenant_id, agent2["id"], "actual-second", task["id"], offer["work"], offer["focus_id"], "第二真实工蜂", time.time())
    value2 = Contribution(action="tool", tool="enterprise.review.submit", arguments={"intent_id": "colony-second", "source_id": sources[1]["id"], "source_version": sources[1]["version"]}, summary="并发待审")
    record2 = c.c.store.create("contributions", {"agent_id": agent2["id"], "work": offer["work"], "focus_id": offer["focus_id"], "contribution": value2.model_dump(),
        "status": "recorded", "goal_version": 1, "policy_version": 1, "step": 0}, c.user, task_id=task["id"])
    async def both():
        return await asyncio.gather(*[engine.apply(c.user, c.user.tenant_id, agent, task, offer, value, record,
            View(c.c.store.list(CELLS, c.user, task["id"])), {}, turn) for agent, value, record, turn in [
                (setup["occupied"], setup["contribution"], setup["record"], "actual-turn"),
                (occupied2, value2, record2, "actual-second")]])
    results = asyncio.run(both())
    assert all(result == {"keep_focus": False} for result in results)
    assert len(c.c.store.list(WATCHES, c.user, task_id=task["id"])) == 1
    assert len([row for row in c.c.processes.list(c.user) if row["record_id"] in {s["id"] for s in sources}]) == 1
    assert c.c.store.get("tasks", task["id"], c.user)["status"] == "running"
    for agent, turn in [(setup["agent"], "actual-turn"), (agent2, "actual-second")]:
        engine.colony.release(c.user.tenant_id, agent["id"], turn, work=offer["work"], contribution="tool", keep_focus=False)


def test_unreadable_pending_mission_does_not_abort_other_root_in_same_tenant(adapter_case):
    import time
    from hive.models import TaskCreate
    c = adapter_case
    runtime, task, offer, agents, record = colony_wait(c)
    grant = c.c.store.create("grants", {"name": "另一独立目标权限", "tools": ["files.read"], "revoked": False}, c.user)
    other = runtime.create_task(c.user, TaskCreate(title="另一目标", goal="独立环境研究", mode="colony", grant_id=grant["id"]))
    c.c.store.update("grants", c.grant["id"], c.user, {"revoked": True})
    asyncio.run(runtime.colony_engine.tick_tenant(c.user.tenant_id, [task, other], time.time(), 0))
    assert c.c.store.get("tasks", other["id"], c.user)["status"] == "running"


def test_revoke_between_wait_scan_and_park_does_not_abort_other_root(adapter_case, monkeypatch):
    import time
    from hive.models import TaskCreate
    c = adapter_case
    runtime, task, offer, agents, record = colony_wait(c)
    grant = c.c.store.create("grants", {"name": "另一独立目标权限", "tools": ["files.read"], "revoked": False}, c.user)
    other = runtime.create_task(c.user, TaskCreate(title="另一目标", goal="独立环境研究", mode="colony", grant_id=grant["id"]))
    original_park = runtime.enterprise_review_waits.park_colony
    def park(user, mission):
        c.c.store.update("grants", c.grant["id"], c.user, {"revoked": True})
        return original_park(user, mission)
    monkeypatch.setattr(runtime.enterprise_review_waits, "park_colony", park)
    observations = []
    original_regulate = runtime.colony_engine.colony.regulate
    def observe(tenant, demand, now):
        observations.append(dict(demand))
        return original_regulate(tenant, demand, now)
    monkeypatch.setattr(runtime.colony_engine.colony, "regulate", observe)
    asyncio.run(runtime.colony_engine.tick_tenant(c.user.tenant_id, [task, other], time.time(), 0))
    assert c.c.store.get("tasks", other["id"], c.user)["status"] == "running"
    assert observations and any(value > 0 for value in observations[-1].values())

