"""Rehearse Hive SQLite initialization on a private, in-memory snapshot.

The source connection is read-only. No vault, working directories, workers,
queues or remote services are opened. Never emit row contents or data digests.
"""

from __future__ import annotations

import argparse
from contextlib import closing, contextmanager
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import struct
import sys
import time


def _quoted(name):
    return '"' + name.replace('"', '""') + '"'


def tables(db):
    return {r[0] for r in db.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'")}


def fingerprints(db, names):
    """Compare typed cells, with stable row ordering even if indexes change."""
    result = {}
    for name in sorted(names):
        columns = db.execute("PRAGMA table_info(" + _quoted(name) + ")").fetchall()
        keys = sorted((r[5], r[1]) for r in columns if r[5])
        order = ",".join(_quoted(k) for _, k in keys) or "rowid"
        digest = hashlib.sha256()
        count = 0
        for row in db.execute("SELECT * FROM " + _quoted(name) + " ORDER BY " + order):
            count += 1
            for cell in row:
                encoded = cell if isinstance(cell, bytes) else repr(cell).encode("utf-8")
                digest.update(type(cell).__name__.encode("ascii") + struct.pack("!Q", len(encoded)) + encoded)
        result[name] = (tuple(r[1] for r in columns), count, digest.digest())
    return result


def verify(snapshot, root, *, budget=256, timeout=90):
    from hive.store import Store
    from hive.platform_v1.api import PlatformServices

    class RehearsalStore(Store):
        @contextmanager
        def _connect(self):
            yield memory

    source = Path(snapshot).resolve(strict=True)
    if not source.is_file() or budget <= 0 or timeout <= 0:
        raise ValueError("Expected an existing SQLite database and positive verification limits")
    with closing(sqlite3.connect(":memory:", isolation_level=None)) as memory:
        memory.row_factory = sqlite3.Row
        memory.execute("PRAGMA temp_store=MEMORY")
        memory.execute("PRAGMA foreign_keys=ON")
        memory.execute("PRAGMA trusted_schema=OFF")
        limit = time.monotonic() + timeout
        with closing(sqlite3.connect(source.as_uri()+"?mode=ro", uri=True, timeout=5)) as live:
            live.execute("PRAGMA query_only=ON")
            live.execute("BEGIN")
            page_size = live.execute("PRAGMA page_size").fetchone()[0]

            def check_budget(_state, _remaining, pages):
                if pages * page_size > budget * 1024**2 or time.monotonic() > limit:
                    raise RuntimeError("Snapshot exceeds rehearsal budget")

            check_budget(0, 0, live.execute("PRAGMA page_count").fetchone()[0])
            live.backup(memory, pages=256, progress=check_budget)
        before = tables(memory)
        if not {"users", "documents", "events"} <= before:
            raise ValueError("Expected an existing Hive SQLite store")
        original = fingerprints(memory, before)
        # Store.__init__ creates its directory. Reuse an existing directory,
        # but route every connection, including nested reads, to memory.
        if not root.is_dir():
            raise ValueError("Working directory does not exist")
        PlatformServices(RehearsalStore(root))
        after = tables(memory)
        if not before <= after or fingerprints(memory, before) != original:
            raise RuntimeError("Existing schema or data would be changed; explicit review required")
        completed = fingerprints(memory, after)
        PlatformServices(RehearsalStore(root))
        if tables(memory) != after or fingerprints(memory, after) != completed:
            raise RuntimeError("Initialization is not repeatable")
        if [row[0] for row in memory.execute("PRAGMA integrity_check")] != ["ok"]:
            raise RuntimeError("SQLite integrity check failed")
        if memory.execute("PRAGMA foreign_key_check").fetchone():
            raise RuntimeError("Inconsistent references")
        return {"ok": True, "in_memory": True, "workers_started": False, "original_tables": len(before),
                "added_tables": sorted(after-before), "preserved": True, "second_start_identical": True,
                "integrity": "ok", "foreign_keys": "ok"}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--database", required=True, type=Path)
    parser.add_argument("--release", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--memory-mib", type=int, default=256)
    args = parser.parse_args()
    release = args.release.resolve(strict=True)
    from build_runtime_release import verify_release

    manifest = verify_release(release)
    sys.path.insert(0, str(release))
    os.environ.pop("HIVE_DATABASE_URL", None)
    import hive
    if Path(hive.__file__).resolve() != release / "hive/__init__.py":
        raise RuntimeError("Imported a different release")
    data = verify(args.database, Path.cwd(), budget=args.memory_mib)
    data["release"] = manifest["release"]
    data["manifest_sha256"] = hashlib.sha256((release/"release.json").read_bytes()).hexdigest()
    with args.output.open("x", encoding="utf-8") as report:
        json.dump(data, report, indent=2)
    print(json.dumps(data))


if __name__ == "__main__":
    main()

