"""Exercise the production adapter against an actual PostgreSQL server."""

import os
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor

import psycopg
import pytest
from psycopg import sql
from psycopg.conninfo import make_conninfo

from hive.auth import Auth
from hive.memory import Memory
from hive.postgres import PostgresStore
from hive.store import AccessError, ConflictError


@pytest.fixture
def pg_store(tmp_path):
    database_url = os.environ.get("HIVE_TEST_DATABASE_URL")
    if not database_url:
        pgserver = pytest.importorskip(
            "pgserver", reason="Set HIVE_TEST_DATABASE_URL for PostgreSQL integration"
        )
        server = pgserver.get_server(tmp_path / "pgdata", cleanup_mode="stop")
        database_url = server.get_uri()
    schema = "hive_test_" + uuid.uuid4().hex
    with psycopg.connect(database_url, autocommit=True) as connection:
        connection.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(schema)))
    scoped_url = make_conninfo(database_url, options=f"-c search_path={schema}")
    store = PostgresStore(tmp_path, scoped_url)
    yield store
    store.close()
    with psycopg.connect(database_url, autocommit=True) as connection:
        connection.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(sql.Identifier(schema)))


def test_postgres_fault_commit_fences_leases_and_preserves_other_owners_and_goal_versions(pg_store):
    auth = Auth(pg_store)
    alice, _ = auth.register("fault-alice@example.com", "a long test password", "Alice")
    bob, _ = auth.register(
        "fault-bob@example.com", "a long test password", "Bob", invite_token=auth.invite(alice)
    )
    task = pg_store.create(
        "tasks",
        {"status": "running", "step": 0, "lease_epoch": 7, "goal_version": 1, "policy_version": 1},
        alice,
        scope="team",
    )
    data = {"step": 0, "goal_version": 1, "policy_version": 1, "status": "recorded"}
    decision = pg_store.create("decisions", data, alice, task_id=task["id"])
    private_other = pg_store.create("decisions", data, bob, task_id=task["id"])
    other_generation = pg_store.create("decisions", {**data, "goal_version": 2}, alice, task_id=task["id"])
    pg_store.fail_turn(alice, task["id"], 7, 0, {"status": "queued", "lease_until": 0})
    assert pg_store.get("decisions", decision["id"], alice)["status"] == "rejected"
    assert pg_store.get("decisions", private_other["id"], bob)["status"] == "recorded"
    assert pg_store.get("decisions", other_generation["id"], alice)["status"] == "recorded"
    pg_store.update("tasks", task["id"], alice, {"status": "paused", "lease_epoch": 8})
    pg_store.update("decisions", decision["id"], alice, {"status": "recorded"})
    with pytest.raises(ConflictError):
        pg_store.fail_turn(alice, task["id"], 7, 0, {"status": "blocked"})
    assert pg_store.get("decisions", decision["id"], alice)["status"] == "recorded"
    assert pg_store.get("tasks", task["id"], alice)["status"] == "paused"


def test_postgres_interrupted_read_recovery_is_atomic_and_fenced(pg_store):
    user, _ = Auth(pg_store).register("read-recovery@example.com", "a long test password", "Reader")
    task = pg_store.create(
        "tasks",
        {"status": "running", "step": 2, "lease_epoch": 9, "goal_version": 1, "policy_version": 1},
        user,
    )
    read = pg_store.create("operations", {"status": "started", "replay_safe": True}, user, task_id=task["id"])
    write = pg_store.create(
        "operations", {"status": "unknown", "replay_safe": False}, user, task_id=task["id"]
    )
    decision = pg_store.create(
        "decisions",
        {"step": 2, "goal_version": 1, "policy_version": 1, "status": "recorded"},
        user,
        task_id=task["id"],
    )
    with pytest.raises(ConflictError):
        pg_store.recover_interrupted_reads(user, task["id"], 9, 2, [read["id"], write["id"]])
    assert pg_store.get("operations", read["id"], user)["status"] == "started"
    assert pg_store.get("decisions", decision["id"], user)["status"] == "recorded"
    pg_store.recover_interrupted_reads(user, task["id"], 9, 2, [read["id"]])
    assert pg_store.get("operations", read["id"], user)["status"] == "failed"
    assert pg_store.get("decisions", decision["id"], user)["status"] == "rejected"
    pg_store.update("tasks", task["id"], user, {"status": "paused", "lease_epoch": 10})
    pg_store.update("decisions", decision["id"], user, {"status": "recorded"})
    with pytest.raises(ConflictError):
        pg_store.recover_interrupted_reads(user, task["id"], 9, 2, [read["id"]])
    assert pg_store.get("decisions", decision["id"], user)["status"] == "recorded"


