"""One-host independent PostgreSQL connections. No external addresses or credentials."""
from contextlib import closing
import shutil

import pytest

from hive.auth import SecretVault
from hive.cluster import ClusterError, NAMES
from hive.postgres import open_store
from hive.store import ConflictError
from test_postgres import pg_store as pg_store_fixture

pg_store = pg_store_fixture


def configure(monkeypatch, name, bootstrap=False):
    for key in NAMES:
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("HIVE_CLUSTER_ID", "fixture")
    monkeypatch.setenv("HIVE_NODE_ID", name)
    if bootstrap:
        monkeypatch.setenv("HIVE_CLUSTER_BOOTSTRAP", "1")


def test_shared_cluster_never_falls_back_to_local_sqlite(monkeypatch, tmp_path):
    configure(monkeypatch, "local", True)
    with pytest.raises(ClusterError, match="PostgreSQL"):
        open_store(tmp_path / "standalone", None)
    assert not (tmp_path / "standalone").exists()


def test_pg_membership_storage_fence_release_and_takeover(monkeypatch, pg_store, tmp_path):
    url, root = pg_store.database_url, tmp_path / "shared"
    configure(monkeypatch, "api")
    with pytest.raises(ClusterError, match="Initialize"):
        open_store(root, url)
    assert not (root / "vault.key").exists()
    configure(monkeypatch, "api", True)
    with closing(open_store(root, url)) as first:
        with pytest.raises(ClusterError, match="share a name"):
            open_store(root, url)
        configure(monkeypatch, "second")
        missing = tmp_path / "wrong"
        with pytest.raises(ClusterError, match="is missing"):
            open_store(missing, url)
        assert not (missing / "vault.key").exists()
        copy = tmp_path / "clone"
        shutil.copytree(root, copy)
        # Even a byte-for-byte fresh copy must not pass the live reverse check.
        with monkeypatch.context() as brief:
            brief.setattr("hive.cluster.JOIN_TIMEOUT", 0.4)
            with pytest.raises(ClusterError, match="confirm access"):
                open_store(copy, url)
        assert len(first.cluster.status()["members"]) == 1
        (copy / "receipts" / ".hive-members" / first.cluster.instance).unlink()
        with pytest.raises(ClusterError, match="same workspace"):
            open_store(copy, url)
        (copy / "vault.key").unlink()
        SecretVault(copy)
        with pytest.raises(ClusterError, match="shared key"):
            open_store(copy, url)
        monkeypatch.setenv("HIVE_CLUSTER_ID", "bad")
        with pytest.raises(ClusterError, match="cluster"):
            open_store(root, url)
        for key in NAMES:
            monkeypatch.delenv(key, raising=False)
        with pytest.raises(ClusterError, match="node identity"):
            open_store(root, url)
        with pytest.raises(ConflictError, match="unregistered"), pg_store._transaction():
            pass
        configure(monkeypatch, "second")
        with monkeypatch.context() as changed:
            changed.setattr("hive.cluster.release_digest", lambda: "a" * 64)
            with pytest.raises(ClusterError, match="digests differ"):
                open_store(root, url)
            changed.setenv("HIVE_CLUSTER_UPGRADE", first.cluster.release)
            with pytest.raises(ClusterError, match="Drain"):
                open_store(root, url)
        with closing(open_store(root, url)) as old:
            old.cluster.renew()
            assert len(first.cluster.status()["members"]) == 2
            # Simulate a write spanning expiry; the final transaction fence
            # must roll back even though admission initially succeeded.
            with pytest.raises(ConflictError, match="lease"), old._transaction() as c:
                c.execute("INSERT INTO schema_migrations(version) VALUES(?)", ("old-instance",))
                with first.pool.connection() as raw:
                    raw.execute("UPDATE hive_members SET expires_at=0 WHERE node_id='second'")
            with closing(open_store(root, url)) as new:
                assert new.cluster.generation == old.cluster.generation + 1
                with pytest.raises(ConflictError), old._transaction():
                    pass
                with pytest.raises(ClusterError):
                    old.cluster.renew()
                with new._transaction() as c:
                    assert not c.execute("SELECT 1 FROM schema_migrations WHERE version='old-instance'").fetchone()
                new.record_worker("fixture", {"node_id": "second", "node_generation": new.cluster.generation})
                assert new.worker_snapshots() == [{"node_id": "second", "node_generation": new.cluster.generation}]
                old.close()
                new.cluster.renew()
                assert len(first.cluster.status()["members"]) == 2
                path = root / "receipts" / ".hive-members" / new.cluster.instance
                path.unlink()
                with pytest.raises(ClusterError):
                    new.cluster.renew()
        assert len(first.cluster.status()["members"]) == 1
        saved = first.cluster.release
    with monkeypatch.context() as changed:
        changed.setattr("hive.cluster.release_digest", lambda: "a" * 64)
        changed.setenv("HIVE_CLUSTER_UPGRADE", saved)
        with closing(open_store(root, url)) as next_version:
            assert next_version.cluster.status()["release_sha"] == "a" * 64
    assert not [p for p in (root / "workspaces" / ".hive-members").iterdir() if p.name != "anchor"]
