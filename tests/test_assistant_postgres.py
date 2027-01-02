"""Actual PostgreSQL execution of shared assistant transactions and guards."""

import time
from concurrent.futures import ThreadPoolExecutor

import pytest
from test_postgres import pg_store as _pg_store_fixture

from hive.assistant.service import AssistantService
from hive.auth import Auth, SecretVault
from hive.models import GrantCreate, ProviderCreate
from hive.runtime import Runtime
from hive.store import AccessError, ConflictError

pg_store = _pg_store_fixture


def setup_service(store, directory):
    actor, _ = Auth(store).register(
        "pg-assistant@example.test", "postgres assistant test password", "Postgres助理"
    )
    vault = SecretVault(directory)
    runtime = Runtime(store, vault, directory)
    service = AssistantService(runtime)
    grant = store.create(
        "grants", GrantCreate(name="测试授权", tools=["files.read", "files.write"]).model_dump(), actor
    )
    provider = store.create(
        "providers",
        {**ProviderCreate(name="仅本地配置", model="fixture").model_dump(), "api_key": vault.seal("fixture")},
        actor,
    )
    profile = service.create_assistant(
        actor, {"name": "PG助理", "provider_id": provider["id"], "grant_id": grant["id"]}
    )
    session = service.create_session(actor, {"assistant_id": profile["id"]})
    return service, runtime, actor, profile, session


def test_postgres_atomic_turn_race_numeric_history_and_background_tree(pg_store, tmp_path):
    service, _, actor, _, session = setup_service(pg_store, tmp_path)
    with ThreadPoolExecutor(max_workers=2) as pool:
        submissions = list(
            pool.map(
                lambda _: service.submit_turn(actor, session["id"], {"content": "并发同请求"}, "same"),
                range(2),
            )
        )
    assert submissions[0]["turn"]["id"] == submissions[1]["turn"]["id"]
    identifier = submissions[0]["turn"]["id"]

    def claim(name):
        try:
            return service.claim(actor, identifier, name)
        except ConflictError:
            return None

    with ThreadPoolExecutor(max_workers=2) as pool:
        claimed = list(pool.map(claim, ["one", "two"]))
    assert sum(c is not None for c in claimed) == 1
    turn, task = next(c for c in claimed if c)
    delegated = service.delegate(actor, turn, "后台核验")
    service.append_text(actor, turn["id"], "实际PG写入", generation=turn["generation"])
    service.finish(actor, turn["id"], "completed", generation=turn["generation"])
    detail = service.detail(actor, session["id"])
    assert {task["id"], delegated["id"]} <= {t["id"] for t in detail["tasks"]}
    assert detail["artifacts"][0]["status"] == "produced"
    assert detail["messages"][-1]["content"] == "实际PG写入"
    assert not service.events(actor, session["id"], after=detail["event_cursor"])["items"]
    assert service.history(actor, session["id"], before=2, limit=1)["items"][0]["sequence"] == 1
    with service.repo.read() as c:
        list(service.repo.scan(c, "assistant_test", actor.tenant_id))


def test_postgres_revoked_source_retirement_clears_wrapper_lease(pg_store, tmp_path):
    service, _, actor, profile, session = setup_service(pg_store, tmp_path)
    memory = service.features.create_memory(
        actor, {"assistant_id": profile["id"], "content": "PG来源", "source": {"kind": "manual"}}
    )
    submitted = service.submit_turn(actor, session["id"], {"content": "持续工作"}, "retire")
    turn, task = service.claim(actor, submitted["turn"]["id"], "pg-worker")
    service.tag_sources(actor, turn, {"memories": [memory]})
    service.features.delete_memory(actor, memory["id"], memory["version"])
    service.retire(turn, "来源已撤销")
    with pg_store._read_snapshot() as c:
        row = pg_store._document(c.execute("SELECT * FROM documents WHERE id=?", (task["id"],)).fetchone())
    assert row["status"] == "blocked" and row["lease_until"] == 0 and row["lease_epoch"] > task["lease_epoch"]
    with pytest.raises(AccessError):
        pg_store.get("tasks", task["id"], actor)


def test_postgres_assistant_only_expired_request_accounting(pg_store, tmp_path):
    from hive.assistant.worker import AssistantRunner

    service, _, actor, _, session = setup_service(pg_store, tmp_path)
    submitted = service.submit_turn(actor, session["id"], {"content": "原生队列核账"}, "ledger")
    grant_id = service.get_session(actor, session["id"])["grant_id"]
    receipt = pg_store.reserve_budget(
        actor, submitted["task_id"], grant_id, "pg-native-accounting", 125, time.time() + 100
    )
    pg_store.update(
        "reservations",
        receipt["id"],
        actor,
        {"lease_until": 0, "provider_id": "fixture", "scenario": "chat", "accounting_status": "unknown"},
    )
    runner = AssistantRunner(service)
    runner.recover_accounting()
    runner.recover_accounting()
    saved = pg_store.get("reservations", receipt["id"], actor)
    assert saved["status"] == "settled" and saved["charged_tokens"] == 125
    assert pg_store.get("tasks", submitted["task_id"], actor)["tokens_used"] == 125
