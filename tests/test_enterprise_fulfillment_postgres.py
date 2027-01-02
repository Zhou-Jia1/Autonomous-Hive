"""Real PostgreSQL transactions and multiworker fulfillment maintenance."""

import os
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor

import psycopg
import pytest
from psycopg import sql
from psycopg.conninfo import make_conninfo
from test_enterprise_fulfillment import build_case, configure_ai

from hive.enterprise.fulfillment import COMMANDS, PLANS, REMINDERS, FulfillmentService
from hive.enterprise.records import RECORDS
from hive.postgres import PostgresStore
from hive.store import ConflictError


@pytest.fixture(scope="module")
def fulfillment_pg_url(tmp_path_factory):
    database_url = os.environ.get("HIVE_TEST_DATABASE_URL")
    if database_url:
        yield database_url
        return
    import pgserver

    server = pgserver.get_server(tmp_path_factory.mktemp("fulfillment-pg") / "pgdata", cleanup_mode="stop")
    yield server.get_uri()


@pytest.fixture
def pg_case(tmp_path, fulfillment_pg_url):
    schema = "fulfillment_pg_" + uuid.uuid4().hex
    with psycopg.connect(fulfillment_pg_url, autocommit=True) as connection:
        connection.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(schema)))
    store = None
    try:
        store = PostgresStore(tmp_path, make_conninfo(fulfillment_pg_url, options=f"-c search_path={schema}"))
        yield build_case(store)
    finally:
        if store is not None:
            store.close()
        with psycopg.connect(fulfillment_pg_url, autocommit=True) as connection:
            connection.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(sql.Identifier(schema)))


def together(*calls):
    barrier = threading.Barrier(len(calls))

    def run(call):
        barrier.wait(15)
        try:
            return call()
        except ConflictError as error:
            return error

    with ThreadPoolExecutor(max_workers=len(calls)) as executor:
        futures = [executor.submit(run, call) for call in calls]
        return [future.result(30) for future in futures]


def test_postgres_same_command_creates_one_plan_and_second_key_cannot_duplicate(pg_case):
    case = pg_case
    c = case.chain()
    body = case.body(c)
    results = together(*(lambda: case.service.create(case.owner, c["project"]["id"], body) for _ in range(2)))
    assert all(isinstance(result, dict) for result in results)
    assert len({result["plan"]["id"] for result in results}) == 1
    assert sum(result["replayed"] for result in results) == 1
    with pytest.raises(ConflictError):
        case.service.create(case.owner, c["project"]["id"], case.body(c))
    assert len(case.store.list(PLANS, case.owner)) == 1


def test_postgres_different_commands_same_source_have_one_winner(pg_case):
    case = pg_case
    c = case.chain()
    bodies = [case.body(c), case.body(c)]
    results = together(*(lambda body=body: case.service.create(case.owner, c["project"]["id"], body) for body in bodies))
    assert len([result for result in results if isinstance(result, dict)]) == 1
    assert len(case.store.list(PLANS, case.owner)) == len(case.store.list(COMMANDS, case.owner)) == 1


def test_postgres_two_maintenance_nodes_emit_one_reminder_per_recipient_phase(pg_case):
    case = pg_case
    c = case.chain()
    case.service.create(case.owner, c["project"]["id"], case.body(c, assignee=case.member))
    other = FulfillmentService(case.store)
    together(lambda: case.service.tick("2026-11-10T23:59:59+08:00"), lambda: other.tick("2026-11-10T23:59:59+08:00"))
    together(lambda: case.service.tick("2026-11-11T00:00:00+08:00"), lambda: other.tick("2026-11-11T00:00:00+08:00"))
    with case.store._connect() as connection:
        count = connection.execute("SELECT COUNT(*) AS n FROM documents WHERE kind=?", (REMINDERS,)).fetchone()["n"]
    assert count == 4
    for person in (case.owner, case.member):
        assert sorted(r["phase"] for r in case.service.inbox(person)["reminders"]) == ["due_soon", "overdue"]


def test_postgres_acceptance_version_touch_completes_then_reversal_invalidates(pg_case):
    case = pg_case
    c = case.chain()
    case.service.create(case.owner, c["obligation"]["id"], case.body(c, "obligation"))
    acceptance = case.accept(c)
    case.service.tick()
    plan = case.service.for_record(case.owner, c["obligation"]["id"])["plans"][0]
    assert plan["state"] == "completed"
    case.revenue.reverse(case.owner, "acceptance", acceptance["id"], {
        "version": case.store.get(RECORDS, c["deliverable"]["id"], case.owner)["version"],
        "reason": "明确冲销", "idempotency_key": "reverse"})
    case.service.tick()
    assert case.service.for_record(case.owner, c["obligation"]["id"])["plans"][0]["state"] == "completion_invalidated"


def test_postgres_late_failure_rolls_back_plan_source_lock_command_history_events(pg_case, monkeypatch):
    case = pg_case
    c = case.chain()
    source = case.store.get(RECORDS, c["project"]["id"], case.owner)
    before = len(case.store.events(case.owner, limit=1000))

    def fail(*_args, **_kwargs):
        raise RuntimeError("late command persistence failure")

    monkeypatch.setattr(case.service, "_save_command", fail)
    with pytest.raises(RuntimeError, match="late"):
        case.service.create(case.owner, source["id"], case.body(c))
    assert not case.store.list(PLANS, case.owner)
    assert not case.store.list(COMMANDS, case.owner)
    assert case.store.get(RECORDS, source["id"], case.owner) == source
    assert len(case.store.events(case.owner, limit=1000)) == before


def test_postgres_two_ai_dispatch_workers_attach_one_private_task(pg_case):
    case = pg_case
    ai = configure_ai(case)
    c = case.chain()
    p = case.service.create(case.owner, c["project"]["id"], case.body(c, ai=ai))["plan"]
    assert p["state"] == "in_progress"
    other = FulfillmentService(case.store, case.service.runtime)
    together(lambda: case.service.tick(), lambda: other.tick())
    plan = case.service.for_record(case.owner, c["project"]["id"])["plans"][0]
    tasks = case.store.list("tasks", case.owner)
    assert len(tasks) == 1 and tasks[0]["id"] == plan["task_id"]
    assert tasks[0]["status"] == "queued" and tasks[0]["scope"] == "private"