def test_postgres_observation_counts_and_cursor_ties_are_complete(pg_store):
    user, _ = Auth(pg_store).register("observation@example.com", "a long test password", "Observer")
    root = pg_store.create("tasks", {"title": "Root", "status": "queued"}, user)
    for _ in range(7):
        pg_store.create("operations", {"name": "web.read", "status": "completed"}, user, task_id=root["id"])
    with pg_store._transaction() as connection:
        connection.execute(
            "UPDATE documents SET created_at=? WHERE kind='operations' AND task_id=?",
            (root["created_at"], root["id"]),
        )
    first = pg_store.observe_universe(user, root["id"], kind="operations", limit=2)
    assert first["totals"]["operations"] == 7
    assert first["states"]["operations"]["completed"] == 7
    ids = {row["id"] for row in first["records"]["operations"]}
    cursor = first["pages"]["operations"]["next_cursor"]
    while cursor:
        page = pg_store.observe_universe(user, root["id"], kind="operations", cursor=cursor, limit=2)
        rows = page["records"]["operations"]
        assert not ids.intersection(row["id"] for row in rows)
        ids.update(row["id"] for row in rows)
        cursor = page["pages"]["operations"]["next_cursor"]
    assert len(ids) == 7


def test_postgres_parent_replanning_is_fenced_and_idempotent(pg_store):
    user, _ = Auth(pg_store).register("replan@example.com", "a long test password", "Planner")
    parent = pg_store.create(
        "tasks",
        {
            "title": "Root",
            "goal": "User goal",
            "status": "running",
            "lease_epoch": 3,
            "step": 4,
            "mode": "hive",
            "goal_version": 1,
        },
        user,
    )
    child = pg_store.create(
        "tasks",
        {
            "title": "Child",
            "goal": "Old plan",
            "status": "awaiting_parent",
            "lease_epoch": 1,
            "step": 9,
            "parent_id": parent["id"],
            "parent_goal_version": 1,
            "goal_version": 1,
            "grant_id": "unchanged",
        },
        user,
    )
    pg_store.revise_child_goal(
        user, parent["id"], 3, child["id"], "Use available evidence", "Adapt", revision_key="one-turn"
    )
    pg_store.revise_child_goal(
        user, parent["id"], 3, child["id"], "Use available evidence", "Adapt", revision_key="one-turn"
    )
    current = pg_store.get("tasks", child["id"], user)
    assert current["goal_version"] == 2 and current["grant_id"] == "unchanged"
    assert pg_store.get("tasks", parent["id"], user)["goal"] == "User goal"
    pg_store.update("tasks", parent["id"], user, {"status": "paused", "lease_epoch": 4})
    with pytest.raises(ConflictError):
        pg_store.revise_child_goal(
            user, parent["id"], 3, child["id"], "Stale overwrite", "Invalid", revision_key="other-turn"
        )
    assert pg_store.get("tasks", child["id"], user)["goal"] == "Use available evidence"


def test_postgres_auth_private_scope_query_and_events(pg_store):
    auth = Auth(pg_store)
    alice, token = auth.register("alice@example.com", "postgres test password", "Alice")
    invitation = auth.invite(alice)
    bob, _ = auth.register("bob@example.com", "postgres test password", "Bob", invite_token=invitation)
    private = pg_store.create(
        "tasks", {"status": "queued", "next_run_at": 0, "lease_until": 0, "priority": 1}, alice
    )
    shared = pg_store.create(
        "tasks", {"status": "queued", "next_run_at": 0, "lease_until": 0, "priority": 5}, alice, scope="team"
    )
    assert pg_store.query("tasks", bob) == [shared]
    with pytest.raises(AccessError):
        pg_store.get("tasks", private["id"], bob)
    assert pg_store.ready_tasks(1)[0]["id"] == shared["id"]
    assert len(pg_store.events(bob)) == 1
    assert auth.authenticate(token) == alice
    pg_store.update("tasks", private["id"], alice, {"priority": 5})
    pg_store.update("tasks", shared["id"], alice, {"last_scheduled_at": time.time()})
    assert pg_store.ready_tasks(time.time())[0]["id"] == private["id"]


