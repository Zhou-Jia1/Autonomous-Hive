"""Prepare deterministic Hive downloads from a reviewed Git index.

Refresh the two tracked inventories after staging the intended files. Generate
the three HTML examples and both UI builds from that checkout before bundling.
Nothing in this module stages, commits, uploads or publishes files.
"""

from __future__ import annotations

import argparse
import hashlib
import html
import json
import stat
import subprocess
import sys
import tomllib
import zipfile
from pathlib import Path, PurePosixPath, PureWindowsPath

ROOT = Path(__file__).resolve().parents[1]
GENERATED = {"SHA256SUMS", "SOURCE_MAP.json"}
BUILDS = ("console/dist-hive", "web/dist")
BANNED = {
    ".git",
    ".env",
    ".hive",
    ".hive-console",
    ".venv",
    "node_modules",
    ".npmrc",
    ".netrc",
    "__pycache__",
    ".secrets",
    "secrets",
    "output",
    "test-results",
    ".idea",
}
PRIVATE = (
    ".db",
    ".sqlite",
    ".sqlite3",
    ".pem",
    ".key",
    ".p12",
    ".pfx",
    ".har",
    ".log",
    ".zip",
    ".bak",
    ".dmp",
    ".dump",
    ".map",
    ".exe",
    ".pyc",
    ".tsbuildinfo",
    "-wal",
    "-shm",
    "-journal",
)
EXAMPLES = {
    "offline-demo": ("Hive-demo.html", "Select Try the demo. Open a worker cell and try the chat composer."),
    "replay": (
        "Hive-replay.html",
        "Step through a decision. Compare the returned draft with the approved result.",
    ),
    "visual-guide": (
        "Hive-guide.html",
        "Browse 24 screenshots and search 50 features by name or source path.",
    ),
}
WEB_TYPES = {".html", ".webmanifest", ".js", ".css", ".txt", ".woff", ".woff2"}


def digest(blob: bytes) -> str:
    return hashlib.sha256(blob).hexdigest()


def manifest(files: dict[str, bytes]) -> bytes:
    return "".join(f"{digest(blob)}  {name}\n" for name, blob in sorted(files.items())).encode()


def safe_name(name: str) -> None:
    p = PurePosixPath(name)
    parts = {token.casefold() for token in p.parts}
    if (
        not p.parts
        or p.as_posix() != name
        or p.is_absolute()
        or PureWindowsPath(name).drive
        or any(c in name for c in "\\:\r\n\0")
        or ".." in parts
        or BANNED & parts
        or any(token.startswith(".env.") and token != ".env.example" for token in parts)
        or name.casefold().endswith(PRIVATE)
        or any(part.endswith((" ", ".")) for part in parts)
    ):
        raise ValueError(f"Unsafe release path: {name}")


def contents(root: Path, name: str) -> bytes:
    safe_name(name)
    file = root / name
    if file.resolve() != file or file.is_symlink() or not file.is_file():
        raise ValueError(f"Missing or redirected file: {name}")
    return file.read_bytes()


def indexed(root: Path) -> dict[str, bytes]:
    """Require byte identity between index and disk, even for third-party files."""
    data = subprocess.check_output(["git", "ls-files", "--stage", "-z"], cwd=root)
    files = {}
    seen = set()
    for entry in data.split(b"\0"):
        if not entry:
            continue
        meta, name = entry.decode("utf-8").split("\t", 1)
        mode, oid, stage = meta.split()
        if mode not in {"100644", "100755"} or stage != "0" or name.casefold() in seen:
            raise ValueError(f"Unmerged, duplicated or linked source: {name}")
        seen.add(name.casefold())
        if name in GENERATED:
            continue
        if name.startswith(tuple(folder + "/" for folder in BUILDS)):
            raise ValueError(f"Build output tracked as source: {name}")
        blob = contents(root, name)
        header = f"blob {len(blob)}\0".encode()
        algorithm = "sha256" if len(oid) == 64 else "sha1"
        if hashlib.new(algorithm, header + blob, usedforsecurity=False).hexdigest() != oid:
            raise ValueError(f"Unstaged change in {name}")
        files[name] = blob
    for required in (
        "LICENSE",
        "NOTICE",
        "hive/api.py",
        "hive/assistant/api.py",
        "hive/dialogue/threads.py",
        "hive/platform_v1/api.py",
        "hive/enterprise/api.py",
        "hive/security_workbench/api.py",
        "web/package-lock.json",
        "console/package-lock.json",
        "integrations/swarm/LICENSE",
    ):
        if required not in files:
            raise ValueError(f"Missing platform input: {required}")
    return files


def source(files: dict[str, bytes]) -> dict[str, bytes]:
    inventory = {
        "format": 2,
        "project": "Hive",
        "files": {name: {"kind": "tracked", "sha256": digest(blob)} for name, blob in sorted(files.items())},
    }
    items = {
        **files,
        "SOURCE_MAP.json": (json.dumps(inventory, ensure_ascii=False, indent=2) + "\n").encode(),
    }
    return {**items, "SHA256SUMS": manifest(items)}


