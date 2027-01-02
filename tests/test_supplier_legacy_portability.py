"""Historical fixtures relocate safely without granting access to live data."""

import os
import shutil
import subprocess
from pathlib import Path

import pytest
import supplier_legacy_writer as writer

ROOT = Path(__file__).resolve().parents[1]
PINNED = ROOT / "tests/fixtures" / writer.N5_RELEASE


def directory_link(link, target):
    try:
        link.symlink_to(target, target_is_directory=True)
    except OSError:
        if os.name != "nt":
            raise
        subprocess.run(["cmd.exe", "/c", "mklink", "/J", str(link), str(target)], check=True,
                       capture_output=True)


@pytest.fixture
def portable_n5(tmp_path):
    path = tmp_path / "arbitrary-archive-name" / "historical-n5"
    path.mkdir(parents=True)
    shutil.copy2(PINNED / "release.json", path / "release.json")
    shutil.copytree(PINNED / "hive", path / "hive", ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
    return path


def test_main_root_discovers_pinned_release_without_developer_tree_name(monkeypatch):
    monkeypatch.delenv("HIVE_SUPPLIER_N5_RELEASE", raising=False)
    assert writer.release_path() == PINNED.resolve()
    assert writer.verified_release(writer.release_path())["hive_files"] == 97


def test_source_root_is_actual_test_tree_not_a_named_development_ancestor():
    assert writer.supplier_tree() == ROOT


def test_explicit_portable_N5_override_retains_all_source_validation(monkeypatch, portable_n5):
    monkeypatch.setenv("HIVE_SUPPLIER_N5_RELEASE", str(portable_n5))
    assert writer.release_path() == portable_n5.resolve()
    assert writer.verified_release(portable_n5)["manifest_sha256"] == writer.N5_MANIFEST_SHA256


def test_relative_override_is_rejected(monkeypatch):
    monkeypatch.setenv("HIVE_SUPPLIER_N5_RELEASE", ".hive/releases/" + writer.N5_RELEASE)
    with pytest.raises(RuntimeError):
        writer.release_path()


def test_wrong_manifest_cannot_substitute_current_writer(monkeypatch, portable_n5):
    monkeypatch.setenv("HIVE_SUPPLIER_N5_RELEASE", str(portable_n5))
    metadata = portable_n5 / "release.json"
    metadata.write_text(metadata.read_text("utf-8") + " ", encoding="utf-8")
    with pytest.raises(RuntimeError, match="manifest"):
        writer.verified_release(portable_n5)


def test_modified_historical_source_is_rejected(monkeypatch, portable_n5):
    monkeypatch.setenv("HIVE_SUPPLIER_N5_RELEASE", str(portable_n5))
    path = portable_n5 / "hive/enterprise/procurement_sourcing.py"
    path.write_bytes(path.read_bytes() + b"\n# not the fixed historical writer\n")
    with pytest.raises(RuntimeError, match="source"):
        writer.verified_release(portable_n5)


def test_extra_historical_python_is_rejected(monkeypatch, portable_n5):
    monkeypatch.setenv("HIVE_SUPPLIER_N5_RELEASE", str(portable_n5))
    (portable_n5 / "hive/extra_writer.py").write_text("pass\n", encoding="utf-8")
    with pytest.raises(RuntimeError, match="unmanifested"):
        writer.verified_release(portable_n5)


def test_historical_source_directory_links_are_rejected(monkeypatch, tmp_path):
    destination = tmp_path / "linked-n5"
    destination.mkdir()
    shutil.copy2(PINNED / "release.json", destination / "release.json")
    directory_link(destination / "hive", PINNED / "hive")
    monkeypatch.setenv("HIVE_SUPPLIER_N5_RELEASE", str(destination))
    with pytest.raises(RuntimeError, match="link"):
        writer.verified_release(destination)


def test_active_pytest_fixture_is_bound_to_exact_data_root(tmp_path):
    data = tmp_path / "data"
    data.mkdir()
    guard = writer.prepare_fixture_guard(tmp_path, data)
    assert writer.validate_fixture_guard(tmp_path, data, guard) == guard
    outside = tmp_path.parent / "unrelated-data"
    with pytest.raises(RuntimeError):
        writer.prepare_fixture_guard(tmp_path, outside)


def test_guard_cannot_be_reused_for_a_sibling_fixture(tmp_path):
    first, second = tmp_path / "first", tmp_path / "second"
    first.mkdir()
    second.mkdir()
    guard = writer.prepare_fixture_guard(first, first)
    with pytest.raises(RuntimeError):
        writer.validate_fixture_guard(second, second, guard)


def test_guard_tampering_is_rejected(tmp_path):
    guard = writer.prepare_fixture_guard(tmp_path, tmp_path)
    with pytest.raises(RuntimeError):
        writer.validate_fixture_guard(tmp_path, tmp_path, {**guard, "token": "0" * 64})


def test_custom_base_requires_explicit_fresh_marker(monkeypatch, tmp_path):
    base = tmp_path / "independent-basetemp"
    monkeypatch.setenv("HIVE_SUPPLIER_TEST_BASETEMP", str(base))
    base.mkdir()
    with pytest.raises(RuntimeError):
        writer.prepare_fixture_guard(base / "test_one", base / "test_one")
    base.rmdir()
    marker = writer.prepare_fixture_base(base)
    base.mkdir()
    case = base / "test_one"
    case.mkdir()
    guard = writer.prepare_fixture_guard(case, case)
    assert writer.validate_fixture_guard(case, case, guard) == guard
    assert marker.is_file()


def test_custom_base_cannot_adopt_existing_data(tmp_path):
    base = tmp_path / "existing-database-directory"
    base.mkdir()
    (base / "hive.db").write_bytes(b"not an empty new fixture")
    with pytest.raises(RuntimeError):
        writer.prepare_fixture_base(base)


@pytest.mark.parametrize("relative", [".hive/local", ".hive/backups", ".hive/releases", "hive", "tests"])
def test_production_backup_release_and_source_trees_are_never_fixture_bases(relative):
    with pytest.raises(RuntimeError):
        writer.prepare_fixture_base(ROOT / relative)


def test_linked_fixture_root_is_rejected(tmp_path):
    target = tmp_path / "actual-fixture"
    target.mkdir()
    link = tmp_path / "aliased-fixture"
    directory_link(link, target)
    with pytest.raises(RuntimeError, match="link"):
        writer.prepare_fixture_guard(link, link)


def test_nested_fixture_directory_link_is_rejected(tmp_path):
    outside = tmp_path.parent / (tmp_path.name + "-outside")
    outside.mkdir()
    directory_link(tmp_path / "material-alias", outside)
    with pytest.raises(RuntimeError, match="link"):
        writer.prepare_fixture_guard(tmp_path, tmp_path)


def test_hard_linked_database_cannot_bypass_fixture_root(tmp_path):
    original = tmp_path.parent / (tmp_path.name + "-original.db")
    original.write_bytes(b"synthetic hardlink target; no real store")
    os.link(original, tmp_path / "hive.db")
    with pytest.raises(RuntimeError, match="hard-linked"):
        writer.prepare_fixture_guard(tmp_path, tmp_path)


def test_child_rejects_missing_guard_before_opening_any_store(tmp_path):
    with pytest.raises(TypeError, match="guard"):
        writer.child(PINNED, {"data_dir": str(tmp_path), "fixture_root": str(tmp_path), "database_url": None})


@pytest.mark.parametrize("schema", ["public", "decimal_test_", "decimal_test_public", "decimal_test_" + "0" * 31])
def test_nonisolated_postgres_schema_is_rejected(schema):
    with pytest.raises(RuntimeError, match="schema"):
        writer.require_test_schema(schema)


def test_exact_postgres_fixture_schema_is_accepted():
    writer.require_test_schema("decimal_test_" + "a" * 32)
