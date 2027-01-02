"""Verify the extracted release against its inventory. No installed packages required."""
import argparse
import hashlib
import json
import re
import sys
from pathlib import Path, PurePosixPath, PureWindowsPath

ROOT = Path(__file__).resolve().parents[1]


def check(base: Path = ROOT, strict: bool = False) -> tuple[int, int]:
    base = base.resolve()
    inventory = base / "SHA256SUMS"
    if not inventory.is_file() or inventory.resolve() != inventory:
        raise ValueError("missing release inventory (verify an unpacked release)")
    recorded = {}
    seen = set()
    for line in inventory.read_text(encoding="utf8").splitlines():
        if not (match := re.fullmatch(r"([a-f0-9]{64})  (.+)", line)):
            raise ValueError("invalid SHA256SUMS line")
        digest, name = match.groups()
        rel = PurePosixPath(name)
        if (rel.is_absolute() or ".." in rel.parts or "\\" in name or ":" in name
                or rel.as_posix() != name or PureWindowsPath(name).drive or name.casefold() in seen
                or name == "SHA256SUMS"):
            raise ValueError(f"invalid inventory path: {name}")
        seen.add(name.casefold())
        target = base / rel
        if not target.is_file() or target.resolve() != target or target.is_symlink():
            raise ValueError(f"missing or redirected file: {name}")
        if hashlib.sha256(target.read_bytes()).hexdigest() != digest:
            raise ValueError(f"modified file: {name}")
        recorded[name] = digest
    if "SOURCE_MAP.json" not in recorded:
        raise ValueError("missing source map")
    data = json.loads((base / "SOURCE_MAP.json").read_text(encoding="utf8"))
    if data["format"] not in {1, 2} or data["project"] != "Hive":
        raise ValueError("unsupported provenance record")
    allowed = {"tracked"} if data["format"] == 2 else {"original", "scoped", "release"}
    for name, item in data["files"].items():
        if name in {"SOURCE_MAP.json", "SHA256SUMS"} or name.startswith(("web/dist/", "console/dist-hive/")):
            raise ValueError(f"unexpected source entry: {name}")
        if item["kind"] not in allowed or item["sha256"] != recorded.get(name):
            raise ValueError(f"source digest mismatch: {name}")
    ui = set(recorded).difference(data["files"], {"SOURCE_MAP.json"})
    if any(not name.startswith(("web/dist/", "console/dist-hive/")) for name in ui):
        raise ValueError("unidentified release member")
    if data["format"] == 2 and ui:
        pages = {"console/dist-hive/index.html", "console/dist-hive/zh/index.html"}
        pages.update("web/dist/" + name.removeprefix("web/") for name in data["files"]
                     if name.startswith("web/") and name.count("/") == 1 and name.endswith(".html"))
        if missing := pages - ui:
            raise ValueError(f"incomplete UI: {sorted(missing)}")
    if strict:
        for path in base.rglob("*"):
            rel = path.relative_to(base).as_posix()
            if path.is_symlink() or path.resolve() != path:
                raise ValueError(f"redirected path: {rel}")
            if not path.is_dir() and rel not in recorded and path != inventory:
                raise ValueError(f"unexpected file: {rel}")
    return len(data["files"]), len(ui)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--strict", action="store_true", help="also check for additional files, before setup")
    args = parser.parse_args()
    try:
        count, ui = check(strict=args.strict)
    except (ValueError, KeyError, OSError) as exc:
        sys.exit(f"Verification failed: {exc}")
    print(f"Verified {count} reviewed files, source map and {ui} frontend assets")

