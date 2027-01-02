"""Real prior domain commits, original keys and current runtime fences; no model calls."""
import asyncio
import hashlib

import pytest
from test_enterprise_tool_adapter_support import adapter_case as adapter_fixture
from test_enterprise_tool_adapter_support import supplier_context  # noqa: F401
from test_enterprise_tool_review_waits import actual_runtime
from test_supplier_support import decimal_case, decimal_pg_url  # noqa: F401

from hive.models import Decision
from hive.store import ConflictError

adapter_case = adapter_fixture


def source_decision(c, task_id=None):
    task = c.c.store.get("tasks", task_id or c.task["id"], c.user)
    value = Decision(action="tool", tool="enterprise.supplier.source.create", arguments=c.registration("runtime-real-source"), summary="实际创建内部提案")
    row = c.c.store.create("decisions", {"status": "recorded", "goal_version": 1, "policy_version": 1,
        "step": 0, "decision": value.model_dump()}, c.user, task_id=task["id"])
    value._record_id = row["id"]
    return task, value


def interrupt_after_commit(c, runtime, task, value, monkeypatch):
    """The real domain commits; archive and first recovery fail as actual IO faults."""
    original_archive = runtime.tools.archive
    original_recover = runtime.tools.recover_enterprise_operation
    def archive(*args, **kwargs):
        raise OSError("controlled archive storage unavailable after real domain commit")
    def recover(*args, **kwargs):
        raise OSError("controlled first recovery ledger unavailable")
    monkeypatch.setattr(runtime.tools, "archive", archive)
    monkeypatch.setattr(runtime.tools, "recover_enterprise_operation", recover)
    try:
        with pytest.raises(OSError):
            asyncio.run(runtime.apply(c.user, task, value))
    finally:
        monkeypatch.setattr(runtime.tools, "archive", original_archive)
        monkeypatch.setattr(runtime.tools, "recover_enterprise_operation", original_recover)
    operations = c.c.store.list("operations", c.user, task_id=task["id"])
    assert len(operations) == 1 and operations[0]["status"] == "started"
    intents = c.c.store.list("enterprise_tool_intents", c.user, task_id=task.get("root_id") or task["id"])
    assert len(intents) == 1 and intents[0]["committed"] is True
    return operations[0], intents[0]


def test_actual_runtime_next_turn_recovers_original_source_before_generic_unknown_block(adapter_case, monkeypatch):
    c = adapter_case
    runtime = actual_runtime(c)
    task, value = source_decision(c)
    operation, intent = interrupt_after_commit(c, runtime, task, value, monkeypatch)
    current = c.c.store.get("tasks", task["id"], c.user)
    asyncio.run(runtime.execute_turn(c.user, current))
    after = c.c.store.get("tasks", task["id"], c.user)
    assert after["status"] == "queued" and after["step"] == 1
    confirmed = c.c.store.get("operations", operation["id"], c.user)
    assert confirmed["status"] == "completed" and confirmed["operation_key"] == operation["operation_key"]
    assert confirmed["operation_key"] == hashlib.sha256(f"{task['id']}:{value._record_id}".encode()).hexdigest()
    assert len(c.c.store.list("operations", c.user, task_id=task["id"])) == 1
    assert c.c.store.get("enterprise_tool_intents", intent["id"], c.user)["outcome"] == intent["outcome"]


def stalled(c, monkeypatch):
    runtime = actual_runtime(c)
    task, value = source_decision(c)
    operation, intent = interrupt_after_commit(c, runtime, task, value, monkeypatch)
    runtime.handle_fault(c.user, task, OSError("lost prior outcome"))
    current = c.c.store.get("tasks", task["id"], c.user)
    assert current["status"] == "blocked" and current["blocked_reason"] == "external_write"
    return runtime, task, operation, intent


def test_normal_worker_service_repairs_blocked_real_source_without_lease_or_business_replay(adapter_case, monkeypatch):
    c = adapter_case
    runtime, task, _operation, intent = stalled(c, monkeypatch)
    result = runtime.enterprise_operation_recovery.tick(limit=1)
    assert result["resumed"] == 1 and result["errors"] == 0
    current = c.c.store.get("tasks", task["id"], c.user)
    assert current["status"] == "queued" and current["step"] == 1 and current["lease_epoch"] == task["lease_epoch"]
    assert len(c.c.store.list("operations", c.user, task_id=task["id"])) == 1
    assert c.c.store.get("enterprise_tool_intents", intent["id"], c.user)["outcome"] == intent["outcome"]
    version = current["version"]
    runtime.enterprise_operation_recovery.tick(limit=1)
    assert c.c.store.get("tasks", task["id"], c.user)["version"] == version


