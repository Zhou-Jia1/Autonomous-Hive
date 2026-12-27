"""Storage contract tests shared by local and future production adapters."""

import sqlite3
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime

import pytest

from hive.auth import Auth, SecretVault
from hive.store import AccessError, ConflictError, NotFoundError, Principal, Store


@pytest.fixture
def store(tmp_path):
    return Store(tmp_path)


@pytest.fixture
def people():
    return (
        Principal("alice", "one", "Alice", "alice@example.com", "admin"),
        Principal("bob", "one", "Bob", "bob@example.com", "member"),
        Principal("charlie", "two", "Charlie", "charlie@example.com", "admin"),
    )


def test_documents_persist_with_json_and_metadata(store, people):
    alice, _, _ = people
    document = store.create("tasks", {"title": "中文", "nested": {"x": [1, 2]}}, alice)
    restored = Store(store.data_dir).get("tasks", document["id"], alice)
    assert restored == document
    assert document["version"] == 1
    assert document["scope"] == "private"
    assert document["owner_id"] == alice.user_id
    assert isinstance(document["created_at"], str)
    with sqlite3.connect(store.db_path) as connection:
        assert connection.execute("PRAGMA journal_mode").fetchone()[0] == "wal"


def test_tenant_and_private_isolation_even_from_team_admin(store, people):
    alice, bob, charlie = people
    private = store.create("tasks", {"title": "Bob private"}, bob)
    shared = store.create("tasks", {"title": "Shared"}, bob, scope="team")
    assert store.list("tasks", alice) == [shared]
    assert store.list("tasks", charlie) == []
    with pytest.raises(AccessError):
        store.get("tasks", private["id"], alice)
    with pytest.raises(NotFoundError):
        store.get("tasks", shared["id"], charlie)
    with pytest.raises(AccessError):
        store.update("tasks", private["id"], alice, {"title": "stolen"})
    with pytest.raises(AccessError):
        store.delete("tasks", private["id"], alice)
    assert store.update("tasks", shared["id"], alice, {"title": "managed"})["title"] == "managed"


def test_team_member_can_read_but_cannot_edit_another_owners_team_doc(store, people):
    alice, bob, _ = people
    document = store.create("tasks", {"value": 0}, alice, scope="team")
    assert store.get("tasks", document["id"], bob)["value"] == 0
    for action in (
        lambda: store.update("tasks", document["id"], bob, {"value": 1}),
        lambda: store.mutate("tasks", document["id"], bob, lambda doc: {"value": 1}),
        lambda: store.delete("tasks", document["id"], bob),
    ):
        with pytest.raises(AccessError):
            action()


@pytest.mark.parametrize(
    "changes",
    [
        {"id": "new"},
        {"owner_id": "new"},
        {"tenant_id": "new"},
        {"version": 1},
        {"kind": "new"},
        {"task_id": "new"},
        {"scope": "public"},
    ],
)
def test_protected_document_metadata(store, people, changes):
    alice = people[0]
    document = store.create("tasks", {"value": 0}, alice)
    with pytest.raises(ValueError):
        store.update("tasks", document["id"], alice, changes)
    assert store.get("tasks", document["id"], alice) == document


def test_cas_one_winner_across_independent_connections(store, people):
    alice = people[0]
    document = store.create("tasks", {"value": 0}, alice)
    barrier = threading.Barrier(8)

    def write(value):
        competing = Store(store.data_dir)
        barrier.wait()
        try:
            competing.update("tasks", document["id"], alice, {"value": value}, expected_version=1)
            return True
        except ConflictError:
            return False

    with ThreadPoolExecutor(max_workers=8) as executor:
        assert sum(executor.map(write, range(8))) == 1
    assert store.get("tasks", document["id"], alice)["version"] == 2
    assert len(store.events(alice, task_id=document["id"])) == 2


def test_create_once_one_winner_across_concurrent_instances(store, people):
    alice = people[0]
    task = store.create("tasks", {}, alice)
    barrier = threading.Barrier(8)

    def create(index):
        other = Store(store.data_dir)
        barrier.wait()
        return other.create_once("operations", {"attempt": index}, alice, "request-123", task_id=task["id"])

    with ThreadPoolExecutor(max_workers=8) as executor:
        results = list(executor.map(create, range(8)))
    assert sum(created for _, created in results) == 1
    assert len({document["id"] for document, _ in results}) == 1
    assert all(document == results[0][0] for document, _ in results)
    assert len(store.list("operations", alice, task_id=task["id"])) == 1
    operation_events = [
        event for event in store.events(alice) if event["payload"].get("kind") == "operations"
    ]
    assert len(operation_events) == 1


