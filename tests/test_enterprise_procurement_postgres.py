"""Procurement concurrency invariants against a real PostgreSQL adapter."""

from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest
from test_enterprise_postgres import enterprise_pg_url, people, pg_store  # noqa: F401
from test_enterprise_procurement import budget, post, purchase, receipt, reserve

from hive.auth import Auth, SecretVault
from hive.enterprise.apps import APP_BY_KEY
from hive.enterprise.processes import ProcessService
from hive.enterprise.procurement import POSTINGS, RESERVATIONS, ProcurementService
from hive.enterprise.records import RECORDS, RecordService
from hive.runtime import Runtime
from hive.store import ConflictError


@pytest.fixture
def procurement_pg(request):
    enterprise_store = request.getfixturevalue("pg_store")
    owner, member = people(enterprise_store)
    outsider, _ = Auth(enterprise_store).register("outside@procurement-pg.test", "a long enough password", "其他企业")
    records = RecordService(enterprise_store)
    for key in ("finance", "procurement"):
        records.install(owner, APP_BY_KEY[key])
    processes = ProcessService(
        enterprise_store, Runtime(enterprise_store, SecretVault(enterprise_store.data_dir), enterprise_store.data_dir)
    )
    definition = processes.create_definition(owner, {"name": "测试批准", "nodes": [{"id": "end", "type": "end"}]})
    return (
        enterprise_store, owner, member, outsider, records, processes, definition,
        ProcurementService(enterprise_store),
    )


def test_postgres_two_users_cannot_overreserve_budget(procurement_pg):
    store, owner, member, _, _, _, _, service = procurement_pg
    plan = budget(procurement_pg, "100")
    requests = [purchase(procurement_pg, "60", actor=actor) for actor in (owner, member)]
    gate = Barrier(2)

    def attempt(pair):
        actor, request = pair
        gate.wait(timeout=5)
        try:
            return reserve(service, actor, request, plan, "simultaneous-" + actor.user_id)
        except ConflictError:
            return None

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(attempt, zip((owner, member), requests, strict=True)))
    assert sum(result is not None for result in results) == 1
    assert service.summary(owner, plan["id"])["available_amount"] == "40"
    assert len(store.list(RESERVATIONS, owner)) == 1


def test_postgres_same_key_is_shared_between_authorized_actors(procurement_pg):
    store, owner, member, _, _, _, _, service = procurement_pg
    plan = budget(procurement_pg)
    request = purchase(procurement_pg, actor=member)
    gate = Barrier(2)

    def attempt(actor):
        gate.wait(timeout=5)
        return reserve(service, actor, request, plan, "same-business-request")

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(attempt, (owner, member)))
    assert sum(result["replayed"] for result in results) == 1
    assert len({result["reservation"]["id"] for result in results}) == 1
    assert len(store.list(RESERVATIONS, owner)) == 1


def test_postgres_concurrent_receipts_cannot_overaccept(procurement_pg):
    store, owner, member, _, _, _, _, service = procurement_pg
    request = purchase(procurement_pg, quantity=10, actor=member, approve=True)
    entries = [receipt(procurement_pg, request, 6, actor=actor) for actor in (owner, member)]
    gate = Barrier(2)

    def attempt(pair):
        actor, entry = pair
        gate.wait(timeout=5)
        try:
            return post(service, actor, entry, "accept-" + actor.user_id)
        except ConflictError:
            return None

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(attempt, zip((owner, member), entries, strict=True)))
    assert sum(result is not None for result in results) == 1
    assert service.summary(member, request["id"])["accepted_quantity"] == "6"
    assert service.summary(member, request["id"])["remaining_quantity"] == "4"
    assert len(store.list(POSTINGS, owner)) == 1


def test_postgres_budget_summary_does_not_lock_other_private_purchases(procurement_pg):
    store, owner, member, _, _, _, _, service = procurement_pg
    plan = budget(procurement_pg)
    private_request = purchase(procurement_pg, "20", actor=member, scope="private")
    reserve(service, member, private_request, plan, "private-purchase")
    own_request = purchase(procurement_pg, "30")
    with ThreadPoolExecutor(max_workers=1) as pool, store._transaction() as connection:
        store._get(connection, RECORDS, private_request["id"], member, write=True)
        future = pool.submit(reserve, service, owner, own_request, plan, "independent-purchase")
        result = future.result(timeout=5)
        assert result["reservation"]["status"] == "active"
    assert service.summary(owner, plan["id"])["reserved_amount"] == "50"
