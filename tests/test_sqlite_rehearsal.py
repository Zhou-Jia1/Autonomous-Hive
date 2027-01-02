"""An upgrade may add tables; its rehearsal may not change the live store."""
from contextlib import closing
import sqlite3

import pytest

from hive.store import Store
from hive.platform_v1.api import PlatformServices
from scripts.verify_sqlite_upgrade import verify, tables, fingerprints


def snapshot(path):
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
        return fingerprints(db, tables(db))


def test_store_only_then_platform_and_repeat(tmp_path):
    store = Store(tmp_path)
    state = snapshot(store.db_path)
    result = verify(store.db_path, tmp_path)
    assert result["ok"] and "platform_documents" in result["added_tables"]
    assert result["second_start_identical"] and result["preserved"]
    assert state == snapshot(store.db_path)
    PlatformServices(store)
    current = snapshot(store.db_path)
    assert verify(store.db_path, tmp_path)["added_tables"] == []
    assert current == snapshot(store.db_path)


def test_invalid_missing_and_over_budget_never_write(tmp_path):
    with pytest.raises(FileNotFoundError):
        verify(tmp_path / "missing.sqlite", tmp_path)
    assert not (tmp_path / "missing.sqlite").exists()
    path = tmp_path / "other.db"
    with closing(sqlite3.connect(path)) as db:
        db.execute("CREATE TABLE unknown (id integer primary key, val blob)")
        db.execute("INSERT INTO unknown VALUES(1,zeroblob(1123456))")
        db.commit()
    state = snapshot(path)
    with pytest.raises(ValueError, match="existing Hive"):
        verify(path, tmp_path)
    with pytest.raises(RuntimeError, match="budget"):
        verify(path, tmp_path, budget=1)
    assert snapshot(path) == state


def test_detects_mutation_of_existing_document(tmp_path, monkeypatch):
    store = Store(tmp_path)
    PlatformServices(store)
    current = snapshot(store.db_path)
    prepare = PlatformServices.__init__

    def mutate(self, target):
        prepare(self, target)
        with target._transaction() as c:
            c.execute("UPDATE platform_documents SET version=version+1")

    monkeypatch.setattr(PlatformServices, "__init__", mutate)
    with pytest.raises(RuntimeError, match="Existing schema"):
        verify(store.db_path, tmp_path)
    assert snapshot(store.db_path) == current