def test_create_once_keys_scoped_by_tenant_user_and_kind(store, people):
    alice, bob, charlie = people
    first, created = store.create_once("tasks", {"value": "original"}, alice, "same")
    assert created
    duplicate, created = Store(store.data_dir).create_once("tasks", {"value": "replacement"}, alice, "same")
    assert not created
    assert duplicate == first
    others = [store.create_once("tasks", {}, person, "same")[0] for person in (bob, charlie)]
    others.append(store.create_once("goals", {}, alice, "same")[0])
    others.append(store.create_once("tasks", {}, alice, "different")[0])
    assert len({first["id"], *(document["id"] for document in others)}) == 5


def test_create_once_existing_document_rechecks_write_and_parent_access(store, people):
    alice, bob, _ = people
    task = store.create("tasks", {}, alice, scope="team")
    child, created = store.create_once("operations", {}, bob, "existing", task_id=task["id"])
    assert created
    store.update("tasks", task["id"], alice, {"scope": "private"})
    with pytest.raises(AccessError):
        store.create_once("operations", {}, bob, "existing", task_id=task["id"])
    assert len(store.list_system("operations")) == 1
    assert child["task_id"] == task["id"]
    with pytest.raises(ValueError):
        store.create_once("tasks", {}, alice, "")


def test_mutation_atomic_under_concurrency_and_callback_rollback(store, people):
    alice = people[0]
    document = store.create("tasks", {"count": 0}, alice)

    def increment(_):
        competing = Store(store.data_dir)
        competing.mutate("tasks", document["id"], alice, lambda doc: {"count": doc["count"] + 1})

    with ThreadPoolExecutor(max_workers=8) as executor:
        list(executor.map(increment, range(40)))
    assert store.get("tasks", document["id"], alice)["count"] == 40
    before_events = store.events(alice)

    def fail(doc):
        doc["count"] = 900
        raise ConflictError("Lease lost")

    with pytest.raises(ConflictError):
        store.mutate("tasks", document["id"], alice, fail)
    assert store.get("tasks", document["id"], alice)["count"] == 40
    assert store.events(alice) == before_events


def test_document_and_audit_event_commit_or_rollback_together(store, people, monkeypatch):
    alice = people[0]
    document = store.create("tasks", {"title": "old"}, alice)
    events = store.events(alice)

    def failed_audit(*args, **kwargs):
        raise RuntimeError("storage unavailable")

    monkeypatch.setattr(store, "_event", failed_audit)
    with pytest.raises(RuntimeError):
        store.update("tasks", document["id"], alice, {"title": "new"})
    with pytest.raises(RuntimeError):
        store.delete("tasks", document["id"], alice)
    with pytest.raises(RuntimeError):
        store.create("tasks", {"title": "new"}, alice)
    assert store.get("tasks", document["id"], alice) == document
    assert store.list("tasks", alice) == [document]
    assert store.events(alice) == events


def test_events_enforce_tenant_task_and_private_child_visibility(store, people):
    alice, bob, charlie = people
    private_task = store.create("tasks", {"title": "Private"}, bob)
    private_event = store.emit(bob, private_task["id"], "secret", {"secret": "Bob only"})
    shared_task = store.create("tasks", {"title": "Shared"}, alice, scope="team")
    team_event = store.emit(alice, shared_task["id"], "hello", {"message": "Team"})
    artifact = store.create("artifacts", {"secret": "Alice only"}, alice, task_id=shared_task["id"])
    visible = store.events(bob)
    assert private_event in visible
    assert team_event in visible
    assert not any(event["payload"].get("id") == artifact["id"] for event in visible)
    assert not any(event["type"] == "secret" for event in store.events(alice))
    assert store.events(charlie) == []
    with pytest.raises(AccessError):
        store.events(alice, task_id=private_task["id"])
    with pytest.raises(NotFoundError):
        store.emit(charlie, shared_task["id"], "forged", {})
    store.update("tasks", shared_task["id"], alice, {"scope": "private"})
    assert not any(event["task_id"] == shared_task["id"] for event in store.events(bob))
    with pytest.raises(AccessError):
        store.emit(bob, shared_task["id"], "forged", {})


