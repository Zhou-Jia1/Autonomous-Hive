"""Snapshot a runnable release, separating production assets/code from ongoing builds."""

import argparse
import hashlib
import hmac
import json
import os
import re
import shutil
import tempfile
from datetime import UTC, datetime, timedelta, timezone
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import urlsplit


class _Assets(HTMLParser):
    def __init__(self):
        super().__init__()
        self.urls = []

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "script" and attrs.get("src"):
            self.urls.append(attrs["src"])
        elif tag == "link" and attrs.get("rel") in {"stylesheet", "manifest", "modulepreload", "preload"}:
            self.urls.append(attrs.get("href", ""))


def _check_ui(folder, files):
    entries = ["console/index.html"] + [
        f"web/{page}.html" for page in (
            "index", "assistant", "coding", "enterprise", "platform", "report", "security", "work-screen",
        )
    ]
    for entry in entries:
        if entry not in files:
            raise ValueError(f"缺少应用入口：{entry}")
        parser = _Assets()
        parser.feed((folder / entry).read_text(encoding="utf-8"))
        if not any(urlsplit(url).path.endswith(".js") for url in parser.urls):
            raise ValueError(f"入口缺少脚本：{entry}")
        for url in parser.urls:
            parsed = urlsplit(url)
            if not parsed.path or parsed.netloc or parsed.scheme or ".." in parsed.path.split("/"):
                raise ValueError(f"入口依赖无法在本地验证：{entry}")
            if parsed.path.startswith("/console/"):
                asset = parsed.path[1:]
            elif parsed.path.startswith("/"):
                asset = "web/" + parsed.path[1:]
            else:
                asset = (Path(entry).parent / parsed.path).as_posix()
            if asset not in files:
                raise ValueError(f"入口依赖缺失：{entry} → {asset}")


def _source_inventory(folder):
    """Hash only distributable files. Do not silently package local state."""
    hashes = {}
    for item in sorted(folder.rglob("*")):
        relative = item.relative_to(folder)
        if item.is_symlink() or getattr(item, "is_junction", lambda: False)():
            raise ValueError(f"发布源包含链接：{relative}")
        if "__pycache__" in relative.parts or item.suffix.lower() == ".pyc" or item.is_dir():
            continue
        name = item.name.lower()
        if (not item.is_file() or not item.resolve().is_relative_to(folder)
                or any(part.lower() in {".hive", ".git", "node_modules", ".venv"} for part in relative.parts)
                or name == ".env" or name.startswith(".env.")
                or re.search(r"\.(?:key|pem|pfx|p12|sqlite3?|db)(?:-(?:shm|wal|journal))?$", name)):
            raise ValueError(f"发布源包含非分发文件：{relative}")
        with item.open("rb") as source:
            hashes[relative.as_posix()] = hashlib.file_digest(source, "sha256").hexdigest()
    return hashes


def verify_release(folder, *, expected_sha256=None):
    folder = Path(folder).resolve(strict=True)
    files = _source_inventory(folder)
    digest = files.pop("release.json", "")
    if not digest or (expected_sha256 is not None and not hmac.compare_digest(digest, expected_sha256)):
        raise ValueError("发布清单缺失或摘要已变化。")
    manifest = json.loads((folder / "release.json").read_text(encoding="utf-8"))
    if manifest["files"] != files:
        raise ValueError("发布文件与清单不一致。")
    # Historical minimal CLI-only packages remain verifiable. A platform
    # release must include all browser entries and their actual assets.
    if "hive/platform_v1/api.py" in files:
        _check_ui(folder, files)
    return manifest


