"""Public contributor checks, without installing or running any third-party services."""

import hashlib
import json
import os
import re
from pathlib import Path
from urllib.parse import unquote, urlsplit

ROOT = Path(__file__).resolve().parents[1]


def test_no_runtime_database_in_test_environment():
    assert "HIVE_DATABASE_URL" not in os.environ
    assert "HIVE_DATA_DIR" not in os.environ
    assert "HIVE_CLUSTER_BOOTSTRAP" not in os.environ


def test_swarm_upstream_and_local_changes_are_accounted_for():
    base = ROOT / "integrations" / "swarm"
    upstream = json.loads((base / "upstream.json").read_text(encoding="utf-8"))
    local = json.loads((base / "upstream-patches.json").read_text(encoding="utf-8"))
    for field in ("license", "repository", "revision"):
        assert local[field] == upstream[field]
    patches = {row["path"]: row for row in local["patches"]}
    assert len(patches) == len(local["patches"])
    assert patches.keys() <= upstream["files"].keys()
    for name, original in upstream["files"].items():
        path = (base / name).resolve()
        assert path.is_relative_to(base)
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        if name in patches:
            assert original == patches[name]["upstream_sha256"]
            assert digest == patches[name]["local_sha256"], name
        else:
            assert digest == original, name
    assert (base / "LICENSE").is_file()
    for name in local["adapter_files"]:
        assert (base / name).is_file(), name


def test_relative_links_in_project_docs_exist():
    documents = [*ROOT.glob("*.md"), *(ROOT / "docs").glob("*.md")]
    assert ROOT / "README.md" in documents
    for doc in documents:
        for target in re.findall(r"\[[^\]\n]*\]\(([^)\s]+)\)", doc.read_text(encoding="utf-8-sig")):
            url = urlsplit(target)
            if url.scheme or not url.path or target.startswith("/"):
                continue
            linked = (doc.parent / unquote(url.path)).resolve()
            assert linked.is_relative_to(ROOT) and linked.exists(), (doc.name, target)