def test_event_pagination_and_delete_audit(store, people):
    alice = people[0]
    task = store.create("tasks", {}, alice)
    for value in range(5):
        store.emit(alice, task["id"], "tick", {"value": value})
    first = store.events(alice, limit=2)
    second = store.events(alice, after=first[-1]["id"], limit=2)
    assert [event["id"] for event in first + second] == sorted({event["id"] for event in first + second})
    assert len(first + second) == 4
    store.delete("tasks", task["id"], alice)
    assert store.events(alice)[-1]["payload"]["operation"] == "deleted"


def test_task_privacy_applies_to_child_documents_and_survives_deletion(store, people):
    alice, bob, _ = people
    task = store.create("tasks", {}, alice, scope="team")
    artifact = store.create("artifacts", {"secret": "Result"}, alice, scope="team", task_id=task["id"])
    store.emit(alice, task["id"], "result", {"secret": "Result"})
    assert store.get("artifacts", artifact["id"], bob)["secret"] == "Result"
    store.update("tasks", task["id"], alice, {"scope": "private"})
    assert store.list("artifacts", bob) == []
    with pytest.raises(AccessError):
        store.get("artifacts", artifact["id"], bob)
    store.delete("tasks", task["id"], alice)
    assert store.events(bob) == []
    assert store.list("artifacts", bob) == []
    assert store.get("artifacts", artifact["id"], alice)["secret"] == "Result"


def test_deleted_private_child_event_does_not_become_visible_to_task_team(store, people):
    alice, bob, _ = people
    task = store.create("tasks", {}, alice, scope="team")
    artifact = store.create("artifacts", {}, alice, task_id=task["id"])
    store.delete("artifacts", artifact["id"], alice)
    store.delete("tasks", task["id"], alice)
    assert not any(record["payload"].get("id") == artifact["id"] for record in store.events(bob))


def test_sharing_task_does_not_publish_historical_private_events(store, people):
    alice, bob, _ = people
    task = store.create("tasks", {}, alice)
    private_event = store.emit(alice, task["id"], "private.result", {"secret": "Private reasoning"})
    historical_ids = {record["id"] for record in store.events(alice, task_id=task["id"])}
    store.update("tasks", task["id"], alice, {"scope": "team"})
    public_event = store.emit(alice, task["id"], "team.result", {"summary": "Shared result"})
    for visible in (store.events(bob), store.events(bob, task_id=task["id"])):
        assert historical_ids.isdisjoint(record["id"] for record in visible)
        assert public_event in visible
    assert private_event in store.events(alice, task_id=task["id"])
    store.delete("tasks", task["id"], alice)
    assert historical_ids.isdisjoint(record["id"] for record in store.events(bob))


def test_sharing_child_document_does_not_publish_its_historical_private_events(store, people):
    alice, bob, _ = people
    task = store.create("tasks", {}, alice, scope="team")
    artifact = store.create("artifacts", {"summary": "Initial private work"}, alice, task_id=task["id"])
    store.update("artifacts", artifact["id"], alice, {"summary": "Private revision"})
    historical_ids = {
        record["id"] for record in store.events(alice) if record["payload"].get("id") == artifact["id"]
    }
    store.update("artifacts", artifact["id"], alice, {"scope": "team"})
    assert store.get("artifacts", artifact["id"], bob)["scope"] == "team"
    for visible in (store.events(bob), store.events(bob, task_id=task["id"])):
        assert historical_ids.isdisjoint(record["id"] for record in visible)
        assert any(record["payload"].get("id") == artifact["id"] for record in visible)
    store.delete("artifacts", artifact["id"], alice)
    store.delete("tasks", task["id"], alice)
    assert historical_ids.isdisjoint(record["id"] for record in store.events(bob))


def test_sharing_parent_does_not_publish_historical_team_child_events(store, people):
    alice, bob, _ = people
    task = store.create("tasks", {}, alice)
    artifact = store.create(
        "artifacts", {"summary": "Private task work"}, alice, scope="team", task_id=task["id"]
    )
    historical = [record for record in store.events(alice) if record["payload"].get("id") == artifact["id"]]
    assert historical
    store.update("tasks", task["id"], alice, {"scope": "team"})
    visible = store.events(bob, task_id=task["id"])
    assert {record["id"] for record in historical}.isdisjoint(record["id"] for record in visible)
    assert all(record["scope"] == "private" for record in historical)
    assert store.get("artifacts", artifact["id"], bob)["scope"] == "team"


