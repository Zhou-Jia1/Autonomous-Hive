"""Invariants for source releases, prebuilt downloads and offline archives."""

import hashlib
import json
import zipfile

import pytest

from scripts import package_release as release
from scripts.build_ui import up_to_date
from scripts.verify_release import check


def example():
    return release.source(
        {
            "LICENSE": b"example",
            "web/index.html": b"app",
            "web/platform.html": b"operations",
            "hive/api.py": b"# API",
        }
    )


def write_tree(root, blobs):
    for key, value in blobs.items():
        name = root / key
        name.parent.mkdir(parents=True, exist_ok=True)
        name.write_bytes(value)


def ui():
    return {
        f"{folder}/{entry}.html": entry.encode()
        for folder, entries in (
            ("console/dist-hive", ("index", "zh/index")),
            ("web/dist", ("index", "platform")),
        )
        for entry in entries
    }


@pytest.mark.parametrize(
    "bad_name",
    [
        ".env",
        ".env.dev",
        "web/.env.production",
        ".hive/accounts",
        "team.key",
        "user.db",
        "session.sqlite-wal",
        "dist/server.js.map",
        "trace.har",
        "audit.log",
        "cache/.git/config",
        "a/../b",
        "/outside",
        "a//b",
        "d:drive",
        "a\\b",
        "readme.",
        "bad\nentry",
        "x/node_modules/file",
    ],
)
def test_refuse_machine_files_and_unsafe_paths(bad_name):
    with pytest.raises(ValueError):
        release.safe_name(bad_name)


def test_example_configuration_and_public_documents_are_allowed():
    for name in (".env.example", "docs/enterprise/建设与使用.md", "integrations/swarm/LICENSE"):
        release.safe_name(name)


def test_archives_reproduce_and_contain_one_identical_source_tree(tmp_path):
    source = example()
    write_tree(tmp_path, ui())
    package = release.with_ui(tmp_path, source)
    for name in set(source) - {"SHA256SUMS"}:
        assert package[name] == source[name]
    for i, project in enumerate((source, package, package)):
        file = tmp_path / f"{i}.zip"
        release.archive(file, "Hive", project)
        with zipfile.ZipFile(file) as z:
            assert set(z.namelist()) == {"Hive/" + name for name in project}
            z.extractall(tmp_path / str(i))
        assert check(tmp_path / str(i) / "Hive", strict=True) == (4, 0 if i == 0 else 4)
    assert (tmp_path / "1.zip").read_bytes() == (tmp_path / "2.zip").read_bytes()


def test_partial_ui_and_stale_manifests_are_refused(tmp_path):
    files = example()
    write_tree(tmp_path, {"console/dist-hive/index.html": b"app"})
    with pytest.raises(ValueError, match="Missing page"):
        release.with_ui(tmp_path, files)
    write_tree(tmp_path, ui())
    built = release.with_ui(tmp_path, files)
    del built["web/dist/platform.html"]
    built["SHA256SUMS"] = release.manifest({k: v for k, v in built.items() if k != "SHA256SUMS"})
    extracted = tmp_path / "extracted"
    write_tree(extracted, built)
    with pytest.raises(ValueError, match="incomplete UI"):
        check(extracted, strict=True)
    (extracted / "LICENSE").write_bytes(b"modified")
    with pytest.raises(ValueError, match="modified file"):
        check(extracted, strict=True)


def test_inventory_verifies_source_before_install(tmp_path):
    source = example()
    write_tree(tmp_path, source)
    index = json.loads(source["SOURCE_MAP.json"])
    assert index["files"]["hive/api.py"]["sha256"] == hashlib.sha256(source["hive/api.py"]).hexdigest()
    (tmp_path / "extra").touch()
    assert check(tmp_path) == (4, 0)
    with pytest.raises(ValueError, match="unexpected file"):
        check(tmp_path, strict=True)


def test_missing_language_or_business_page_requires_rebuild(tmp_path):
    pages = {
        "console/index.html": b"",
        "console/zh/index.html": b"",
        "web/index.html": b"",
        "web/platform.html": b"",
    }
    write_tree(tmp_path, pages)
    write_tree(tmp_path, ui())
    assert up_to_date(tmp_path)
    (tmp_path / "console/dist-hive/zh/index.html").unlink()
    assert not up_to_date(tmp_path)
    write_tree(tmp_path, ui())
    (tmp_path / "web/dist/platform.html").unlink()
    assert not up_to_date(tmp_path)


def test_case_collisions_cannot_overwrite_extracted_files(tmp_path):
    with pytest.raises(ValueError, match="Case collision"):
        release.archive(tmp_path / "case.zip", "Hive", {"File": b"one", "file": b"two"})