@pytest.mark.parametrize("change", ["lease", "goal", "policy", "epoch", "revoke", "pause", "cancel"])
def test_historical_completed_fact_never_overrides_changed_execution_authority(adapter_case, monkeypatch, change):
    c = adapter_case
    runtime, task, operation, _intent = stalled(c, monkeypatch)
    updates = {"lease": {"lease_epoch": 2}, "goal": {"goal_version": 2}, "policy": {"policy_version": 2},
        "pause": {"status": "paused"}, "cancel": {"status": "cancelled"}}
    if change == "revoke":
        c.c.store.update("grants", c.grant["id"], c.user, {"revoked": True})
    elif change == "epoch":
        delegation = c.c.store.get("enterprise_task_delegations", c.delegation["id"], c.user)
        c.c.store.update("enterprise_task_delegations", delegation["id"], c.user, {"authority_epoch": delegation["authority_epoch"] + 1})
    else:
        c.c.store.update("tasks", task["id"], c.user, updates[change])
    before = c.c.store.system_get("tasks", task["id"], c.user.tenant_id)
    # Trusted metadata repair may prove history even after losing execution.
    actual = runtime.tools.recover_enterprise_operation(operation)
    assert actual["status"] == "completed"
    runtime.enterprise_operation_recovery.tick(limit=1)
    assert c.c.store.system_get("tasks", task["id"], c.user.tenant_id) == before
    assert len(c.c.store.system_query("enterprise_tool_intents", c.user.tenant_id)) == 1


@pytest.mark.parametrize("change", ["lease", "goal", "policy"])
def test_stale_runtime_worker_cannot_advance_new_generation_using_old_confirmed_result(adapter_case, monkeypatch, change):
    c = adapter_case
    runtime = actual_runtime(c)
    task, value = source_decision(c)
    _operation, _intent = interrupt_after_commit(c, runtime, task, value, monkeypatch)
    c.c.store.update("tasks", task["id"], c.user, {"lease_epoch" if change == "lease" else change + "_version": 2})
    before = c.c.store.system_get("tasks", task["id"], c.user.tenant_id)
    asyncio.run(runtime.execute_turn(c.user, task))
    assert c.c.store.system_get("tasks", task["id"], c.user.tenant_id) == before
    assert len(c.c.store.system_query("enterprise_tool_intents", c.user.tenant_id)) == 1


def test_uncommitted_actual_request_is_not_completed_or_resumed_by_normal_worker(adapter_case, monkeypatch):
    c = adapter_case
    runtime = actual_runtime(c)
    task, value = source_decision(c)
    def unavailable(*args, **kwargs):
        raise OSError("unproved dispatch transport failure")
    monkeypatch.setattr(runtime.tools, "_dispatch_enterprise", unavailable)
    with pytest.raises(OSError):
        asyncio.run(runtime.apply(c.user, task, value))
    runtime.handle_fault(c.user, task, OSError("unproved outcome"))
    runtime.enterprise_operation_recovery.tick(limit=1)
    current = c.c.store.get("tasks", task["id"], c.user)
    assert current["status"] == "blocked" and current["step"] == 0
    assert not c.c.store.list("enterprise_tool_intents", c.user, task_id=task["id"])
    operation = c.c.store.list("operations", c.user, task_id=task["id"])[0]
    assert operation["status"] == "unknown" and operation["execution_outcome"] == "unconfirmed"


def test_normal_enterprise_worker_loop_recovers_real_source_without_model(adapter_case, monkeypatch):
    c = adapter_case
    runtime, task, _operation, _intent = stalled(c, monkeypatch)
    async def run():
        loop = asyncio.create_task(runtime.run_enterprise_loop())
        try:
            for _ in range(60):
                current = await asyncio.to_thread(c.c.store.get, "tasks", task["id"], c.user)
                if current["status"] == "queued":
                    return current
                await asyncio.sleep(0.1)
            pytest.fail("normal enterprise Worker未自动补偿实际已提交来源")
        finally:
            runtime.stopping = True
            loop.cancel()
            await asyncio.gather(loop, return_exceptions=True)
    current = asyncio.run(run())
    assert current["step"] == 1 and current.get("tokens_used", 0) == 0


