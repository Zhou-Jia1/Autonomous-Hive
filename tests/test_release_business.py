"""Historical business facts require a compatible, hash-pinned runtime."""

import json

import pytest
from test_enterprise_materials_postgres import material_database as postgres_database_fixture
from test_enterprise_materials_postgres import pg_materials as postgres_material_fixture
from test_runtime_release import source_tree

from hive.auth import Auth
from hive.store import Store
from scripts.build_runtime_release import build_release
from scripts.check_release_compatibility import check_compatibility

material_database = postgres_database_fixture
pg_materials = postgres_material_fixture
KINDS = ["enterprise_record_materials", "enterprise_delivery_acceptances", "enterprise_receivable_recognitions",
         "enterprise_collection_receipts", "enterprise_collection_matches", "enterprise_revenue_reversals",
         "enterprise_revenue_commands", "enterprise_collection_sources"]


def manifests(root):
    source_tree(root)
    contract = root / "hive/runtime_contract.json"
    contract.write_text(json.dumps({"capabilities": ["member-states-v1"]}), encoding="utf-8")
    old, _ = build_release(root, "old-domain-runtime")
    contract.write_text(json.dumps({"capabilities": ["member-states-v1", "enterprise-materials-v1", "enterprise-revenue-v1"]}), encoding="utf-8")
    current, _ = build_release(root, "current-domain-runtime")
    return old / "release.json", current / "release.json"


@pytest.mark.parametrize("kind", KINDS)
def test_historical_fact_requires_capability_even_without_parent_locks(tmp_path, kind):
    old, current = manifests(tmp_path / "source")
    store = Store(tmp_path / "data")
    user, _ = Auth(store).register("release-business@test.local", "business release password", "管理员")
    assert check_compatibility(old, store.data_dir)["compatible"]
    store.create(kind, {"historical_test_fact": True}, user)
    with store._connect() as connection:
        before = list(connection.execute("SELECT id FROM events"))
    with pytest.raises(ValueError, match="拒绝回滚"):
        check_compatibility(old, store.data_dir)
    expected = "enterprise-materials-v1" if kind == "enterprise_record_materials" else "enterprise-revenue-v1"
    assert check_compatibility(current, store.data_dir)["required_capabilities"] == [expected]
    with store._connect() as connection:
        assert list(connection.execute("SELECT id FROM events")) == before


def test_real_pg_gate_requires_both_material_and_ledger_capabilities(pg_materials, tmp_path):
    store, _, user, _, _, _ = pg_materials
    old, current = manifests(tmp_path / "source")
    for kind in ("enterprise_record_materials", "enterprise_collection_sources"):
        store.create(kind, {"historical_test_fact": True}, user)
    with pytest.raises(ValueError, match="拒绝回滚"):
        check_compatibility(old, store.data_dir, store.database_url)
    result = check_compatibility(current, store.data_dir, store.database_url)
    assert result["required_capabilities"] == ["enterprise-materials-v1", "enterprise-revenue-v1"]
