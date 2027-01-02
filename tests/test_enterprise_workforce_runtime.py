"""Standalone Worker/API share the privacy service without creating HR facts."""
from fastapi import FastAPI
from fastapi.testclient import TestClient
from test_enterprise_decimal import decimal_case as decimal_fixture
from test_enterprise_decimal import decimal_pg_url as postgres_fixture

from hive.enterprise.workforce_api import install_workforce_routes
from hive.provider import ModelProvider
from hive.runtime import Runtime
from hive.auth import SecretVault
from scripts.check_release_compatibility import WORKFORCE_PRIVACY_TABLES

decimal_case = decimal_fixture
decimal_pg_url = postgres_fixture


def rows(store):
    with store._read_snapshot() as connection:
        return {name: [dict(row) for row in connection.execute("SELECT * FROM " + name + " ORDER BY id")]
                for name in ("documents", "events", "users")}


def test_standalone_runtime_initializes_only_empty_workforce_tables_and_api_reuses_it(
    decimal_case, tmp_path, monkeypatch,
):
    store, owner, _ = decimal_case
    attempts = []

    async def blocked(*args, **kwargs):
        attempts.append(True)
        raise AssertionError("Model calls are not authorized by an initialization test")

    monkeypatch.setattr(ModelProvider, "request", blocked)
    before = rows(store)
    runtime = Runtime(store, SecretVault(tmp_path), tmp_path)
    service = runtime.enterprise_workforce_privacy
    assert service.store is store
    assert runtime.loop_task is runtime.enterprise_loop_task is runtime.knowledge_loop_task is None
    assert rows(store) == before
    with store._read_snapshot() as connection:
        assert {name: connection.execute("SELECT COUNT(*) AS n FROM " + name).fetchone()["n"]
                for name in WORKFORCE_PRIVACY_TABLES} == {name: 0 for name in WORKFORCE_PRIVACY_TABLES}
    app = FastAPI()
    installed = install_workforce_routes(app, store, runtime, lambda: owner)
    assert installed is service is app.state.enterprise_workforce_privacy
    with TestClient(app) as client:
        response = client.get("/api/enterprise/workforce/bootstrap")
        assert response.status_code == 200
        assert response.json()["identity"]["user_id"] == owner.user_id
    assert rows(store) == before
    with store._read_snapshot() as connection:
        assert all(connection.execute("SELECT COUNT(*) AS n FROM " + name).fetchone()["n"] == 0
                   for name in WORKFORCE_PRIVACY_TABLES)
    assert attempts == []