def colony_source(c):
    import time

    from hive.comb import CELLS, QUESTION, View
    from hive.models import Contribution
    runtime = actual_runtime(c)
    engine = runtime.colony_engine
    task = c.c.store.update("tasks", c.task["id"], c.user, {"mode": "colony"})
    agent = next(a for a in engine.colony.ensure(c.user.tenant_id, c.user.user_id) if a["caste"] == "forager")
    turn = "actual-source-turn"
    focus = c.c.store.create(CELLS, {"type": QUESTION, "text": "实际企业来源", "status": "open", "parent_id": None,
        "pheromone": 2, "pheromone_t": time.time()}, c.user, task_id=task["id"])
    offer = {"work": "investigate", "focus_id": focus["id"]}
    agent = engine.colony.occupy(c.user.tenant_id, agent["id"], turn, task["id"], offer["work"], focus["id"], "实际工具来源", time.time())
    contribution = Contribution(action="tool", tool="enterprise.supplier.source.create", arguments=c.registration("colony-real-source"), summary="实际内部来源")
    record = c.c.store.create("contributions", {"agent_id": agent["id"], "turn_id": turn, "work": offer["work"], "focus_id": focus["id"],
        "contribution": contribution.model_dump(), "status": "recorded", "goal_version": 1, "policy_version": 1, "step": 0}, c.user, task_id=task["id"])
    view = View(c.c.store.list(CELLS, c.user, task["id"]))
    return runtime, engine, task, agent, offer, contribution, record, view, turn


def test_actual_swarm_apply_recovers_persisted_original_result_after_archive_and_return_loss(adapter_case, monkeypatch):
    c = adapter_case
    runtime, engine, task, agent, offer, value, record, view, turn = colony_source(c)
    def archive(*args, **kwargs):
        raise OSError("actual committed domain archive unavailable")
    original = runtime.tools.recover_enterprise_operation
    calls = []
    def recover(*args, **kwargs):
        result = original(*args, **kwargs)
        calls.append(result["id"])
        if len(calls) == 1:
            raise OSError("first factual repair return lost after real metadata commit")
        return result
    monkeypatch.setattr(runtime.tools, "archive", archive)
    monkeypatch.setattr(runtime.tools, "recover_enterprise_operation", recover)
    result = asyncio.run(engine.apply(c.user, c.user.tenant_id, agent, task, offer, value, record, view, {}, turn))
    assert result["keep_focus"] is True and len(calls) == 2 and calls[0] == calls[1]
    assert c.c.store.get("tasks", task["id"], c.user)["status"] == "running"
    assert len(c.c.store.list("operations", c.user, task_id=task["id"])) == 1
    intents = c.c.store.list("enterprise_tool_intents", c.user, task_id=task["id"])
    assert len(intents) == 1 and intents[0]["committed"]
    engine.colony.release(c.user.tenant_id, agent["id"], turn, work=offer["work"], contribution="tool", **result)


def test_swarm_next_tick_reconciles_orphan_original_contribution_without_redispatch(adapter_case, monkeypatch):
    import time
    c = adapter_case
    runtime, engine, task, agent, offer, value, record, view, turn = colony_source(c)
    original = runtime.tools.recover_enterprise_operation
    def unavailable(*args, **kwargs):
        raise OSError("controlled recovery persistence unavailable")
    monkeypatch.setattr(runtime.tools, "archive", unavailable)
    monkeypatch.setattr(runtime.tools, "recover_enterprise_operation", unavailable)
    with pytest.raises(OSError):
        asyncio.run(engine.apply(c.user, c.user.tenant_id, agent, task, offer, value, record, view, {}, turn))
    engine.colony.release(c.user.tenant_id, agent["id"], turn, work=offer["work"], contribution="tool", failed=True)
    monkeypatch.setattr(runtime.tools, "recover_enterprise_operation", original)
    asyncio.run(engine.tick_tenant(c.user.tenant_id, [task], time.time(), 0))
    operation = c.c.store.list("operations", c.user, task_id=task["id"])[0]
    assert operation["status"] == "completed" and c.c.store.get("tasks", task["id"], c.user)["status"] == "running"
    assert len(c.c.store.list("enterprise_tool_intents", c.user, task_id=task["id"])) == 1


