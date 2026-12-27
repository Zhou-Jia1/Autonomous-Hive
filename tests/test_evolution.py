import pytest

from hive.auth import Auth
from hive.memory import Memory
from hive.models import CapabilityCreate, TaskCreate
from hive.runtime import Runtime
from hive.store import Store


def test_schema_references_are_local():
    with pytest.raises(ValueError, match="local"):
        TaskCreate(title="Task", goal="Goal", output_schema={"$ref": "https://example.com/schema"})


def test_verified_repetition_promotes_experience_and_revocation_is_sticky(environment):
    store, user, vault, grant, provider = environment
    runtime = Runtime(store, vault, store.data_dir)
    for index in range(3):
        task = runtime.create_task(
            user,
            TaskCreate(
                title=f"Task {index}",
                goal="The same verified objective",
                grant_id=grant["id"],
                provider_id=provider["id"],
            ),
        )
        artifact = store.create(
            "artifacts",
            {"summary": "Reusable method", "output": {"value": 1}, "status": "verified"},
            user,
            task_id=task["id"],
        )
        card = runtime.memory.distill(user, task, artifact)
        if index == 0:
            assert card["status"] == "candidate"
        elif index == 1:
            assert card["status"] == "active"
            store.update("memories", card["id"], user, {"status": "revoked"})
        else:
            assert card["status"] == "revoked"
    with pytest.raises(ValueError, match="revoked"):
        runtime.memory.evaluate(user, card["id"], True, [artifact["id"]])


@pytest.mark.asyncio
async def test_capability_validation_ledgers_cases_and_reuses_receipts(environment, monkeypatch):
    store, user, vault, grant, provider = environment
    runtime = Runtime(store, vault, store.data_dir)
    task = runtime.create_task(
        user,
        TaskCreate(
            title="Tool validation", goal="Validate a tool", grant_id=grant["id"], provider_id=provider["id"]
        ),
    )
    proposal = CapabilityCreate(
        name="custom.double",
        description="Double the number",
        kind="python",
        configuration={"code": "print(2)"},
        test_cases=[{"input": {"n": 1}, "expected": {"n": 2}}, {"input": {"n": 3}, "expected": {"n": 6}}],
    )
    capability = store.create(
        "capabilities",
        {
            **proposal.model_dump(exclude={"scope", "kind"}),
            "executor_kind": proposal.kind,
            "status": "candidate",
        },
        user,
    )
    calls = []

    async def dispatch(principal, task, grant, name, arguments, custom, operation_key):
        calls.append(operation_key)
        return {"n": arguments["n"] * 2}

    monkeypatch.setattr(runtime.tools, "_dispatch", dispatch)
    first = await runtime.tools.evaluate(user, capability["id"], task)
    second = await runtime.tools.evaluate(user, capability["id"], task)
    assert first["status"] == second["status"] == "active"
    assert len(calls) == 2 and len(set(calls)) == 2
    assert len(store.list("operations", user, task_id=task["id"])) == 2


@pytest.mark.asyncio
async def test_concurrent_revoke_wins_over_capability_evaluation(environment, monkeypatch):
    store, user, vault, grant, provider = environment
    runtime = Runtime(store, vault, store.data_dir)
    task = runtime.create_task(
        user,
        TaskCreate(
            title="Validate", goal="Validate one capability", grant_id=grant["id"], provider_id=provider["id"]
        ),
    )
    capability = store.create(
        "capabilities",
        {
            "name": "custom.identity",
            "description": "Identity",
            "executor_kind": "python",
            "configuration": {"code": "pass"},
            "status": "candidate",
            "input_schema": {"type": "object"},
            "output_schema": {"type": "object"},
            "test_cases": [{"input": {"x": 1}, "expected": {"x": 1}}],
        },
        user,
    )

    async def execute_and_revoke(*args):
        store.update("capabilities", capability["id"], user, {"status": "revoked"})
        return {"x": 1}

    monkeypatch.setattr(runtime.tools, "_dispatch", execute_and_revoke)
    result = await runtime.tools.evaluate(user, capability["id"], task)
    assert result["status"] == "revoked"


