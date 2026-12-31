"""Real PostgreSQL volume rotation and fencing; no external connections."""
from contextlib import closing
import shutil

import pytest

from hive.cluster import ClusterError
from hive.postgres import open_store
from hive.store import ConflictError
from hive.volume_fence import StorageDiverged, VolumeFence
from test_cluster_membership import configure
from test_postgres import pg_store as pg_store_fixture

pg_store = pg_store_fixture


def first(pg_store, monkeypatch, root):
    configure(monkeypatch, "volume1", True)
    monkeypatch.setattr("hive.cluster.RENEW_EVERY", 60)
    return open_store(root, pg_store.database_url)


def advance(store):
    with store.pool.connection() as raw, raw.transaction():
        return store.cluster.volume.renew(raw, 0)


def test_rewind_during_transaction_fences_only_stale_writer(pg_store, tmp_path, monkeypatch):
    root, copy = tmp_path / "share", tmp_path / "point-in-time"
    with closing(first(pg_store, monkeypatch, root)) as store:
        shutil.copytree(root, copy)
        epoch = store.cluster.status()["storage_epoch"]
        with pytest.raises(ConflictError, match="checkpoint"), store._transaction() as c:
            c.execute("INSERT INTO schema_migrations(version) VALUES(?)", ("must-rollback",))
            assert advance(store) == epoch + 1
            # Same vault, membership files, phase 1 proof and healthy DB
            # lease, but the mount silently reverted before commit.
            store.cluster.volume = VolumeFence(copy)
        assert store.cluster.fenced.is_set()
        with store.pool.connection() as raw:
            assert not raw.execute("SELECT 1 FROM schema_migrations WHERE version='must-rollback'").fetchone()
        with pytest.raises(ConflictError), store._transaction():
            pass
    configure(monkeypatch, "volume2")
    with pytest.raises(ClusterError, match="checkpoint"):
        open_store(copy, pg_store.database_url)
    with closing(open_store(root, pg_store.database_url)) as other:
        assert other.cluster.status()["storage_epoch"] == epoch + 1
        with other._transaction() as c:
            c.execute("INSERT INTO schema_migrations(version) VALUES(?)", ("healthy",))


def test_second_mount_failure_and_interrupted_rotation_are_recoverable(pg_store, tmp_path, monkeypatch):
    with closing(first(pg_store, monkeypatch, tmp_path / "both")) as store:
        fence = store.cluster.volume
        epoch = store.cluster.status()["storage_epoch"]
        write = fence._store
        def broken(directory, slot, data):
            if directory == fence.directories[1]:
                raise OSError("private mount detail")
            write(directory, slot, data)
        with monkeypatch.context() as patch:
            patch.setattr(fence, "_store", broken)
            with pytest.raises(StorageDiverged) as error:
                advance(store)
            assert "private mount" not in str(error.value)
        assert store.cluster.status()["storage_epoch"] == epoch
        with pytest.raises(RuntimeError, match="interrupt"), store.pool.connection() as raw, raw.transaction():
            assert fence.renew(raw, 0) == epoch+1
            raise RuntimeError("interrupt")
        assert store.cluster.status()["storage_epoch"] == epoch
        for step in range(1, 6):
            assert advance(store) == epoch + step
        assert store.cluster.status()["storage_epoch"] == epoch + 5
        for folder in fence.directories:
            assert {f.name for f in folder.iterdir()} == {"0", "1"}


def test_stale_receipts_heartbeat_and_missing_checkpoint_fail_closed(pg_store, tmp_path, monkeypatch):
    root = tmp_path / "data"
    with closing(first(pg_store, monkeypatch, root)) as store:
        fence = store.cluster.volume
        epoch = store.cluster.status()["storage_epoch"]
        path = fence.directories[1] / str(epoch % 2)
        content = path.read_bytes()
        path.write_bytes(b"x"*32)
        with pytest.raises(ClusterError, match="checkpoint"):
            store.cluster.renew()
        assert store.cluster.fenced.is_set()
        path.write_bytes(content)
        with pytest.raises(ConflictError), store._transaction():
            pass
    with pg_store.pool.connection() as raw:
        raw.execute("DELETE FROM hive_storage_checkpoint")
    with pytest.raises(ClusterError, match="checkpoint missing"):
        open_store(root, pg_store.database_url)
    with pg_store.pool.connection() as raw:
        raw.execute("UPDATE hive_deployment SET release_sha='old-v1'")
    monkeypatch.setenv("HIVE_CLUSTER_UPGRADE", "old-v1")
    with pytest.raises(ClusterError, match="checkpoint missing"):
        open_store(root, pg_store.database_url)