def test_event_upgrade_adds_snapshots_and_keeps_legacy_task_events_private(store, people):
    alice, bob, _ = people
    task = store.create("tasks", {}, alice, scope="team")
    with sqlite3.connect(store.db_path) as connection:
        connection.execute("DROP TABLE events")
        connection.execute("""CREATE TABLE events (
            id INTEGER PRIMARY KEY AUTOINCREMENT, tenant_id TEXT NOT NULL, owner_id TEXT NOT NULL,
            scope TEXT NOT NULL, task_id TEXT, event_type TEXT NOT NULL, payload TEXT NOT NULL,
            created_at TEXT NOT NULL, source_kind TEXT, source_id TEXT)""")
        connection.execute(
            """INSERT INTO events
            (tenant_id,owner_id,scope,task_id,event_type,payload,created_at)
            VALUES(?,?,?,?,?,?,?)""",
            (
                alice.tenant_id,
                alice.user_id,
                "team",
                task["id"],
                "legacy.secret",
                '{"secret":"unproven historical visibility"}',
                task["created_at"],
            ),
        )
    upgraded = Store(store.data_dir)
    assert upgraded.events(bob) == []
    legacy = upgraded.events(alice)
    assert len(legacy) == 1
    assert legacy[0]["scope"] == "private"
    with upgraded._connect() as connection:
        snapshot = connection.execute("SELECT task_scope,task_owner_id FROM events").fetchone()
    assert tuple(snapshot) == ("private", alice.user_id)
    shared = upgraded.emit(alice, task["id"], "new.shared", {"summary": "Public now"})
    assert upgraded.events(bob) == [shared]
    # Repeated upgrades must preserve the captured visibility of new events.
    assert Store(store.data_dir).events(bob) == [shared]


@pytest.mark.parametrize(("saved_owner", "saved_scope"), [(None, None), ("alice", None), (None, "team")])
def test_event_upgrade_restricts_existing_null_or_partial_snapshots(store, people, saved_owner, saved_scope):
    alice, bob, _ = people
    task = store.create("tasks", {}, alice, scope="team")
    event = store.emit(alice, task["id"], "legacy.secret", {})
    with sqlite3.connect(store.db_path) as connection:
        connection.execute(
            "UPDATE events SET task_owner_id=?,task_scope=? WHERE id=?",
            (saved_owner, saved_scope, event["id"]),
        )
    upgraded = Store(store.data_dir)
    assert event["id"] not in {record["id"] for record in upgraded.events(bob)}
    owner_event = next(record for record in upgraded.events(alice) if record["id"] == event["id"])
    assert owner_event["scope"] == "private"


@pytest.mark.parametrize("deleted_nested", [False, True])
def test_legacy_nested_complete_event_snapshots_are_migrated_only_once(store, people, deleted_nested):
    alice, bob, _ = people
    ancestor = store.create("tasks", {}, alice)
    nested = store.create("tasks", {}, alice, scope="team")
    artifact = store.create("artifacts", {}, alice, scope="team", task_id=nested["id"])
    old_event = store.emit(alice, nested["id"], "legacy.secret", {"secret": "Old ancestor privacy unknown"})
    historical_ids = {record["id"] for record in store.events(alice, task_id=nested["id"])}
    with sqlite3.connect(store.db_path) as connection:
        connection.execute(
            "UPDATE documents SET task_id=? WHERE kind='tasks' AND id=?", (ancestor["id"], nested["id"])
        )
        # Represent a pre-upgrade database with complete but insufficient immediate-task ACLs.
        connection.execute("DROP TABLE IF EXISTS schema_migrations")
        assert connection.execute(
            "SELECT scope,task_scope FROM events WHERE id=?", (old_event["id"],)
        ).fetchone() == ("team", "team")
    if deleted_nested:
        store.delete("tasks", nested["id"], alice)
    upgraded = Store(store.data_dir)
    upgraded.update("tasks", ancestor["id"], alice, {"scope": "team"})
    assert historical_ids.isdisjoint(record["id"] for record in upgraded.events(bob))
    assert any(record["id"] == old_event["id"] for record in upgraded.events(alice))
    updated = upgraded.update("artifacts", artifact["id"], alice, {"summary": "Shared after upgrade"})
    shared_event = next(
        record
        for record in upgraded.events(bob)
        if record["payload"].get("id") == artifact["id"]
        and record["payload"].get("version") == updated["version"]
    )
    reopened = Store(store.data_dir)
    assert shared_event in reopened.events(bob)
    with reopened._connect() as connection:
        assert (
            connection.execute(
                "SELECT COUNT(*) FROM schema_migrations WHERE version=?", ("legacy_nested_event_acl_v1",)
            ).fetchone()[0]
            == 1
        )


