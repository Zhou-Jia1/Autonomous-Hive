"""Exercise two prospective nodes before enrolling them or starting any workers.

Both participants use HIVE_PREFLIGHT_DATABASE_URL (a dedicated test database
and role), and an existing data root with workspaces/ and receipts/ mounts.
No fallback to the business database, no dependency on the real vault. The
leader owns an isolated schema and private probe folders. No recursive delete.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import secrets
import socket
import sys
import time
from contextlib import ExitStack, contextmanager
from hashlib import sha256
from pathlib import Path

import psycopg
from psycopg import sql
from psycopg.rows import dict_row

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from hive.cluster import ClusterError, _now, release_digest
from hive.volume_fence import SCHEMA, StorageDiverged, VolumeFence


class PreflightError(RuntimeError):
    """Only constant reason codes may be emitted by the CLI."""


def require(condition, code):
    if not condition:
        raise PreflightError(code)


def fingerprint(run, value):
    return sha256((run + "\0" + value).encode("utf-8")).hexdigest()


def mounted(root, run):
    # Follow separately configured mount aliases, but never follow a link at
    # a probe leaf. The live .hive-checkpoint directories are never opened.
    v = VolumeFence(root)
    bases = [p.parent.resolve(strict=True) for p in v.directories]
    require(all(p.is_dir() for p in bases) and not bases[0].samefile(bases[1]), "mounts_not_distinct")
    v.directories = tuple(p / (".hive-pair-" + run) for p in bases)
    return v


def assert_markers(volume, run):
    for path, purpose in zip(volume.directories, ("workspaces", "receipts"), strict=True):
        require(path.is_dir() and path.resolve(strict=True) == path, "probe_mount_missing")
        marker = path / "purpose"
        require(marker.is_file() and marker.resolve(strict=True) == marker, "mount_role_missing")
        with marker.open("rb") as handle:
            require(handle.read(65) == fingerprint(run, purpose).encode("ascii"), "mount_role_mismatch")


def cleanup_folder(path, identity):
    require(path.resolve(strict=True) == path and os.path.samestat(path.stat(), identity),
            "probe_folder_changed")
    for name in ("purpose", "0", "1"):
        item = path / name
        if item.exists():
            require(item.is_file() and item.resolve(strict=True) == item, "probe_file_changed")
            item.unlink()
    path.rmdir()


def use_schema(c, schema):
    c.execute(sql.SQL("SET search_path TO {}").format(sql.Identifier(schema)))


def schema_id(c, name):
    row = c.execute("SELECT oid FROM pg_catalog.pg_namespace WHERE nspname=%s AND "
                    "nspowner=(SELECT oid FROM pg_catalog.pg_roles WHERE rolname=current_user)", (name,)).fetchone()
    require(row, "run_not_owned_or_missing")
    return row["oid"]


def remove_schema(c, name, oid):
    with c.transaction():
        require(schema_id(c, name) == oid, "run_schema_changed")
        for table in ("handoff", "hive_storage_checkpoint", "schema_migrations"):
            c.execute(sql.SQL("DROP TABLE {}.{}").format(sql.Identifier(name), sql.Identifier(table)))
        c.execute(sql.SQL("DROP SCHEMA {}").format(sql.Identifier(name)))


def host_tag(run):
    # Names may be aliases or containers. A different name is not physical
    # host attestation and is never reported as such.
    return fingerprint(run, socket.gethostname().strip().casefold())


def _clock(c, stats):
    a = time.time()
    try:
        db_time = _now(c)
    except ClusterError:
        raise PreflightError("database_clock_skew") from None
    b = time.time()
    stats["max_clock_offset_ms"] = max(stats["max_clock_offset_ms"], round(abs(db_time - (a + b) / 2) * 1000))


def _progress(c, deadline, stage):
    # Never keep a transaction or a row lock open while waiting for a peer.
    while time.monotonic() < deadline:
        row = c.execute("SELECT * FROM handoff WHERE id=1").fetchone()
        require(row and row["stage"] <= stage, "unexpected_stage")
        if row["stage"] == stage:
            return row
        time.sleep(0.1)
    raise PreflightError("peer_timeout")


@contextmanager
def initialize(c, schema, volume, run, release, same_host):
    with ExitStack() as owned:
        for folder, name in zip(volume.directories, ("workspaces", "receipts"), strict=True):
            folder.mkdir(mode=0o700, exist_ok=False)
            owned.callback(cleanup_folder, folder, folder.stat())
            with (folder / "purpose").open("xb") as out:
                out.write(fingerprint(run, name).encode("ascii"))
                out.flush()
                os.fsync(out.fileno())
        with c.transaction():
            c.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(schema)))
            use_schema(c, schema)
            oid = schema_id(c, schema)
            c.execute("CREATE TABLE schema_migrations(version text PRIMARY KEY)")
            c.execute(SCHEMA)
            c.execute("""CREATE TABLE handoff (
                id integer PRIMARY KEY CHECK(id=1), release text NOT NULL,
                leader text NOT NULL, peer text, allow_same boolean NOT NULL,
                stage integer NOT NULL, process integer NOT NULL)""")
            volume.enroll(c, initialize=True)
            c.execute("INSERT INTO handoff VALUES(1,%s,%s,NULL,%s,1,pg_backend_pid())",
                      (release, host_tag(run), same_host))
        owned.callback(remove_schema, c, schema, oid)
        yield


def _transfer(c, volume, run, stats, previous, *, rotate=True, join=False):
    # Stage ownership and import of the prior checkpoint must succeed atomically.
    # An interrupted write is allowed to leave an inactive slot, as in production.
    with c.transaction():
        row = c.execute("SELECT * FROM handoff WHERE id=1 FOR UPDATE").fetchone()
        require(row and row["stage"] == previous, "seat_already_taken")
        assert_markers(volume, run)
        epoch = volume.current(c)
        require(epoch == min(previous, 4), "unexpected_storage_epoch")
        if rotate:
            require(volume.renew(c, 0) == epoch + 1, "storage_rotation_failed")
        _clock(c, stats)
        changed = c.execute("""UPDATE handoff SET stage=stage+1,
                              peer=CASE WHEN %s THEN %s ELSE peer END
                              WHERE id=1 AND stage=%s""", (join, host_tag(run), previous))
        require(changed.rowcount == 1, "concurrent_transfer")
        stale = c.execute("UPDATE handoff SET stage=stage+1 WHERE id=1 AND stage=%s", (previous,))
        require(stale.rowcount == 0, "duplicate_transfer")
    stats["storage_epochs_read"].append(epoch)


def _leader(c, volume, run, stats, deadline, same_host, announce):
    with initialize(c, "hive_pair_" + run, volume, run, stats["release_sha"], same_host):
        announce({"state": "waiting", "run": run, "release_sha": stats["release_sha"]})
        row = _progress(c, deadline, 2)
        require(row["peer"] and (same_host or row["peer"] != row["leader"]), "same_node_name")
        stats["same_node_name"] = row["peer"] == row["leader"]
        _transfer(c, volume, run, stats, 2)
        _progress(c, deadline, 4)
        _transfer(c, volume, run, stats, 4, rotate=False)
        _progress(c, deadline, 6)
    stats.update(state="paired", cleaned=True)


def _peer(c, volume, run, stats, deadline, same_host):
    schema = "hive_pair_" + run
    schema_id(c, schema)
    use_schema(c, schema)
    row = _progress(c, deadline, 1)
    require(row["release"] == stats["release_sha"], "release_different")
    require(row["process"] != c.info.backend_pid, "session_not_independent")
    stats["same_node_name"] = row["leader"] == host_tag(run)
    require(not stats["same_node_name"] or (same_host and row["allow_same"]), "same_node_name")
    _transfer(c, volume, run, stats, 1, join=True)
    _progress(c, deadline, 3)
    _transfer(c, volume, run, stats, 3)
    _progress(c, deadline, 5)
    _transfer(c, volume, run, stats, 5, rotate=False)
    stats.update(state="witnessed")


def check(role, root, *, run_id=None, timeout=180, allow_same_host=False, announce=lambda _event: None):
    require(role in {"leader", "peer"} and 1 <= timeout <= 3600, "invalid_options")
    if role == "leader":
        require(run_id is None, "run_id_is_generated")
        run_id = secrets.token_hex(16)
    require(isinstance(run_id, str) and re.fullmatch("[0-9a-f]{32}", run_id), "invalid_run_id")
    dsn = os.environ.get("HIVE_PREFLIGHT_DATABASE_URL", "").strip()
    require(dsn, "dedicated_test_database_required")
    require(dsn != os.environ.get("HIVE_DATABASE_URL", "").strip(), "business_database_forbidden")
    # libpq also accepts a DSN containing only connection options, silently
    # falling back to an unrelated default database if no database is given.
    require(bool(psycopg.conninfo.conninfo_to_dict(dsn).get("dbname")), "test_database_name_required")
    start = time.monotonic()
    volume = mounted(root, run_id)
    stats = {"role": role, "run": run_id, "release_sha": release_digest(),
             "storage_epochs_read": [], "max_clock_offset_ms": 0,
             "physical_host_attested": False}
    with psycopg.connect(dsn, connect_timeout=6, autocommit=True, row_factory=dict_row) as c:
        c.execute("SET lock_timeout='3s'")
        c.execute("SET statement_timeout='8s'")
        c.execute("SET idle_in_transaction_session_timeout='15s'")
        require(not c.execute("SELECT pg_is_in_recovery() AS standby").fetchone()["standby"],
                "writable_database_required")
        _clock(c, stats)
        args = (c, volume, run_id, stats, start + timeout, allow_same_host)
        if role == "leader":
            _leader(*args, announce)
        else:
            _peer(*args)
    return {**stats, "elapsed_s": round(time.monotonic() - start, 3)}


def emit(event):
    print(json.dumps(event, sort_keys=True), flush=True)


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("role", choices=("leader", "peer"))
    p.add_argument("--data-dir", type=Path, required=True)
    p.add_argument("--run")
    p.add_argument("--timeout", type=int, default=180)
    p.add_argument("--allow-same-host", action="store_true", help="Loopback rehearsal on both participants")
    args = p.parse_args(argv)
    try:
        emit(check(args.role, args.data_dir, run_id=args.run, timeout=args.timeout,
                   allow_same_host=args.allow_same_host, announce=emit))
        return 0
    except PreflightError as exc:
        code = str(exc)
    except StorageDiverged:
        code = "storage_not_shared"
    except (psycopg.Error, ValueError):
        code = "database_error"
    except OSError:
        code = "mount_io_error"
    except Exception:  # noqa: BLE001 - CLI must never echo connection details or mount paths.
        code = "preflight_failed"
    emit({"state": "failed", "code": code})
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