def test_postgres_document_knowledge_index_and_scope_are_transactional(pg_store):
    import io

    from hive.knowledge import Knowledge

    user, _ = Auth(pg_store).register("knowledge@example.com", "a long test password", "Knowledge")
    knowledge = Knowledge(pg_store, pg_store.data_dir)
    source = knowledge.upload(user, "source.txt", io.BytesIO("现金流与营业收入改善。".encode()))
    assert knowledge.process_one("postgres-indexer")
    results = knowledge.search(user, "现金流")
    assert results[0]["source_id"] == source["id"]
    assert knowledge.read(user, results[0]["id"])["citation"].endswith("#1")
    knowledge.delete(user, source["id"])
    assert knowledge.search(user, "现金流") == []


def test_postgres_unlimited_token_budget_still_reconciles_real_usage(pg_store):
    import time

    user, _ = Auth(pg_store).register("unlimited@example.com", "a long test password", "Unlimited")
    grant = pg_store.create("grants", {"daily_tokens": None, "revoked": False}, user)
    root = pg_store.create("tasks", {"token_budget": None, "max_steps": 10}, user)
    reservation_id = uuid.uuid4().hex
    pg_store.reserve_budget(user, root["id"], grant["id"], reservation_id, 500_000_000, time.time() + 60)
    assert pg_store.get("tasks", root["id"], user)["tokens_reserved"] == 500_000_000
    pg_store.settle_budget(user, reservation_id, 300_000_000)
    assert pg_store.get("tasks", root["id"], user)["tokens_used"] == 300_000_000
    assert pg_store.get("grants", grant["id"], user)["daily_used"] == 300_000_000
    assert pg_store.get("grants", grant["id"], user)["daily_reserved"] == 0


def test_postgres_memory_index_ranking_scope_and_updates(pg_store):
    auth = Auth(pg_store)
    alice, _ = auth.register("memory@example.com", "postgres test password", "Alice")
    bob, _ = auth.register(
        "reader@example.com", "postgres test password", "Bob", invite_token=auth.invite(alice)
    )
    private = pg_store.create(
        "memories", {"problem": "数据库恢复", "status": "active", "successes": 99}, alice
    )
    first = pg_store.create(
        "memories", {"problem": "数据库恢复", "status": "active", "successes": 2}, alice, scope="team"
    )
    second = pg_store.create(
        "memories",
        {"problem": "数据库恢复", "status": "active", "successes": 5, "failures": 2},
        alice,
        scope="team",
    )
    assert [card["id"] for card in Memory(pg_store).retrieve(bob, "数据库恢复")] == [
        first["id"],
        second["id"],
    ]
    assert Memory(pg_store).retrieve(alice, "数据库恢复")[0]["id"] == private["id"]
    pg_store.update("memories", first["id"], alice, {"problem": "different"})
    assert [card["id"] for card in Memory(pg_store).retrieve(bob, "数据库恢复")] == [second["id"]]
    pg_store.delete("memories", second["id"], alice)
    assert Memory(pg_store).retrieve(bob, "数据库恢复") == []


def test_postgres_long_memory_terms_survive_index_and_legacy_backfill(pg_store):
    import random
    import string

    term = "".join(random.Random(42).choices(string.ascii_lowercase, k=4000))
    user, _ = Auth(pg_store).register("long@example.com", "postgres test password", "Owner")
    card = pg_store.create("memories", {"problem": term, "status": "active"}, user)
    assert Memory(pg_store).retrieve(user, term)[0]["id"] == card["id"]
    with pg_store._transaction() as connection:
        connection.execute("DELETE FROM memory_terms")
        connection.execute("DELETE FROM schema_migrations WHERE version='lexical_memory_index_v2'")
        connection.execute("INSERT INTO schema_migrations(version) VALUES('lexical_memory_index_v1')")
        legacy = "legacy" * 34
        connection.execute(
            "INSERT INTO memory_terms(tenant_id,document_id,term) VALUES(?,?,?)",
            (user.tenant_id, card["id"], legacy),
        )
        connection.execute(
            "UPDATE documents SET data=? WHERE kind='memories' AND id=?",
            (pg_store._json({"problem": term + " " + legacy, "status": "active"}), card["id"]),
        )
    reopened = PostgresStore(pg_store.data_dir, pg_store.database_url)
    try:
        assert Memory(reopened).retrieve(user, term)[0]["id"] == card["id"]
        assert Memory(reopened).retrieve(user, legacy)[0]["id"] == card["id"]
    finally:
        reopened.close()