def test_legacy_tombstone_without_parent_information_is_private_after_upgrade(store, people):
    alice, bob, _ = people
    ancestor = store.create("tasks", {}, alice)
    nested = store.create("tasks", {}, alice, scope="team")
    artifact = store.create("artifacts", {}, alice, scope="team", task_id=nested["id"])
    old_event = store.emit(alice, nested["id"], "legacy.secret", {"secret": "Unknown ancestry"})
    with sqlite3.connect(store.db_path) as connection:
        # The old schema lost task_id when a nested task was deleted.
        connection.execute("DROP TABLE document_tombstones")
        connection.execute("""CREATE TABLE document_tombstones (
            kind TEXT NOT NULL, id TEXT NOT NULL, tenant_id TEXT NOT NULL,
            owner_id TEXT NOT NULL, scope TEXT NOT NULL, PRIMARY KEY(kind,id))""")
        connection.execute(
            """INSERT INTO document_tombstones(kind,id,tenant_id,owner_id,scope)
            VALUES('tasks',?,?,?,'team')""",
            (nested["id"], alice.tenant_id, alice.user_id),
        )
        connection.execute("DELETE FROM documents WHERE kind='tasks' AND id=?", (nested["id"],))
        connection.execute("DROP TABLE IF EXISTS schema_migrations")
    upgraded = Store(store.data_dir)
    upgraded.update("tasks", ancestor["id"], alice, {"scope": "team"})
    assert upgraded.list("artifacts", bob) == []
    with pytest.raises(AccessError):
        upgraded.get("artifacts", artifact["id"], bob)
    assert old_event["id"] not in {record["id"] for record in upgraded.events(bob)}
    assert upgraded.get("artifacts", artifact["id"], alice)["id"] == artifact["id"]
    with upgraded._connect() as connection:
        assert (
            connection.execute(
                "SELECT scope,task_id FROM document_tombstones WHERE id=?", (nested["id"],)
            ).fetchone()["scope"]
            == "private"
        )
        snapshot = connection.execute(
            "SELECT scope,task_scope,task_owner_id FROM events WHERE id=?", (old_event["id"],)
        ).fetchone()
        assert tuple(snapshot) == ("private", "private", alice.user_id)
    # Modern team deletions must keep their captured team audience after later starts.
    modern = upgraded.create("tasks", {}, alice, scope="team")
    modern_artifact = upgraded.create("artifacts", {}, alice, scope="team", task_id=modern["id"])
    modern_event = upgraded.emit(alice, modern["id"], "modern.shared", {})
    upgraded.delete("tasks", modern["id"], alice)
    reopened = Store(store.data_dir)
    assert reopened.get("artifacts", modern_artifact["id"], bob)["scope"] == "team"
    assert modern_event in reopened.events(bob)
    with reopened._connect() as connection:
        assert (
            connection.execute(
                "SELECT COUNT(*) FROM schema_migrations WHERE version=?", ("legacy_tombstone_acl_v1",)
            ).fetchone()[0]
            == 1
        )


@pytest.mark.parametrize("task_id", ["", "parent"])
def test_tasks_reject_task_id_metadata_in_favor_of_explicit_parent_id(store, people, task_id):
    alice = people[0]
    with pytest.raises(ValueError, match="parent_id"):
        store.create("tasks", {}, alice, task_id=task_id)
    assert store.list("tasks", alice) == []
    assert store.events(alice) == []


def test_legacy_nested_task_ancestor_privacy_applies_to_artifacts_and_events(store, people):
    alice, bob, _ = people
    ancestor = store.create("tasks", {}, alice)
    nested = store.create("tasks", {}, alice, scope="team")
    artifact = store.create(
        "artifacts", {"secret": "Child result"}, alice, scope="team", task_id=nested["id"]
    )
    store.emit(alice, nested["id"], "nested.result", {"secret": "Child result"})
    with sqlite3.connect(store.db_path) as connection:
        connection.execute(
            "UPDATE documents SET task_id=? WHERE kind='tasks' AND id=?", (ancestor["id"], nested["id"])
        )
    assert store.list("tasks", bob) == []
    assert store.list("artifacts", bob) == []
    assert store.events(bob) == []
    with pytest.raises(AccessError):
        store.get("artifacts", artifact["id"], bob)
    with pytest.raises(AccessError):
        store.emit(bob, nested["id"], "forged", {})
    private_event = store.emit(alice, nested["id"], "nested.private", {"secret": "Ancestor private"})
    new_artifact = store.create("artifacts", {}, alice, scope="team", task_id=nested["id"])
    new_artifact_events = {
        record["id"] for record in store.events(alice) if record["payload"].get("id") == new_artifact["id"]
    }
    assert private_event["scope"] == "private"
    store.update("tasks", ancestor["id"], alice, {"scope": "team"})
    visible = store.events(bob)
    assert private_event["id"] not in {record["id"] for record in visible}
    assert new_artifact_events.isdisjoint(record["id"] for record in visible)


