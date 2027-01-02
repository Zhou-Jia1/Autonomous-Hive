"""Real PostgreSQL approval-transfer concurrency and fixed voting invariants."""

from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest
from test_enterprise_postgres import enterprise_pg_url, pg_store  # noqa: F401
from test_enterprise_process_transfer import do_transfer, transfer_environment, transfer_process

from hive.enterprise.records import RECORDS
from hive.store import ConflictError


@pytest.fixture
def transfer_pg(request):
    return transfer_environment(request.getfixturevalue("pg_store"))


def test_postgres_transfer_and_approve_are_serialized_by_instance_version(transfer_pg):
    store, owner, reviewer, _, target, _, _, _, service = transfer_pg
    _, record, process = transfer_process(transfer_pg)
    gate = Barrier(2)

    def attempt(choice):
        gate.wait(timeout=5)
        try:
            if choice == "transfer":
                return do_transfer(service, reviewer, process, target)
            return service.act(reviewer, process["id"], {"action": "approve", "version": process["version"]})
        except ConflictError:
            return None

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(attempt, ("approve", "transfer")))
    assert sum(result is not None for result in results) == 1
    saved = service.get(owner, process["id"])
    assert saved["version"] == process["version"] + 1
    assert sum(entry["action"] in {"approve", "transfer"} for entry in saved["history"]) == 1
    current_record = store.get(RECORDS, record["id"], owner)
    assert current_record["status"] == ("approved" if saved["status"] == "completed" else "in_review")


def test_postgres_two_way_transfer_does_not_lock_target_member_rows(transfer_pg):
    _, owner, first, second, _, _, _, _, service = transfer_pg
    _, _, one = transfer_process(transfer_pg, assignees=[first.user_id])
    _, _, two = transfer_process(transfer_pg, assignees=[second.user_id])
    gate = Barrier(2)

    def attempt(args):
        actor, process, target = args
        gate.wait(timeout=5)
        return do_transfer(service, actor, process, target)

    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(attempt, args) for args in ((first, one, second), (second, two, first))]
        results = [future.result(timeout=6) for future in futures]
    assert results[0]["assignee_ids"] == [second.user_id]
    assert results[1]["assignee_ids"] == [first.user_id]
    assert service.get(owner, one["id"])["version"] == one["version"] + 1
    assert service.get(owner, two["id"])["version"] == two["version"] + 1


def test_postgres_all_approval_keeps_vote_when_other_person_transfers(transfer_pg):
    store, owner, first, second, target, _, _, _, service = transfer_pg
    _, record, process = transfer_process(
        transfer_pg, assignees=[first.user_id, second.user_id], approval="all",
    )
    voted = service.act(first, process["id"], {"action": "approve", "version": process["version"]})
    moved = do_transfer(service, second, voted, target)
    assert moved["approvals"]["review"] == [first.user_id]
    assert moved["assignee_ids"] == [first.user_id, target.user_id]
    done = service.act(target, moved["id"], {"action": "approve", "version": moved["version"]})
    assert done["status"] == "completed"
    assert store.get(RECORDS, record["id"], owner)["status"] == "approved"
