import asyncio
import time

import pytest

from hive.auth import Auth
from hive.models import TaskCreate
from hive.placement import public_workers, request_handoff
from hive.runtime import Runtime
from hive.store import AccessError, ConflictError


@pytest.fixture()
def nodes(environment):
    store, user, vault, *_ = environment
    pair = [Runtime(store, vault, store.data_dir) for _ in range(2)]
    for node in pair:
        node._tasks_only = True
        store.record_worker(node.worker_id, node.metrics())
    task = pair[0].create_task(user, TaskCreate(title="交接", goal="验证检查点交接"))
    yield store, user, task, *pair
    for node in pair:
        asyncio.run(node.stop())


def test_running_transfer_waits_for_checkpoint_and_fences_writes(nodes):
    store, user, task, a, b = nodes
    leased = a.claim(user, task["id"])
    assert request_handoff(store, user, task["id"], b.worker_id, leased["version"])["state"] == "requested"
    with pytest.raises(ConflictError):
        b.claim(user, task["id"])
    with pytest.raises(ConflictError):
        b.commit(user, leased, {"step": 40})
    a.commit(user, leased, {"lease_until": time.time() + 180})
    a.commit(user, leased, {"status": "queued", "step": 1, "lease_until": 0})
    with pytest.raises(ConflictError):
        a.claim(user, task["id"])
    second = b.claim(user, task["id"])
    assert second["step"] == 1 and second["lease_epoch"] == leased["lease_epoch"] + 1
    assert second["handoff_state"] == "accepted" and not second["handoff_to"]
    with pytest.raises(ConflictError):
        a.commit(user, leased, {"status": "failed"})


def test_claim_filter_before_limit_and_expired_affinity_fallback(nodes):
    store, user, task, a, b = nodes
    request_handoff(store, user, task["id"], b.worker_id, task["version"])
    another = a.create_task(user, TaskCreate(title="执行", goal="另一任务"))
    def ready(worker):
        return store.ready_tasks(time.time(), limit=1, worker_id=worker.worker_id,
                                 ordinary_only=True, tasks_only=True)[0]["id"]
    assert ready(a) == another["id"]
    store.unregister_worker(b.worker_id)
    store.mutate("tasks", task["id"], user, lambda doc: {"handoff_until": time.time() - 1})
    claimed = a.claim(user, task["id"])
    assert claimed["handoff_state"] == "expired"


def test_expired_turn_cannot_commit_fail_or_create_children(nodes):
    store, user, task, a, b = nodes
    leased = a.claim(user, task["id"])
    store.mutate("tasks", task["id"], user, lambda doc: {"lease_until": time.time() - 1})
    with pytest.raises(ConflictError):
        a.commit(user, leased, {"status": "completed"})
    with pytest.raises(ConflictError):
        store.fail_turn(user, task["id"], leased["lease_epoch"], 0, {"status": "failed"})
    with pytest.raises(ConflictError), store._transaction() as c:
        store._check_guard(c, user, {"task_id": task["id"], "lease_epoch": leased["lease_epoch"]})
    assert b.claim(user, task["id"])["lease_epoch"] > leased["lease_epoch"]


def test_draining_nodes_stale_versions_and_unrelated_owners_rejected(nodes):
    store, user, task, a, b = nodes
    peer, _ = Auth(store).register("peer@test.example", "peer-local-password", "Peer",
                                   invite_token=Auth(store).invite(user))
    with pytest.raises((AccessError, LookupError)):
        request_handoff(store, peer, task["id"], b.worker_id, task["version"])
    with pytest.raises(ConflictError):
        request_handoff(store, user, task["id"], b.worker_id, task["version"] + 1)
    store.record_worker(b.worker_id, {**b.metrics(), "draining": True})
    with pytest.raises(ConflictError):
        request_handoff(store, user, task["id"], b.worker_id, task["version"])
    assert all(set(m) == {"worker_id", "pool", "draining", "capacity", "active_workers"}
               for m in public_workers(store))


@pytest.mark.asyncio
async def test_task_pool_drain_waits_for_active_turn_and_removes_presence(environment, monkeypatch):
    store, user, vault, *_ = environment
    node = Runtime(store, vault, store.data_dir)
    node.create_task(user, TaskCreate(title="排空任务", goal="检查停止接单"))
    entered, resume = asyncio.Event(), asyncio.Event()

    async def turn(*args):
        entered.set()
        await resume.wait()

    monkeypatch.setattr(node, "execute_turn", turn)
    try:
        await node.start(tasks_only=True)
        await asyncio.wait_for(entered.wait(), timeout=10)
        assert set(node.queue_status()["queues"]) == {"hive", "hive.maintenance"}
        assert not await node.drain(timeout=0.2)
        assert public_workers(store)[0]["draining"] is True
        resume.set()
        assert await node.drain(timeout=2)
        assert not node.queue_status()["ready"]
    finally:
        resume.set()
        await node.stop()
    assert not public_workers(store)


def test_cooldown_is_filtered_before_fair_rank_and_limit(nodes):
    store, user, task, a, _ = nodes
    store.mutate("tasks", task["id"], user, lambda doc: {"provider_id": "cold", "priority": 10})
    other = a.create_task(user, TaskCreate(title="普通任务", goal="另一可用模型"))
    page = store.ready_tasks(time.time(), limit=1, ordinary_only=True, cooling=("cold",))
    assert page[0]["id"] == other["id"] and page[0]["fair_rank"] == 1


def test_racing_maintenance_skips_only_superseded_record(nodes, monkeypatch):
    store, user, task, a, _ = nodes
    other = a.create_task(user, TaskCreate(title="普通任务", goal="等待唤醒"))
    for row in (task, other):
        store.mutate("tasks", row["id"], user, lambda doc: {"status": "sleeping", "next_run_at": 0})
    original = a._maintain_task
    seen = []
    def once(doc, now):
        seen.append(doc["id"])
        if len(seen) == 1:
            raise ConflictError("lost CAS")
        original(doc, now)
    monkeypatch.setattr(a, "_maintain_task", once)
    a.maintenance()
    assert len(seen) == 2 and store.get("tasks", seen[1], user)["status"] == "queued"


@pytest.mark.asyncio
async def test_drain_timeout_includes_admission(environment):
    store, user, vault, *_ = environment
    node = Runtime(store, vault, store.data_dir)
    try:
        async with node._admission:
            assert not await asyncio.wait_for(node.drain(timeout=.02), timeout=1)
    finally:
        await node.stop()