def test_legacy_nested_task_tombstone_preserves_private_ancestor(store, people):
    alice, bob, _ = people
    ancestor = store.create("tasks", {}, alice)
    nested = store.create("tasks", {}, alice, scope="team")
    artifact = store.create("artifacts", {}, alice, scope="team", task_id=nested["id"])
    with sqlite3.connect(store.db_path) as connection:
        connection.execute(
            "UPDATE documents SET task_id=? WHERE kind='tasks' AND id=?", (ancestor["id"], nested["id"])
        )
    store.delete("tasks", nested["id"], alice)
    assert store.list("artifacts", bob) == []
    assert store.events(bob) == []
    assert store.get("artifacts", artifact["id"], alice)["id"] == artifact["id"]


def test_legacy_task_metadata_cycles_are_denied_without_recursion_error(store, people):
    alice = people[0]
    task = store.create("tasks", {}, alice, scope="team")
    with sqlite3.connect(store.db_path) as connection:
        connection.execute(
            "UPDATE documents SET task_id=? WHERE kind='tasks' AND id=?", (task["id"], task["id"])
        )
    with pytest.raises(AccessError):
        store.get("tasks", task["id"], alice)
    assert store.list("tasks", alice) == []
    assert store.events(alice) == []


def test_auth_registration_login_sessions_and_revocation(store):
    auth = Auth(store)
    alice, token = auth.register("Alice@Example.com", "correct horse battery", "Alice")
    assert alice.email == "alice@example.com"
    assert alice.role == "admin"
    assert auth.authenticate(token) == alice
    assert Store(store.data_dir).principal(alice.user_id) == alice
    with pytest.raises(ConflictError):
        auth.register(" alice@example.com ", "another password", "Duplicate")
    with pytest.raises(AccessError):
        auth.login("alice@example.com", "incorrect")
    with pytest.raises(AccessError):
        auth.login("unknown@example.com", "incorrect")
    logged_in, second_token = auth.login("ALICE@example.com", "correct horse battery")
    assert logged_in == alice
    auth.logout(token)
    auth.logout(token)
    with pytest.raises(AccessError):
        auth.authenticate(token)
    assert auth.authenticate(second_token) == alice
    with store._connect() as connection:
        rows = connection.execute("SELECT password_hash,salt FROM users").fetchall()
        stored_sessions = connection.execute("SELECT token_hash FROM sessions").fetchall()
    assert rows[0]["password_hash"] != "correct horse battery"
    assert len(rows[0]["salt"]) == 32
    assert stored_sessions[0]["token_hash"] != second_token


def test_invite_one_use_join_and_removed_member_sessions_revoked(store):
    auth = Auth(store)
    alice, _ = auth.register("alice@example.com", "correct password", "Alice")
    invitation = auth.invite(alice)
    bob, token = auth.register("bob@example.com", "correct password", "Bob", invite_token=invitation)
    assert bob.tenant_id == alice.tenant_id
    assert bob.role == "member"
    assert len(auth.members(bob)) == 2
    assert all("password_hash" not in member for member in auth.members(bob))
    with pytest.raises(AccessError):
        auth.register("charlie@example.com", "correct password", "Charlie", invite_token=invitation)
    with pytest.raises(AccessError):
        auth.invite(bob)
    with pytest.raises(AccessError):
        auth.remove_member(bob, alice.user_id)
    with pytest.raises(AccessError):
        auth.remove_member(alice, alice.user_id)
    auth.remove_member(alice, bob.user_id)
    with pytest.raises(AccessError):
        auth.authenticate(token)
    with pytest.raises(AccessError):
        auth.login("bob@example.com", "correct password")
    with pytest.raises(AccessError):
        auth.members(bob)
    with pytest.raises(NotFoundError):
        store.principal(bob.user_id)


