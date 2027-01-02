import json
import sqlite3

import pytest
from test_enterprise_postgres import enterprise_pg_url as postgres_url_fixture
from test_enterprise_postgres import pg_store as postgres_fixture
from test_runtime_release import source_tree

from hive.auth import Auth
from scripts.build_runtime_release import build_release
from scripts.check_release_compatibility import check_compatibility

enterprise_pg_url = postgres_url_fixture
pg_store = postgres_fixture


def releases(root):
    source_tree(root)
    old, _ = build_release(root, "old-without-identity")
    (root / "hive/runtime_contract.json").write_text(json.dumps({"capabilities": ["member-states-v1"]}), encoding="utf-8")
    current, manifest = build_release(root, "current-with-identity")
    assert manifest["capabilities"] == ["member-states-v1"]
    return old / "release.json", current / "release.json"


def users(store):
    auth = Auth(store)
    owner, _ = auth.register("release-state-owner@test.local", "release state password", "管理员")
    member, _ = auth.register("release-state-member@test.local", "release state password", "成员", invite_token=auth.invite(owner))
    return auth, owner, member


def test_old_release_cannot_reopen_disabled_accounts_and_gate_is_readonly(tmp_path):
    from hive.store import Store
    old, current = releases(tmp_path / "release-src")
    data = tmp_path / "existing-data"
    store = Store(data)
    auth, owner, member = users(store)
    assert check_compatibility(old, data)["compatible"]
    auth.set_member_status(owner, member.user_id, {"version": 0, "enabled": False, "reason": "停用测试"})
    with store._connect() as connection:
        before = connection.execute("SELECT COUNT(*) FROM events").fetchone()[0]
    with pytest.raises(ValueError, match="拒绝回滚"):
        check_compatibility(old, data)
    assert check_compatibility(current, data)["required_capabilities"] == ["member-states-v1"]
    with store._connect() as connection:
        assert connection.execute("SELECT COUNT(*) FROM events").fetchone()[0] == before
    auth.set_member_status(owner, member.user_id, {"version": 1, "enabled": True, "reason": "重新核对启用"})
    assert check_compatibility(old, data)["compatible"]


def test_capability_claim_needs_hashed_contract_and_missing_db_is_not_initialized(tmp_path):
    old, current = releases(tmp_path / "release-src")
    manifest = json.loads(old.read_text(encoding="utf-8"))
    manifest["capabilities"] = ["member-states-v1"]
    old.write_text(json.dumps(manifest), encoding="utf-8")
    with pytest.raises(ValueError, match="摘要"):
        check_compatibility(old, tmp_path / "no-data")
    with pytest.raises(sqlite3.OperationalError):
        check_compatibility(current, tmp_path / "no-data")
    assert not (tmp_path / "no-data/hive.db").exists()


def test_actual_postgres_rollback_guard_respects_member_state(pg_store, tmp_path):
    old, current = releases(tmp_path / "release-src")
    auth, owner, member = users(pg_store)
    auth.set_member_status(owner, member.user_id, {"version": 0, "enabled": False, "reason": "PG停用测试"})
    with pytest.raises(ValueError, match="拒绝回滚"):
        check_compatibility(old, pg_store.data_dir, pg_store.database_url)
    assert check_compatibility(current, pg_store.data_dir, pg_store.database_url)["compatible"]
