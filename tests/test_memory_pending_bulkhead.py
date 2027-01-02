"""A bounded batch of broken learning sources cannot starve a later real delivery."""
from test_enterprise_artifact_publication import publication_case as publication_fixture
from test_enterprise_artifact_publication import publish
from test_enterprise_decimal import decimal_case as decimal_fixture
from test_enterprise_decimal import decimal_pg_url as pg_fixture

from hive.enterprise.tool_read_access import authority_mutation_guard
from hive.models import TaskCreate
from hive.task_creation import initial_task_record

decimal_case = decimal_fixture
decimal_pg_url = pg_fixture
publication_case = publication_fixture


async def test_memory_keyset_advances_past_one_thousand_actual_corrupt_pending_rows(publication_case):
    store, user, runtime, _, _, _ = publication_case
    good = publish(publication_case)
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