def test_independent_registration_uses_distinct_tenant_and_admin_operations_are_scoped(store):
    auth = Auth(store)
    alice, _ = auth.register("alice@example.com", "correct password", "Alice")
    other, _ = auth.register("other@example.com", "correct password", "Other")
    assert alice.tenant_id != other.tenant_id
    assert auth.members(alice) == [{**alice.as_dict(), "enabled": True, "status_version": 0}]
    with pytest.raises(NotFoundError):
        auth.remove_member(alice, other.user_id)
    forged = Principal(alice.user_id, other.tenant_id, alice.name, alice.email, "admin")
    with pytest.raises(AccessError):
        auth.invite(forged)


def test_expired_sessions_and_invitations_rejected(store, monkeypatch):
    auth = Auth(store)
    monkeypatch.setattr(auth, "SESSION_TTL", -1)
    alice, token = auth.register("alice@example.com", "correct password", "Alice")
    with pytest.raises(AccessError):
        auth.authenticate(token)
    monkeypatch.setattr(auth, "INVITE_TTL", -1)
    invitation = auth.invite(alice)
    with pytest.raises(AccessError):
        auth.register("bob@example.com", "correct password", "Bob", invite_token=invitation)


def test_simultaneous_invite_consumption_has_one_winner(store):
    auth = Auth(store)
    alice, _ = auth.register("alice@example.com", "correct password", "Alice")
    invitation = auth.invite(alice)

    def join(index):
        try:
            return Auth(Store(store.data_dir)).register(
                f"user{index}@example.com", "correct password", f"User {index}", invite_token=invitation
            )[0]
        except AccessError:
            return None

    with ThreadPoolExecutor(max_workers=4) as executor:
        assert len([value for value in executor.map(join, range(4)) if value]) == 1
    assert len(auth.members(alice)) == 2


def test_vault_round_trip_persistence_and_wrong_key(tmp_path):
    vault = SecretVault(tmp_path / "one")
    ciphertext = vault.seal("secret-中文")
    assert "secret" not in ciphertext
    assert SecretVault(tmp_path / "one").open(ciphertext) == "secret-中文"
    assert vault.open(vault.seal("")) == ""
    with pytest.raises(AccessError):
        SecretVault(tmp_path / "two").open(ciphertext)
    with pytest.raises(AccessError):
        vault.open("tampered")


def test_budget_reservation_and_settlement_are_atomic_and_idempotent(store, people):
    alice = people[0]
    root = store.create("tasks", {"token_budget": 100}, alice)
    grant = store.create("grants", {"daily_tokens": 90}, alice)
    reservation = store.reserve_budget(alice, root["id"], grant["id"], "one", 60, time.time() + 100)
    assert reservation["status"] == "reserved"
    assert store.reserve_budget(alice, root["id"], grant["id"], "one", 60, time.time() + 100) == reservation
    with pytest.raises(ConflictError):
        store.reserve_budget(alice, root["id"], grant["id"], "two", 35, time.time() + 100)
    assert store.get("tasks", root["id"], alice)["tokens_reserved"] == 60
    assert len(store.list("reservations", alice)) == 1
    settled = store.settle_budget(alice, "one", 30)
    assert settled["actual_tokens"] == 30
    assert store.settle_budget(alice, "one", 90) == settled
    assert store.get("tasks", root["id"], alice)["tokens_used"] == 30
    assert store.get("tasks", root["id"], alice)["tokens_reserved"] == 0
    assert store.get("grants", grant["id"], alice)["daily_used"] == 30
    assert store.get("grants", grant["id"], alice)["daily_reserved"] == 0


def test_budget_competing_roots_share_atomic_daily_grant_limit(store, people):
    alice = people[0]
    roots = [store.create("tasks", {"token_budget": 100}, alice) for _ in range(8)]
    grant = store.create("grants", {"daily_tokens": 100}, alice)
    barrier = threading.Barrier(8)

    def reserve(index):
        other = Store(store.data_dir)
        barrier.wait()
        try:
            other.reserve_budget(alice, roots[index]["id"], grant["id"], str(index), 30, time.time() + 100)
            return True
        except ConflictError:
            return False

    with ThreadPoolExecutor(max_workers=8) as executor:
        assert sum(executor.map(reserve, range(8))) == 3
    assert store.get("grants", grant["id"], alice)["daily_reserved"] == 90
    assert sum(task.get("tokens_reserved", 0) for task in store.list("tasks", alice)) == 90


