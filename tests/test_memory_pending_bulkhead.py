"""A bounded batch of broken learning sources cannot starve a later real delivery."""
from test_postgres import pg_store  # noqa: F401
from test_runtime_maintenance_progress import completed_pending_memory, maintenance_case as maintenance_fixture

from hive.access import authority_mutation_guard
from hive.models import TaskCreate
from hive.task_creation import initial_task_record

maintenance_case = maintenance_fixture


def test_memory_keyset_advances_past_one_thousand_actual_corrupt_pending_rows(maintenance_case):
    store, user, runtime = maintenance_case.store, maintenance_case.owner, maintenance_case.runtime
    good = completed_pending_memory(maintenance_case, user)
    assert good["status"] == "completed" and good["memory_pending"]
    bad_ids = [f"{index:064x}" for index in range(1000)]
    assert max(bad_ids) < good["id"]  # native UUID task, before the real delivered root
    scope, seed = initial_task_record(TaskCreate(title="损坏的历史学习来源", goal="负例：缺少产物指针对应行"),
        extra={"status": "completed", "memory_pending": True, "verified_artifact": "missing-artifact-negative-fixture"})
    with store._transaction() as connection:
        authority_mutation_guard(store, connection, user)
        for identifier in bad_ids:
            store._create(connection, "tasks", seed, user, scope, None, identifier)
    runtime.maintenance()
    assert store.get("tasks", good["id"], user)["memory_pending"] is True
    assert not store.list("memories", user)
    assert runtime.maintenance_offsets["memory_pending_cursor"] == bad_ids[-1]
    runtime.maintenance()
    assert store.get("tasks", good["id"], user)["memory_pending"] is False
    memories = store.list("memories", user)
    assert len(memories) == 1 and memories[0]["source_task_ids"] == [good["id"]]
    assert memories[0]["evidence"] == [good["verified_artifact"]]
    assert all(store.get("tasks", identifier, user)["memory_pending"] for identifier in (bad_ids[0], bad_ids[-1]))
