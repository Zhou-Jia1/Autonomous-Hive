import json

import pytest
from test_enterprise_decimal import decimal_case as decimal_fixture
from test_enterprise_decimal import decimal_pg_url as decimal_pg_fixture
from test_runtime_release import source_tree

from scripts.build_runtime_release import build_release
from scripts.check_release_compatibility import check_compatibility

decimal_case = decimal_fixture
decimal_pg_url = decimal_pg_fixture


def manifests(root):
    source_tree(root)
    contract = root / "hive/runtime_contract.json"
    old_caps = ["member-states-v1", "enterprise-materials-v1", "enterprise-revenue-v1"]
    contract.write_text(json.dumps({"capabilities": old_caps}), encoding="utf-8")
    old, _ = build_release(root, "old-business-runtime")
    contract.write_text(json.dumps({"capabilities": [*old_caps, "enterprise-decimal-v1", "enterprise-fulfillment-v1"]}), encoding="utf-8")
    current, _ = build_release(root, "current-business-runtime")
    return old / "release.json", current / "release.json"


@pytest.mark.parametrize("kind,field", [("enterprise_schemas", "fields"), ("enterprise_schema_versions", "fields"),
    ("enterprise_records", "schema_snapshot"), ("enterprise_processes", "schema_snapshot")])
def test_decimal_history_requires_capability_even_without_current_schema(decimal_case, tmp_path, kind, field):
    store, user, _ = decimal_case
    old, current = manifests(tmp_path / "runtime")
    store.create(kind, {field: [{"key": "amount", "type": "decimal"}], "historical": True}, user)
    database_url = getattr(store, "database_url", None)
    with pytest.raises(ValueError, match="enterprise-decimal-v1"):
        check_compatibility(old, store.data_dir, database_url)
    assert check_compatibility(current, store.data_dir, database_url)["required_capabilities"] == ["enterprise-decimal-v1"]


@pytest.mark.parametrize("kind", ["enterprise_fulfillment_plans", "enterprise_fulfillment_reminders", "enterprise_fulfillment_commands"])
def test_fulfillment_history_cannot_be_opened_by_unaware_runtime(decimal_case, tmp_path, kind):
    store, user, _ = decimal_case
    old, current = manifests(tmp_path / "runtime")
    store.create(kind, {"historical": True, "state": "cancelled"}, user)
    database_url = getattr(store, "database_url", None)
    with pytest.raises(ValueError, match="enterprise-fulfillment-v1"):
        check_compatibility(old, store.data_dir, database_url)
    assert check_compatibility(current, store.data_dir, database_url)["required_capabilities"] == ["enterprise-fulfillment-v1"]