def test_postgres_memory_batches_have_stable_ranking_snapshot(pg_store, monkeypatch):
    auth = Auth(pg_store)
    owner, _ = auth.register("snapshot@example.com", "postgres test password", "Owner")
    reader, _ = auth.register(
        "reader@example.com", "postgres test password", "Reader", invite_token=auth.invite(owner)
    )
    parent = pg_store.create("tasks", {}, owner)
    with pg_store._transaction() as connection:
        for _ in range(63):
            pg_store._create(
                connection,
                "memories",
                {"problem": "snapshot", "status": "active", "successes": 100},
                owner,
                "team",
                parent["id"],
            )
    first = pg_store.create(
        "memories", {"problem": "snapshot", "status": "active", "successes": 10}, owner, scope="team"
    )
    second = pg_store.create("memories", {"problem": "snapshot", "status": "active"}, owner, scope="team")
    readable = pg_store._parent_readable
    changed = False

    def change_score(connection, document, principal):
        nonlocal changed
        if document["id"] == first["id"] and not changed:
            changed = True
            pg_store.update("memories", first["id"], owner, {"failures": 10000})
        return readable(connection, document, principal)

    monkeypatch.setattr(pg_store, "_parent_readable", change_score)
    assert [card["id"] for card in Memory(pg_store).retrieve(reader, "snapshot", 2)] == [
        first["id"],
        second["id"],
    ]


def test_postgres_concurrent_cas_and_create_once(pg_store):
    user, _ = Auth(pg_store).register("owner@example.com", "postgres test password", "Owner")
    document = pg_store.create("tasks", {"value": 0}, user)
    barrier = threading.Barrier(8)

    def compete(index):
        barrier.wait()
        try:
            pg_store.update("tasks", document["id"], user, {"value": index}, expected_version=1)
            return True
        except ConflictError:
            return False

    with ThreadPoolExecutor(max_workers=8) as pool:
        assert sum(pool.map(compete, range(8))) == 1
        created = list(
            pool.map(
                lambda index: pg_store.create_once(
                    "operations", {"index": index}, user, "same-operation", task_id=document["id"]
                ),
                range(8),
            )
        )
    assert sum(item[1] for item in created) == 1
    assert len({item[0]["id"] for item in created}) == 1


def test_postgres_atomic_grant_budget(pg_store):
    user, _ = Auth(pg_store).register("budget@example.com", "postgres test password", "Budget")
    grant = pg_store.create("grants", {"daily_tokens": 100, "revoked": False}, user)
    roots = [pg_store.create("tasks", {"token_budget": 100}, user) for _ in range(8)]

    def reserve(index):
        try:
            pg_store.reserve_budget(
                user, roots[index]["id"], grant["id"], f"reservation-{index}", 30, 4000000000
            )
            return index
        except ConflictError:
            return None

    with ThreadPoolExecutor(max_workers=8) as pool:
        successes = [index for index in pool.map(reserve, range(8)) if index is not None]
    assert len(successes) == 3
    assert pg_store.get("grants", grant["id"], user)["daily_reserved"] == 90
    for index in successes:
        pg_store.settle_budget(user, f"reservation-{index}", 10)
        pg_store.settle_budget(user, f"reservation-{index}", 10)
    current = pg_store.get("grants", grant["id"], user)
    assert current["daily_reserved"] == 0
    assert current["daily_used"] == 30


def test_postgres_outbox_retains_late_commits(pg_store):
    user, _ = Auth(pg_store).register("events@example.com", "postgres test password", "Events")
    started, release = threading.Event(), threading.Event()

    def delayed_transaction():
        with pg_store._transaction() as connection:
            pg_store._create(connection, "memories", {"problem": "delayed"}, user, "private", None)
            started.set()
            assert release.wait(10)

    with ThreadPoolExecutor(max_workers=1) as pool:
        delayed = pool.submit(delayed_transaction)
        assert started.wait(10)
        second = pg_store.create("memories", {"problem": "committed first"}, user)
        first_batch = pg_store.events(user)
        assert first_batch[-1]["payload"]["id"] == second["id"]
        cursor = first_batch[-1]["id"]
        release.set()
        delayed.result()
    late_batch = pg_store.events(user, after=cursor)
    assert len(late_batch) == 1
    assert late_batch[0]["id"] > cursor