def test_memory_index_searches_beyond_first_thousand_and_tracks_acl_and_changes(environment):
    store, user, *_ = environment
    invitation = Auth(store).invite(user)
    teammate, _ = Auth(store).register(
        "reader@example.com", "a sufficiently long password", "Reader", invite_token=invitation
    )
    outsider, _ = Auth(store).register("outside@example.com", "a sufficiently long password", "Outside")
    memory = Memory(store)
    with store._transaction() as connection:
        for index in range(1005):
            store._create(
                connection,
                "memories",
                {"problem": f"unrelated {index}", "status": "active"},
                user,
                "private",
                None,
            )
    card = store.create(
        "memories", {"problem": "数据库租约", "solution": "恢复过期租约", "status": "active"}, user
    )
    assert memory.retrieve(user, "数据库租约")[0]["id"] == card["id"]
    assert memory.retrieve(teammate, "数据库租约") == []
    assert memory.retrieve(outsider, "数据库租约") == []
    store.update("memories", card["id"], user, {"scope": "team"})
    assert memory.retrieve(teammate, "数据库租约")[0]["id"] == card["id"]
    store.update("memories", card["id"], user, {"problem": "newterm", "solution": "replacement"})
    assert memory.retrieve(teammate, "数据库租约") == []
    assert memory.retrieve(teammate, "newterm")[0]["id"] == card["id"]
    store.update("memories", card["id"], user, {"status": "revoked"})
    assert memory.retrieve(teammate, "newterm") == []
    store.delete("memories", card["id"], user)
    with store._connect() as connection:
        assert (
            connection.execute("SELECT 1 FROM memory_terms WHERE document_id=?", (card["id"],)).fetchone()
            is None
        )


def test_legacy_memory_index_backfill_is_idempotent(environment):
    store, user, *_ = environment
    card = store.create("memories", {"problem": "legacy memory", "status": "active"}, user)
    with store._transaction() as connection:
        connection.execute("DELETE FROM memory_terms")
        connection.execute("DELETE FROM schema_migrations WHERE version='lexical_memory_index_v2'")
    for _ in range(2):
        reopened = Store(store.data_dir)
        assert Memory(reopened).retrieve(user, "legacy")[0]["id"] == card["id"]


def test_memory_encoding_upgrade_rebuilds_existing_v1_terms(environment):
    store, user, *_ = environment
    term = "legacy" * 34
    card = store.create("memories", {"problem": term, "status": "active"}, user)
    with store._transaction() as connection:
        connection.execute("DELETE FROM schema_migrations WHERE version='lexical_memory_index_v2'")
        connection.execute("INSERT INTO schema_migrations(version) VALUES('lexical_memory_index_v1')")
        connection.execute("DELETE FROM memory_terms WHERE document_id=?", (card["id"],))
        connection.execute(
            "INSERT INTO memory_terms(tenant_id,document_id,term) VALUES(?,?,?)",
            (user.tenant_id, card["id"], term),
        )
    reopened = Store(store.data_dir)
    assert Memory(reopened).retrieve(user, term)[0]["id"] == card["id"]


def test_memory_ranking_batches_use_one_snapshot(environment, monkeypatch):
    store, user, *_ = environment
    auth = Auth(store)
    teammate, _ = auth.register(
        "reader@example.com", "sufficiently long password", "Reader", invite_token=auth.invite(user)
    )
    parent = store.create("tasks", {}, user)
    with store._transaction() as connection:
        for _ in range(63):
            store._create(
                connection,
                "memories",
                {"problem": "snapshot", "status": "active", "successes": 100},
                user,
                "team",
                parent["id"],
            )
    first = store.create(
        "memories", {"problem": "snapshot", "status": "active", "successes": 10}, user, scope="team"
    )
    second = store.create("memories", {"problem": "snapshot", "status": "active"}, user, scope="team")
    readable = store._parent_readable
    changed = False

    def reinforce_during_read(connection, document, principal):
        nonlocal changed
        if document["id"] == first["id"] and not changed:
            changed = True
            store.update("memories", first["id"], user, {"failures": 10000})
        return readable(connection, document, principal)

    monkeypatch.setattr(store, "_parent_readable", reinforce_during_read)
    assert [card["id"] for card in Memory(store).retrieve(teammate, "snapshot", 2)] == [
        first["id"],
        second["id"],
    ]