def test_root_step_budget_bounds_zero_token_calls_and_replay(store, people):
    alice = people[0]
    root = store.create("tasks", {"token_budget": 100, "max_steps": 2}, alice)
    for key in ("first", "second"):
        reservation = store.reserve_budget(alice, root["id"], None, key, 0, time.time() + 100)
        assert store.reserve_budget(alice, root["id"], None, key, 0, time.time() + 100) == reservation
        store.settle_budget(alice, key, 0)
    with pytest.raises(ConflictError, match="step budget"):
        store.reserve_budget(alice, root["id"], None, "third", 0, time.time() + 100)
    final = store.get("tasks", root["id"], alice)
    assert final["total_steps_used"] == 2 and final["tokens_used"] == 0


def test_budget_expiry_conservative_recovery_and_day_rollover(store, people):
    alice = people[0]
    root = store.create("tasks", {"token_budget": 500}, alice)
    grant = store.create("grants", {"daily_tokens": 100}, alice)
    store.reserve_budget(alice, root["id"], grant["id"], "old", 60, time.time() - 10)
    assert store.settle_budget(alice, "old", 10)["actual_tokens"] == 60
    store.reserve_budget(alice, root["id"], grant["id"], "yesterday", 30, time.time() + 100)
    store.update(
        "grants", grant["id"], alice, {"daily_day": "2000-01-01", "daily_used": 99, "daily_reserved": 30}
    )
    store.reserve_budget(alice, root["id"], grant["id"], "today", 80, time.time() + 100)
    # Mark the earlier reservation as belonging to the preceding day.
    store.update("reservations", "yesterday", alice, {"budget_day": "2000-01-01"})
    store.settle_budget(alice, "yesterday", 20)
    current = store.get("grants", grant["id"], alice)
    assert current["daily_reserved"] == 80
    assert current["daily_used"] == 0
    assert current["daily_day"] == datetime.now(UTC).date().isoformat()


def test_team_member_can_consume_shared_grant_without_edit_permission(store, people):
    alice, bob, _ = people
    grant = store.create("grants", {"daily_tokens": 100}, alice, scope="team")
    root = store.create("tasks", {"token_budget": 100}, bob)
    store.reserve_budget(bob, root["id"], grant["id"], "member", 40, time.time() + 100)
    store.settle_budget(bob, "member", 20)
    assert store.get("grants", grant["id"], alice)["daily_used"] == 20
    with pytest.raises(AccessError):
        store.update("grants", grant["id"], bob, {"daily_tokens": 1000})


def test_budget_requires_visible_root_and_grant_and_rejects_negative_usage(store, people):
    alice, bob, charlie = people
    root = store.create("tasks", {"token_budget": 100}, bob)
    grant = store.create("grants", {"daily_tokens": 100}, alice)
    with pytest.raises(AccessError):
        store.reserve_budget(bob, root["id"], grant["id"], "private-grant", 10, time.time() + 100)
    with pytest.raises(NotFoundError):
        store.reserve_budget(charlie, root["id"], None, "foreign", 10, time.time() + 100)
    with pytest.raises(ValueError):
        store.reserve_budget(bob, root["id"], None, "negative", -1, time.time() + 100)
    assert store.get("tasks", root["id"], bob).get("tokens_reserved", 0) == 0


def test_budget_owner_can_settle_after_parent_root_is_made_private(store, people):
    alice, bob, charlie = people
    bob_admin = Principal(bob.user_id, bob.tenant_id, bob.name, bob.email, "admin")
    root = store.create("tasks", {"token_budget": 100}, alice, scope="team")
    grant = store.create("grants", {"daily_tokens": 100}, alice, scope="team")
    store.reserve_budget(bob_admin, root["id"], grant["id"], "narrowed", 40, time.time() + 100)
    store.update("tasks", root["id"], alice, {"scope": "private"})
    with pytest.raises(AccessError):
        store.get("reservations", "narrowed", bob_admin)
    with pytest.raises(AccessError):
        store.settle_budget(alice, "narrowed", 90)
    with pytest.raises(NotFoundError):
        store.settle_budget(charlie, "narrowed", 90)
    settled = store.settle_budget(bob_admin, "narrowed", 20)
    assert settled["status"] == "settled"
    assert store.settle_budget(bob_admin, "narrowed", 90) == settled
    assert store.get("tasks", root["id"], alice)["tokens_reserved"] == 0
    assert store.get("tasks", root["id"], alice)["tokens_used"] == 20
    assert store.get("grants", grant["id"], alice)["daily_reserved"] == 0
    assert store.get("grants", grant["id"], alice)["daily_used"] == 20