def test_live_colony_call_is_not_reclassified_as_unknown_by_parallel_worker(adapter_case, monkeypatch):
    import time
    from threading import Event

    from hive.enterprise.tool_adapters import EnterpriseToolAdapters
    c = adapter_case
    _runtime, engine, task, agent, offer, value, record, view, turn = colony_source(c)
    entered, release = Event(), Event()
    original = EnterpriseToolAdapters._write
    def held(self, invocation, body):
        entered.set()
        assert release.wait(15), "parallel Worker test did not release actual domain dispatch"
        return original(self, invocation, body)
    monkeypatch.setattr(EnterpriseToolAdapters, "_write", held)
    async def run():
        execution = asyncio.create_task(engine.apply(c.user, c.user.tenant_id, agent, task, offer, value, record, view, {}, turn))
        try:
            assert await asyncio.to_thread(entered.wait, 5)
            await engine.tick_tenant(c.user.tenant_id, [task], time.time(), 0)
            operation = c.c.store.list("operations", c.user, task_id=task["id"])[0]
            assert operation["status"] == "started"
            assert c.c.store.get("tasks", task["id"], c.user)["status"] == "running"
        finally:
            release.set()
        return await execution
    result = asyncio.run(run())
    assert result["keep_focus"] is True
    engine.colony.release(c.user.tenant_id, agent["id"], turn, work=offer["work"], contribution="tool", **result)


def test_one_root_recovery_io_failure_does_not_starve_next_keyset_root(adapter_case, monkeypatch):
    import uuid

    from hive.enterprise.tool_delegations import EnterpriseDelegationService
    from hive.models import TaskCreate
    c = adapter_case
    runtime, first, _operation, _intent = stalled(c, monkeypatch)
    second = runtime.create_task(c.user, TaskCreate(title="另一实际来源", goal="另一独立宇宙", grant_id=c.grant["id"], start_paused=True))
    EnterpriseDelegationService(c.c.store).create(c.user, {"root_task_id": second["id"],
        "tool_names": c.delegation["tool_names"], "supplier_operations": c.delegation["supplier_operations"],
        "resource_bindings": c.delegation["resource_bindings"], "source_scope": "team",
        "review_definition_id": c.definition["id"], "allow_descendants": False,
        "reason": "本人另一个明确授权的目标", "idempotency_key": uuid.uuid4().hex})
    c.c.store.update("tasks", second["id"], c.user, {"status": "running", "lease_epoch": 1})
    second, value = source_decision(c, second["id"])
    interrupt_after_commit(c, runtime, second, value, monkeypatch)
    runtime.handle_fault(c.user, second, OSError("second prior outcome lost"))
    original = runtime.tools.recover_enterprise_operation
    def recover(operation, **kwargs):
        if operation["task_id"] == first["id"]:
            raise OSError("controlled first universe proof IO failure")
        return original(operation, **kwargs)
    monkeypatch.setattr(runtime.tools, "recover_enterprise_operation", recover)
    for _ in range(3):
        runtime.enterprise_operation_recovery.tick(limit=1)
    assert c.c.store.get("tasks", second["id"], c.user)["status"] == "queued"
    assert c.c.store.get("tasks", first["id"], c.user)["status"] == "blocked"
    monkeypatch.setattr(runtime.tools, "recover_enterprise_operation", original)
    for _ in range(3):
        runtime.enterprise_operation_recovery.tick(limit=1)
    assert c.c.store.get("tasks", first["id"], c.user)["status"] == "queued"


@pytest.mark.parametrize("decimal_case", ["postgres"], indirect=True)
def test_actual_pg_pool_one_normal_recovery_uses_one_transaction_connection(adapter_case, monkeypatch):
    c = adapter_case
    assert hasattr(c.c.store, "pool")
    from hive.postgres import PostgresStore
    from hive.runtime import Runtime
    _runtime, task, _operation, _intent = stalled(c, monkeypatch)
    store = PostgresStore(c.c.store.data_dir, c.c.store.database_url, pool_size=1)
    try:
        other = Runtime(store, None, store.data_dir)
        result = other.enterprise_operation_recovery.tick(limit=1)
        assert result["resumed"] == 1 and result["errors"] == 0
        assert store.get("tasks", task["id"], c.user)["status"] == "queued"
    finally:
        store.close()


