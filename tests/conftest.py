import pytest

from hive.auth import Auth, SecretVault
from hive.store import Store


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
