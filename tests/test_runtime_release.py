import json
import os
import subprocess
import sys

import pytest

from scripts.build_runtime_release import build_release, verify_release


def source_tree(root):
    for name in [
        "hive/cli.py",
        "hive/api.py",
        "web/dist/index.html",
        "web/dist/enterprise.html",
        "web/dist/report.html",
        "console/dist-hive/index.html",
    ]:
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("original", encoding="utf-8")
    (root / ".hive/local").mkdir(parents=True)
    (root / ".hive/local/vault.key").write_text("must not ship", encoding="utf-8")


def test_release_is_pinned_and_never_copies_live_data_or_vault(tmp_path):
    source_tree(tmp_path)
    path, manifest = build_release(tmp_path, "enterprise-test")
    (tmp_path / "web/dist/index.html").write_text("new development build", encoding="utf-8")
    assert (path / "web/index.html").read_text(encoding="utf-8") == "original"
    assert not any(item.name in {"vault.key", "hive.db"} for item in path.rglob("*"))
    assert manifest["data_embedded"] is False
    assert "hive/api.py" in manifest["files"]
    assert json.loads((path / "release.json").read_text(encoding="utf-8"))["files"] == manifest["files"]
    with pytest.raises(ValueError):
        build_release(tmp_path, "enterprise-test")


@pytest.mark.parametrize("name", ["../outside", "CON", "con", "nul-x", "a/b", "c:\\other", "ab"])
def test_release_target_cannot_escape_workspace_or_use_reserved_name(tmp_path, name):
    source_tree(tmp_path)
    with pytest.raises(ValueError):
        build_release(tmp_path, name)


def test_incomplete_frontend_is_not_packaged(tmp_path):
    source_tree(tmp_path)
    (tmp_path / "web/dist/enterprise.html").unlink()
    with pytest.raises(ValueError):
        build_release(tmp_path, "enterprise-incomplete")
    assert not (tmp_path / ".hive/releases/enterprise-incomplete").exists()


def test_platform_release_requires_all_nine_entries_and_their_assets(tmp_path):
    source_tree(tmp_path)
    (tmp_path / "hive/platform_v1").mkdir()
    (tmp_path / "hive/platform_v1/api.py").write_text("# platform", encoding="utf8")
    web, console = tmp_path / "web/dist", tmp_path / "console/dist-hive"
    for folder, prefix in ((web, ""), (console, "/console")):
        (folder / "assets").mkdir()
        (folder / "assets/ui.js").write_text("export {}", encoding="utf8")
        (folder / "index.html").write_text(f'<script src="{prefix}/assets/ui.js"></script>', encoding="utf8")
    with pytest.raises(ValueError, match="缺少应用入口"):
        build_release(tmp_path, "full-test")
    for name in ("assistant", "coding", "enterprise", "platform", "report", "security", "work-screen"):
        (web / f"{name}.html").write_text(
            '<script src="/assets/ui.js"></script><link rel="stylesheet" href="/assets/app.css">', encoding="utf8",
        )
    with pytest.raises(ValueError, match="入口依赖缺失"):
        build_release(tmp_path, "full-test")
    (web / "assets/app.css").write_text("body{}", encoding="utf8")
    path, _ = build_release(tmp_path, "full-test")
    assert verify_release(path)["release"] == "full-test"


@pytest.mark.parametrize("private", ["vault.key", ".env.local", "nested/hive.db", "archive/user.sqlite-wal"])
def test_release_stops_before_publishing_private_files(tmp_path, private):
    source_tree(tmp_path)
    item = tmp_path / "hive" / private
    item.parent.mkdir(parents=True, exist_ok=True)
    item.write_text("private", encoding="utf8")
    with pytest.raises(ValueError, match="非分发"):
        build_release(tmp_path, "reject-private")
    assert not (tmp_path / ".hive/releases/reject-private").exists()


def test_independent_asset_build_and_manifest_integrity(tmp_path):
    import hashlib
    source_tree(tmp_path)
    web = tmp_path / "frontend"
    (tmp_path / "web/dist").rename(web)
    path, manifest = build_release(tmp_path, "asset-build", web_dir=web, output_parent=tmp_path / "publish")
    digest = hashlib.sha256((path / "release.json").read_bytes()).hexdigest()
    assert verify_release(path, expected_sha256=digest) == manifest
    with pytest.raises(ValueError, match="摘要"):
        verify_release(path, expected_sha256="f" * 64)
    (path / "web/index.html").write_text("changed", encoding="utf-8")
    with pytest.raises(ValueError, match="不一致"):
        verify_release(path, expected_sha256=digest)


def test_copy_failure_does_not_publish_partial_release(tmp_path, monkeypatch):
    import shutil
    source_tree(tmp_path)
    original = shutil.copy2

    def corrupt(source, target):
        original(source, target)
        target.write_bytes(b"unexpected changes during copy")

    monkeypatch.setattr(shutil, "copy2", corrupt)
    with pytest.raises(ValueError, match="不一致"):
        build_release(tmp_path, "copy-failure")
    assert not list((tmp_path / ".hive/releases").iterdir())


def test_pinned_launcher_rejects_empty_or_missing_data_and_uses_effective_cli_arguments(tmp_path):
    source_tree(tmp_path)
    path, _ = build_release(tmp_path, "enterprise-launch-guard")
    empty = tmp_path / "empty"
    empty.mkdir()
    environment = {**os.environ, "HIVE_DATABASE_URL": ""}
    result = subprocess.run(
        [
            sys.executable,
            str(path / "start_runtime.py"),
            "serve",
            "--data-dir",
            str(empty),
            "--database-url",
            "",
        ],
        capture_output=True,
        text=True,
        env=environment,
        check=False,
    )
    assert result.returncode != 0 and "Existing SQLite database" in result.stderr
    assert not (empty / "hive.db").exists()
    missing = tmp_path / "does-not-exist"
    result = subprocess.run(
        [
            sys.executable,
            str(path / "start_runtime.py"),
            "serve",
            "--data-dir",
            str(empty),
            "--data-dir=" + str(missing),
        ],
        capture_output=True,
        text=True,
        env=environment,
        check=False,
    )
    assert result.returncode != 0 and "must already exist" in result.stderr
    assert not missing.exists()