def test_parent_pause_blocks_child_auto_recovery_even_with_confirmed_source(adapter_case, monkeypatch):
    from test_enterprise_tool_review_waits import allow_children, child
    c = adapter_case
    allow_children(c)
    item = child(c, "实际受保护子来源")
    runtime = actual_runtime(c)
    task, value = source_decision(c, item["id"])
    operation, _intent = interrupt_after_commit(c, runtime, task, value, monkeypatch)
    runtime.handle_fault(c.user, task, OSError("child prior outcome lost"))
    c.c.store.update("tasks", c.task["id"], c.user, {"status": "paused"})
    before = c.c.store.get("tasks", task["id"], c.user)
    assert runtime.tools.recover_enterprise_operation(operation)["status"] == "completed"
    runtime.enterprise_operation_recovery.tick(limit=1)
    assert c.c.store.get("tasks", task["id"], c.user) == before


def test_swarm_archive_recovery_does_not_deposit_from_an_old_execution_lease(adapter_case, monkeypatch):
    c = adapter_case
    runtime, engine, task, agent, offer, value, record, view, turn = colony_source(c)
    before = c.c.store.get("cells", offer["focus_id"], c.user)
    def archive(*args, **kwargs):
        c.c.store.update("tasks", task["id"], c.user, {"lease_epoch": task["lease_epoch"] + 1})
        raise OSError("archive failed after lease superseded")
    monkeypatch.setattr(runtime.tools, "archive", archive)
    with pytest.raises(ConflictError):
        asyncio.run(engine.apply(c.user, c.user.tenant_id, agent, task, offer, value, record, view, {}, turn))
    current = c.c.store.get("tasks", task["id"], c.user)
    assert current["lease_epoch"] == task["lease_epoch"] + 1 and current["status"] == "running"
    assert c.c.store.get("cells", offer["focus_id"], c.user) == before
    operation = c.c.store.list("operations", c.user, task_id=task["id"])[0]
    assert operation["status"] == "completed"  # only the historical domain fact is confirmed
    engine.colony.release(c.user.tenant_id, agent["id"], turn, work=offer["work"], contribution="tool", failed=False)


def test_same_mission_actual_agent_turn_takeover_cannot_write_cell_from_late_receipt(adapter_case, monkeypatch):
    import time
    c = adapter_case
    runtime, engine, task, agent, offer, value, record, view, turn = colony_source(c)
    before = c.c.store.get("cells", offer["focus_id"], c.user)
    def takeover(*args, **kwargs):
        c.c.store.system_mutate("agents", agent["id"], c.user.tenant_id, lambda current: {"lease_until": time.time() - 1})
        engine.colony.occupy(c.user.tenant_id, agent["id"], "actual-takeover-turn", task["id"], offer["work"], offer["focus_id"], "真实新Worker接替", time.time())
        raise OSError("late archive response after actual agent turn takeover")
    monkeypatch.setattr(runtime.tools, "archive", takeover)
    with pytest.raises(ConflictError):
        asyncio.run(engine.apply(c.user, c.user.tenant_id, agent, task, offer, value, record, view, {}, turn))
    assert c.c.store.get("cells", offer["focus_id"], c.user) == before
    assert engine.colony.get(c.user.tenant_id, agent["id"])["turn_id"] == "actual-takeover-turn"
    operation = c.c.store.list("operations", c.user, task_id=task["id"])[0]
    assert operation["status"] == "completed" and c.c.store.get("tasks", task["id"], c.user)["lease_epoch"] == task["lease_epoch"]
    engine.colony.release(c.user.tenant_id, agent["id"], "actual-takeover-turn", work=offer["work"], contribution=None)


def test_actual_turn_guard_and_cell_deposit_serialize_against_takeover(adapter_case, monkeypatch):
    import time
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event
    c = adapter_case
    _runtime, engine, task, agent, offer, value, record, view, turn = colony_source(c)
    reached, release, takeover_started, takeover_done = Event(), Event(), Event(), Event()
    original_get = c.c.store._get
    def held(connection, kind, identifier, principal, **kwargs):
        if kind == "cells" and identifier == offer["focus_id"] and kwargs.get("write"):
            reached.set()
            assert release.wait(15), "cell transaction test did not release the current agent"
        return original_get(connection, kind, identifier, principal, **kwargs)
    monkeypatch.setattr(c.c.store, "_get", held)
    def takeover():
        takeover_started.set()
        c.c.store.system_mutate("agents", agent["id"], c.user.tenant_id, lambda current: {"lease_until": time.time() - 1})
        result = engine.colony.occupy(c.user.tenant_id, agent["id"], "serialized-new-turn", task["id"], offer["work"], offer["focus_id"], "实际接替", time.time())
        takeover_done.set()
        return result
    with ThreadPoolExecutor(max_workers=2) as pool:
        execution = pool.submit(lambda: asyncio.run(engine.apply(c.user, c.user.tenant_id, agent, task, offer, value, record, view, {}, turn)))
        assert reached.wait(10)
        newer = pool.submit(takeover)
        try:
            assert takeover_started.wait(5)
            assert not takeover_done.wait(0.2), "takeover bypassed the live agent row lock"
        finally:
            release.set()
        result = execution.result(15)
        occupied = newer.result(15)
    assert result["keep_focus"] is True and occupied["turn_id"] == "serialized-new-turn"
    assert len(c.c.store.list("operations", c.user, task_id=task["id"])) == 1
    engine.colony.release(c.user.tenant_id, agent["id"], "serialized-new-turn", work=offer["work"], contribution=None)