def with_ui(root: Path, files: dict[str, bytes]) -> dict[str, bytes]:
    result = {n: b for n, b in files.items() if n != "SHA256SUMS"}
    for folder in BUILDS:
        base = root / folder
        for file in sorted(base.rglob("*")):
            if file.is_symlink() or file.resolve() != file:
                raise ValueError(f"Redirected UI input in {folder}")
            if file.is_dir():
                continue
            name = file.relative_to(root).as_posix()
            if file.suffix not in WEB_TYPES or name in result:
                raise ValueError(f"Unexpected UI input: {name}")
            result[name] = contents(root, name)
    pages = ["console/dist-hive/index.html", "console/dist-hive/zh/index.html"]
    pages += [
        "web/dist/" + n.removeprefix("web/")
        for n in files
        if n.startswith("web/") and n.count("/") == 1 and n.endswith(".html")
    ]
    for name in pages:
        if name not in result:
            raise ValueError(f"Missing page: {name}")
    return {**result, "SHA256SUMS": manifest(result)}


def standalone(folder: Path, label: str, files: dict[str, bytes]) -> dict[str, bytes]:
    name, instructions = EXAMPLES[label]
    page = contents(folder, name)
    head = html.unescape(page[:2400].decode("utf-8", errors="ignore"))
    if '<html lang="en"' not in head or "connect-src 'none'" not in head:
        raise ValueError(f"Offline policy missing: {name}")
    version = tomllib.loads(files["pyproject.toml"].decode())["project"]["version"]
    note = (
        f"Autonomous Hive v{version}\n\nExtract this archive and open {name} in a modern browser.\n"
        f"{instructions}\nUse the language switch to read the example in English or Chinese.\n"
        "This example uses synthetic data. It needs no installation, account, API key or network.\n"
        "Project links require a connection. Run the platform to work with real tasks.\n"
        f"https://github.com/sionmodis/Autonomous-Hive/releases/tag/v{version}\n"
    )
    items = {name: page, "README.txt": note.encode(), "LICENSE": files["LICENSE"], "NOTICE": files["NOTICE"]}
    if label != "visual-guide":
        items["licenses/frontend.txt"] = files["licenses/frontend.txt"]
    if label == "offline-demo":
        for font in ("OFL-SpaceGrotesk.txt", "OFL-IBMPlexMono.txt"):
            items["licenses/" + font] = files["console/public/licenses/" + font]
    return {**items, "SHA256SUMS": manifest(items)}


def archive(path: Path, prefix: str, files: dict[str, bytes]) -> None:
    seen = set()
    with zipfile.ZipFile(path, "x") as z:
        for name, blob in sorted(files.items()):
            safe_name(name)
            if name.casefold() in seen:
                raise ValueError(f"Case collision: {name}")
            seen.add(name.casefold())
            info = zipfile.ZipInfo(prefix + "/" + name, (2020, 1, 1, 0, 0, 0))
            info.create_system = 3
            info.external_attr = (stat.S_IFREG | (0o755 if name.endswith(".sh") else 0o644)) << 16
            z.writestr(info, blob, compress_type=zipfile.ZIP_DEFLATED, compresslevel=9)
    with zipfile.ZipFile(path) as check:
        if check.testzip() or len(check.namelist()) != len(files):
            raise ValueError(f"Archive failed verification: {path.name}")
        for name, blob in files.items():
            if check.read(prefix + "/" + name) != blob:
                raise ValueError(f"Archive member differs: {name}")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--inventory", action="store_true", help="refresh the two manifests without bundling")
    parser.add_argument("--examples", type=Path, help="directory holding the three standalone HTML files")
    parser.add_argument("--output", type=Path, help="new destination directory")
    args = parser.parse_args()
    if args.inventory == bool(args.output or args.examples) or bool(args.output) != bool(args.examples):
        parser.error("use --inventory alone or provide both --examples and --output")
    files = source(indexed(ROOT))
    for name in sorted(GENERATED):
        path = ROOT / name
        if path.resolve() != path or path.is_symlink():
            sys.exit(f"Redirected manifest: {name}")
        if args.inventory:
            path.write_bytes(files[name])
        elif contents(ROOT, name) != files[name]:
            sys.exit(f"Stale {name}, review staged changes and refresh the inventory")
    print(f"Source files including manifests: {len(files)}")
    if args.inventory:
        return
    output = args.output.resolve()
    output.mkdir(parents=True, exist_ok=False)
    archive(output / "Hive-source.zip", "Hive", files)
    archive(output / "Hive-with-ui.zip", "Hive", with_ui(ROOT, files))
    for label in EXAMPLES:
        archive(
            output / ("Hive-" + label + ".zip"),
            "Hive-" + label,
            standalone(args.examples.resolve(), label, files),
        )
    (output / "SHA256SUMS").write_bytes(manifest({f.name: f.read_bytes() for f in output.glob("*.zip")}))
    print(f"Verified five downloads in {output}")


if __name__ == "__main__":
    main()
