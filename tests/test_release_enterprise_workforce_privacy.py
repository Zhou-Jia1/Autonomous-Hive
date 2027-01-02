"""Workforce privacy storage requires its own runtime even when partial or empty."""
import hashlib
import json
import re
import sqlite3
import uuid
from pathlib import Path

import pytest
from psycopg import sql
from test_enterprise_decimal import decimal_case as decimal_fixture
from test_enterprise_decimal import decimal_pg_url as postgres_fixture
from test_release_enterprise_proposal import release

from scripts import check_release_compatibility as gate

decimal_case = decimal_fixture
decimal_pg_url = postgres_fixture
CAPABILITY = "enterprise-workforce-privacy-v1"
TABLES = {
    "enterprise_workforce_employees", "enterprise_workforce_bindings", "enterprise_workforce_evidence_grants",
    "enterprise_workforce_verification_receipts", "enterprise_workforce_summary_registry",
    "enterprise_workforce_availability_grants", "enterprise_workforce_commands", "enterprise_workforce_audits",
}


def contracts(tmp_path):
    current = set(json.loads((Path(gate.__file__).parents[1] / "hive/runtime_contract.json").read_text("utf-8"))["capabilities"])
    return release(tmp_path, "N10", current - {CAPABILITY}), release(tmp_path, "work-views", current | {CAPABILITY})


def snapshot(store, table):
    with store._read_snapshot() as connection:
        return {name: [dict(row) for row in connection.execute("SELECT * FROM " + name + " ORDER BY id")]
                for name in ("documents", "events", table)}


@pytest.mark.parametrize("name", sorted(TABLES))
@pytest.mark.parametrize("persisted_row", [False, True])
def test_any_reserved_view_table_requires_capability_even_empty_or_partial(decimal_case, tmp_path, name, persisted_row):
    store, _, _ = decimal_case
    with store._transaction() as connection:
        connection.execute("CREATE TABLE " + name + "(id TEXT PRIMARY KEY)")
        if persisted_row:
            connection.execute("INSERT INTO " + name + " VALUES(?)", ("format-only",))
    before = snapshot(store, name)
    physical = None if hasattr(store, "pool") else hashlib.sha256((store.data_dir / "hive.db").read_bytes()).hexdigest()
    older, current = contracts(tmp_path)
    with pytest.raises(ValueError, match=CAPABILITY):
        gate.check_compatibility(older, store.data_dir, getattr(store, "database_url", None))
    result = gate.check_compatibility(current, store.data_dir, getattr(store, "database_url", None))
    assert result["compatible"] and CAPABILITY in result["required_capabilities"]
    assert snapshot(store, name) == before
    if physical:
        assert hashlib.sha256((store.data_dir / "hive.db").read_bytes()).hexdigest() == physical


def test_current_runtime_declares_private_work_views_contract():
    assert CAPABILITY in json.loads((Path(gate.__file__).parents[1] / "hive/runtime_contract.json").read_text("utf-8"))["capabilities"]


def test_sql_vocabulary_matches_private_service_and_does_not_expand_document_kinds():
    from hive.enterprise.workforce_privacy import SCHEMA

    actual = set(re.findall(r"CREATE TABLE IF NOT EXISTS\s+(\w+)", SCHEMA))
    assert actual == TABLES == gate.WORKFORCE_PRIVACY_TABLES
    assert not any(TABLES & names for names in gate.FACT_CAPABILITIES.values())


def test_ordinary_prose_and_similar_names_are_not_view_format(decimal_case, tmp_path):
    store, user, _ = decimal_case
    store.create("ordinary_notes", {"title": "enterprise_workforce_employees", "values": {"text": "enterprise-workforce-privacy-v1"}}, user)
    with store._transaction() as connection:
        connection.execute("CREATE TABLE enterprise_workforce_employees_notes(id TEXT PRIMARY KEY)")
    older, _ = contracts(tmp_path)
    result = gate.check_compatibility(older, store.data_dir, getattr(store, "database_url", None))
    assert result["compatible"] and CAPABILITY not in result["required_capabilities"]


def test_other_database_or_neighbor_schema_does_not_require_views_capability(decimal_case, tmp_path):
    store, _, _ = decimal_case
    if hasattr(store, "pool"):
        neighbor = "workforce_neighbor_" + uuid.uuid4().hex
        with store._connect() as connection:
            connection.connection.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(neighbor)))
            connection.connection.execute(sql.SQL("CREATE TABLE {}.enterprise_workforce_employees(id TEXT)").format(sql.Identifier(neighbor)))
        try:
            older, _ = contracts(tmp_path)
            result = gate.check_compatibility(older, store.data_dir, store.database_url)
            assert result["compatible"] and CAPABILITY not in result["required_capabilities"]
        finally:
            with store._connect() as connection:
                connection.connection.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(sql.Identifier(neighbor)))
    else:
        path = tmp_path / "neighbor.db"
        with sqlite3.connect(path) as connection:
            connection.execute("CREATE TABLE enterprise_workforce_employees(id TEXT)")
        with store._connect() as connection:
            connection.execute("ATTACH DATABASE ? AS neighbor", (str(path),))
            assert not gate.workforce_privacy_database_capabilities(connection)
        older, _ = contracts(tmp_path)
        assert CAPABILITY not in gate.check_compatibility(older, store.data_dir)["required_capabilities"]


@pytest.mark.parametrize("kind", ["enterprise_records", "enterprise_record_revisions", "enterprise_processes"])
def test_reserved_safe_summary_key_is_format_even_with_malformed_marker(kind):
    assert gate.workforce_privacy_document(kind, {"object_key": "workforce_leave_summary"})
    assert gate.workforce_privacy_document(kind, {"workforce_privacy_origin": None})


def test_marker_is_reserved_top_level_not_recursive_prose():
    assert gate.workforce_privacy_document("unknown_future_kind", {"workforce_privacy_origin": {}})
    assert not gate.workforce_privacy_document("ordinary_notes", {"object_key": "workforce_leave_summary"})
    assert not gate.workforce_privacy_document("ordinary_notes", {"title": "workforce_privacy_origin", "values": {"workforce_privacy_origin": {"protocol": "enterprise_workforce_privacy_v1"}}})
