import os

import pytest

from hive.auth import Auth, SecretVault
from hive.store import Store


@pytest.fixture(autouse=True)
def isolated_deployment_settings(monkeypatch):
    """Never inherit a service deployment when running the public test suite."""
    for name in tuple(os.environ):
        if name.upper().startswith("HIVE_") and name.upper() not in {
            "HIVE_TEST_DATABASE_URL", "HIVE_TEST_CODING_DOCKER",
        }:
            monkeypatch.delenv(name, raising=False)


@pytest.fixture
def environment(tmp_path):
    store = Store(tmp_path)
    auth = Auth(store)
    user, _ = auth.register("owner@example.com", "correct horse battery", "Owner")
    vault = SecretVault(tmp_path)
    grant = store.create(
        "grants",
        {
            "name": "Test authorization",
            "tools": ["*"],
            "domains": ["example.com"],
            "daily_tokens": 1000000,
            "revoked": False,
        },
        user,
    )
    provider = store.create(
        "providers",
        {
            "name": "Test model",
            "model": "test",
            "api_key": vault.seal(""),
            "base_url": "http://127.0.0.1:1",
            "max_output_tokens": 1024,
        },
        user,
    )
    return store, user, vault, grant, provider


@pytest.fixture(scope="session")
def test_database_url(tmp_path_factory):
    """Use a disposable, session-scoped database server or an explicit test URL."""
    explicit = os.environ.get("HIVE_TEST_DATABASE_URL")
    if explicit:
        yield explicit
        return
    pgserver = pytest.importorskip("pgserver", reason="Provide HIVE_TEST_DATABASE_URL or install pgserver")
    server = pgserver.get_server(tmp_path_factory.mktemp("hive_pg") / "data", cleanup_mode="stop")
    try:
        yield server.get_uri()
    finally:
        server.cleanup()


@pytest.fixture(params=["sqlite", "postgres"])
def local_backend(request, tmp_path):
    if request.param == "postgres":
        return request.getfixturevalue("pg_store")
    return Store(tmp_path)