def test_actual_pause_between_enterprise_keyset_and_read_recovery_preserves_decision(adapter_case, monkeypatch):
    c = adapter_case
    runtime = actual_runtime(c)
    task, value = source_decision(c)
    operation = c.c.store.create("operations", {"name": "web.read", "status": "started", "replay_safe": True}, c.user, task_id=task["id"])
    original = runtime._pending_operation_pages
    paused = []
    def pause(principal, task_id, **kwargs):
        for page in original(principal, task_id, **kwargs):
            if not kwargs.get("enterprise_only") and not paused:
                paused.append(runtime.control(c.user, task["id"], "pause"))
            yield page
    monkeypatch.setattr(runtime, "_pending_operation_pages", pause)
    asyncio.run(runtime.execute_turn(c.user, task))
    assert paused and c.c.store.get("tasks", task["id"], c.user)["status"] == "paused"
    assert c.c.store.get("decisions", value._record_id, c.user)["status"] == "recorded"
    assert c.c.store.get("operations", operation["id"], c.user)["status"] == "started"


@pytest.mark.parametrize("pause", [False, True])
def test_ordinary_tail_unknown_write_after_1001_pending_reads_is_not_missed(decimal_case, monkeypatch, pause):
    from hive.models import TaskCreate
    from hive.runtime import Runtime
    store, user, _ = decimal_case
    runtime = Runtime(store, None, store.data_dir)
    model_calls = []
    async def forbidden(*args, **kwargs):
        model_calls.append(True)
        raise AssertionError("tail barrier/pause must not request a model")
    monkeypatch.setattr(runtime.provider, "complete", forbidden)
    task = runtime.create_task(user, TaskCreate(title="真实未决尾部", goal="不得漏掉旧写入意图"))
    task = runtime.claim(user, task["id"])
    decision = store.create("decisions", {"step": 0, "policy_version": 1, "goal_version": 1,
        "status": "recorded", "decision": Decision(action="wait", summary="真实未决意图暂不执行").model_dump()}, user, task_id=task["id"])
    # Real durable pending intent rows, not claimed remote effects or receipts.
    with store._transaction() as connection:
        for index in range(1001):
            store._create(connection, "operations", {"name": "files.read", "status": "started", "replay_safe": True},
                user, "private", task["id"], f"{index:064x}")
        tail = store._create(connection, "operations", {"name": "http.request", "status": "unknown", "replay_safe": False,
            "arguments": {"method": "POST", "url": "https://example.invalid/never-dispatched-in-test"}},
            user, "private", task["id"], "f" * 64)
    prefix = store.query("operations", user, filters={"task_id": task["id"], "status": ("in", ["started", "unknown"])}, limit=1000)
    assert len(prefix) == 1000 and tail["id"] not in {row["id"] for row in prefix}
    if pause:
        original = runtime._pending_operation_pages
        def stop(*args, **kwargs):
            pages = list(original(*args, **kwargs))
            runtime.control(user, task["id"], "pause")
            yield from pages
        monkeypatch.setattr(runtime, "_pending_operation_pages", stop)
    asyncio.run(runtime.execute_turn(user, task))
    current = store.get("tasks", task["id"], user)
    assert current["status"] == ("paused" if pause else "blocked")
    if not pause:
        assert current["blocked_reason"] == "external_write" and "unconfirmed" in current["error"]
    assert not model_calls and current["step"] == 0
    assert store.get("decisions", decision["id"], user)["status"] == "recorded"
    assert store.get("operations", "0" * 64, user)["status"] == "started"
    assert store.get("operations", tail["id"], user)["status"] == "unknown"