def build_release(root, name, *, web_dir=None, console_dir=None, output_parent=None):
    root = Path(root).resolve()
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]{2,63}", name):
        raise ValueError("发布标识只能使用小写字母、数字和连字符，长度3到64。")
    if name.split("-")[0] in {
        "con",
        "prn",
        "aux",
        "nul",
        *[f"com{i}" for i in range(1, 10)],
        *[f"lpt{i}" for i in range(1, 10)],
    }:
        raise ValueError("发布标识不能使用Windows保留名称。")
    sources = {"hive": root / "hive", "web": root / "web/dist", "console": root / "console/dist-hive"}
    for target, custom in (("web", web_dir), ("console", console_dir)):
        if custom is not None:
            sources[target] = Path(custom).absolute()
    files = {}
    for target, source in sources.items():
        if not source.is_dir() or source.resolve() != source:
            raise ValueError(f"发布源目录不存在或包含链接：{target}")
        files.update({f"{target}/{path}": digest for path, digest in _source_inventory(source).items()})
    for key in ("hive/cli.py", "hive/api.py", "web/index.html", "web/enterprise.html",
                "web/report.html", "console/index.html"):
        if key not in files:
            raise ValueError(f"发布文件缺失：{key}")
    parent = Path(output_parent).resolve() if output_parent else root / ".hive/releases"
    destination = parent / name
    if (not output_parent and not destination.resolve().is_relative_to(root)) or any(
        destination.resolve().is_relative_to(source) for source in sources.values()
    ):
        raise ValueError("发布目录不能越过工作区。")
    if destination.exists():
        raise ValueError("发布目录已存在，不会覆盖已有发布。")
    parent.mkdir(parents=True, exist_ok=True)
    # Keep an incomplete tree invisible. A build changing between inspection
    # and copy must fail verification before it becomes a runnable release.
    with tempfile.TemporaryDirectory(dir=parent, prefix=".assembling-") as stage:
        folder = Path(stage) / name
        for relative in files:
            target, path = relative.split("/", 1)
            source = sources[target] / path
            if source.resolve() != source:
                raise ValueError("发布源在构建中发生变化。")
            (folder / relative).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source, folder / relative)
        _write_manifest(folder, name, files)
        manifest = verify_release(folder)
        if destination.exists():
            raise ValueError("发布目录已存在，不会覆盖已有发布。")
        os.rename(folder, destination)
    return destination, manifest


def _write_manifest(destination, name, hashes):
    launcher = '''"""Pinned source and static assets; data directory must be supplied explicitly."""
import os
import argparse
from pathlib import Path

release_root = Path(__file__).resolve().parent
os.environ["HIVE_RELEASE_ID"] = release_root.name
os.environ["HIVE_WEB_DIR"] = str(release_root / "web")
os.environ["HIVE_CONSOLE_DIR"] = str(release_root / "console")
release_parser = argparse.ArgumentParser(add_help=False, allow_abbrev=False)
release_parser.add_argument("--data-dir", required=True)
release_parser.add_argument("--database-url")
release_options, _ = release_parser.parse_known_args()
data_path = Path(release_options.data_dir).resolve()
if not data_path.is_dir():
    raise SystemExit("Release data directory must already exist")
database_url = (release_options.database_url or os.environ.get("HIVE_DATABASE_URL") or "").strip()
if not (data_path / "hive.db").is_file() and not database_url:
    raise SystemExit("Existing SQLite database or explicit PostgreSQL connection is required")
from hive.cli import main
main()
'''
    (destination / "start_runtime.py").write_text(launcher, encoding="utf-8")
    hashes["start_runtime.py"] = hashlib.sha256((destination / "start_runtime.py").read_bytes()).hexdigest()
    manifest = {
        "release": name,
        "capabilities": json.loads((destination / "hive/runtime_contract.json").read_text(encoding="utf-8"))["capabilities"]
        if (destination / "hive/runtime_contract.json").is_file() else [],
        "built_at": datetime.now(UTC).isoformat(),
        "files": hashes,
        "data_embedded": False,
        "vault_embedded": False,
        "launch": "Use workspace .venv Python with start_runtime.py and explicit existing data directory",
    }
    (destination / "release.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8"
    )


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", default=str(Path(__file__).resolve().parents[1]))
    parser.add_argument("--web-dir", help="独立构建的 Web 产物目录")
    parser.add_argument("--console-dir", help="独立构建的控制台产物目录")
    parser.add_argument("--output-parent", help="独立发布目录")
    parser.add_argument(
        "--name", default="enterprise-" + datetime.now(timezone(timedelta(hours=8))).strftime("%Y%m%d-%H%M%S")
    )
    args = parser.parse_args()
    destination, manifest = build_release(
        args.root, args.name, web_dir=args.web_dir, console_dir=args.console_dir, output_parent=args.output_parent
    )
    print(
        json.dumps(
            {
                "release_path": str(destination),
                "files": len(manifest["files"]),
                "data_embedded": False,
                "vault_embedded": False,
            }
        )
    )


if __name__ == "__main__":
    main()
