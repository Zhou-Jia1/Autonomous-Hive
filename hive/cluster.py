"""Opt-in, fail-closed membership for a shared PostgreSQL and RWX deployment.

The node lease fences process writes. It supplements rather than replaces the
existing per-task lease epoch and the per-effect idempotency checks.
"""
from __future__ import annotations

from hashlib import sha256
import os
from pathlib import Path
import re
import secrets
import threading
import time
import uuid

import psycopg

from hive.auth import SecretVault
from hive.store import AccessError, ConflictError
from hive.volume_fence import SCHEMA as STORAGE_SCHEMA, StorageDiverged, VolumeFence

TTL = 30
RENEW_EVERY = 5
JOIN_TIMEOUT = 2 * RENEW_EVERY + 2
MAX_SKEW = 5
DB_NOW = "EXTRACT(EPOCH FROM clock_timestamp())"
NAMES = ("HIVE_CLUSTER_ID", "HIVE_NODE_ID", "HIVE_CLUSTER_BOOTSTRAP", "HIVE_CLUSTER_UPGRADE")
DDL = """
CREATE TABLE IF NOT EXISTS hive_deployment (
  singleton INTEGER PRIMARY KEY CHECK(singleton=1), cluster_id TEXT NOT NULL,
  release_sha TEXT NOT NULL, anchor_hash TEXT NOT NULL, vault_proof TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS hive_members (
  node_id TEXT PRIMARY KEY, instance_id TEXT NOT NULL UNIQUE,
  generation BIGINT NOT NULL, proof_hash TEXT NOT NULL, release_sha TEXT NOT NULL,
  expires_at DOUBLE PRECISION NOT NULL, heartbeat_at DOUBLE PRECISION NOT NULL
);
CREATE TABLE IF NOT EXISTS hive_volume_checks (
  instance_id TEXT PRIMARY KEY, expires_at DOUBLE PRECISION NOT NULL, verified_by TEXT
);
""" + STORAGE_SCHEMA


class ClusterError(RuntimeError):
    """Only non-secret operational messages are safe to display."""


def requested():
    return any(os.environ.get(name) for name in NAMES)


def release_digest():
    root = Path(__file__).resolve().parent
    result = sha256()
    for path in sorted(root.rglob("*"), key=lambda p: p.as_posix()):
        if path.suffix not in {".py", ".json"} or not path.is_file():
            continue
        result.update(path.relative_to(root).as_posix().encode() + b"\0")
        result.update(sha256(path.read_bytes()).digest())
    return result.hexdigest()


def _hash(data):
    return sha256(data).hexdigest()


def _write_new(path, data):
    with os.fdopen(os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "wb") as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())


def _now(c):
    db_time = float(c.execute(f"SELECT {DB_NOW} AS t").fetchone()["t"])
    if abs(db_time - time.time()) > MAX_SKEW:
        raise ClusterError("The node clock differs too much from database time. Synchronize the clocks first.")
    return db_time


class Membership:
    def __init__(self, store):
        self.store = store
        self.root = store.data_dir.resolve()
        self.volume = VolumeFence(self.root)
        self.node = os.environ.get("HIVE_NODE_ID", "")
        self.cluster = os.environ.get("HIVE_CLUSTER_ID", "")
        self.instance = uuid.uuid4().hex
        self.release = release_digest()
        self.stopping, self.fenced = threading.Event(), threading.Event()
        self.loop = threading.Thread(target=self._loop, name="hive-membership", daemon=True)
        self.paths = (self.root / "workspaces" / ".hive-members", self.root / "receipts" / ".hive-members")
        self.anchor = self.root / ".hive-volume"
        self.key = self.root / "vault.key"
        if not all(re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,62}", n) for n in (self.cluster, self.node)):
            raise ClusterError("Shared deployments require valid HIVE_CLUSTER_ID and HIVE_NODE_ID settings.")

    @classmethod
    def enroll(cls, store, c):
        # Called under the schema bootstrap advisory lock.
        deployment = c.execute("SELECT * FROM hive_deployment WHERE singleton=1 FOR UPDATE").fetchone()
        if not requested():
            if deployment:
                raise ClusterError("The database belongs to a cluster. Configure the node identity before startup.")
            return None
        member = cls(store)
        try:
            member._join(c, deployment)
            return member
        except Exception:
            member._cleanup()
            raise

    def _join(self, c, deployment):
        now = _now(c)
        initialize = not deployment
        if not deployment:
            if os.environ.get("HIVE_CLUSTER_BOOTSTRAP") != "1":
                raise ClusterError("No cluster registered. Initialize it once on the first node.")
            if c.execute("SELECT 1 FROM runtime_nodes WHERE expires_at>%s LIMIT 1", (now,)).fetchone():
                raise ClusterError("Drain unmanaged worker processes before starting managed workers.")
            if not self.key.exists() and c.execute("SELECT 1 FROM documents LIMIT 1").fetchone():
                raise ClusterError("Existing data detected. Cluster initialization requires the original key in this directory.")
            vault = SecretVault(self.root)
            if not self.anchor.exists():
                _write_new(self.anchor, secrets.token_bytes(32))
            anchor = self.anchor.read_bytes()
            if len(anchor) != 32:
                raise ClusterError("Invalid shared directory ID")
            deployment = {"cluster_id": self.cluster, "release_sha": self.release,
                          "anchor_hash": _hash(anchor), "vault_proof": vault.seal(self.cluster + ":" + anchor.hex())}
            c.execute("""INSERT INTO hive_deployment(singleton,cluster_id,release_sha,anchor_hash,vault_proof)
                         VALUES (1,%s,%s,%s,%s)""", tuple(deployment.values()))
            for directory in self.paths:
                directory.mkdir(parents=True, exist_ok=True)
                # Filesystem writes survive a failed DB commit. Permit a
                # retry only if it proves ownership of the original volume.
                marker = directory / "anchor"
                if not marker.exists():
                    _write_new(marker, anchor)
                elif marker.read_bytes() != anchor:
                    raise ClusterError("The shared volume is bound to a different data directory. Refusing to overwrite it.")
        if deployment["cluster_id"] != self.cluster:
            raise ClusterError("Node cluster ID does not match the database registration.")
        if not self.key.is_file() or not self.anchor.is_file():
            raise ClusterError("The shared directory or original key is missing. No local replacement was created.")
        self.anchor_hash = deployment["anchor_hash"]
        self.key_hash = _hash(self.key.read_bytes())
        self._check_volume()
        try:
            valid_key = SecretVault(self.root).open(deployment["vault_proof"]) == (
                self.cluster + ":" + self.anchor.read_bytes().hex())
        except (ValueError, AccessError):
            valid_key = False
        if not valid_key:
            raise ClusterError("The shared key does not match the database registration.")
        if deployment["release_sha"] != self.release:
            if os.environ.get("HIVE_CLUSTER_UPGRADE") != deployment["release_sha"]:
                raise ClusterError("Code digests differ. Nodes running different versions cannot take over tasks.")
            if c.execute("SELECT 1 FROM hive_members WHERE expires_at>%s LIMIT 1", (now,)).fetchone():
                raise ClusterError("Drain the cluster and stop all nodes before upgrading.")
            initialize = True
            c.execute("UPDATE hive_deployment SET release_sha=%s WHERE singleton=1", (self.release,))
        # Dynamic witnesses distinguish the live volume from a stale disk copy
        # containing the same vault key and static anchors.
        c.execute("DELETE FROM hive_volume_checks WHERE expires_at<=%s", (now,))
        peers = c.execute("""SELECT h.* FROM hive_members h WHERE h.expires_at>%s
            AND NOT EXISTS(SELECT 1 FROM hive_volume_checks v WHERE v.instance_id=h.instance_id)
            FOR SHARE OF h""", (now,)).fetchall()
        self.needs_witness = bool(peers)
        if not peers and c.execute("SELECT 1 FROM hive_volume_checks LIMIT 1").fetchone():
            raise ClusterError("Another node is checking the shared directory. Retry shortly.")
        for peer in peers:
            if peer["node_id"] == self.node:
                raise ClusterError("This node name still has a valid lease. Two processes cannot share a name.")
            self._check_witness(peer["instance_id"], peer["proof_hash"])
        challenge = secrets.token_bytes(32)
        for directory in self.paths:
            _write_new(directory / self.instance, challenge)
        self.proof_hash = _hash(challenge)
        self._check_witness(self.instance, self.proof_hash)
        now = _now(c)
        joined = c.execute("""INSERT INTO hive_members AS h
            (node_id,instance_id,generation,proof_hash,release_sha,heartbeat_at,expires_at)
            VALUES (%s,%s,1,%s,%s,%s,%s)
            ON CONFLICT(node_id) DO UPDATE SET instance_id=EXCLUDED.instance_id,
            generation=h.generation+1, proof_hash=EXCLUDED.proof_hash,release_sha=EXCLUDED.release_sha,
            heartbeat_at=EXCLUDED.heartbeat_at,expires_at=EXCLUDED.expires_at
            WHERE h.expires_at<=EXCLUDED.heartbeat_at RETURNING generation""",
            (self.node, self.instance, self.proof_hash, self.release, now, now + TTL)).fetchone()
        if not joined:
            raise ClusterError("Node lease conflict")
        self.generation = joined["generation"]
        if self.needs_witness:
            c.execute("INSERT INTO hive_volume_checks(instance_id,expires_at) VALUES(%s,%s)",
                      (self.instance, now + TTL))
        try:
            self.volume.enroll(c, initialize=initialize)
        except StorageDiverged as error:
            raise ClusterError(str(error)) from None

    def start(self):
        # Run after bootstrap commits: peers must see the pending challenge
        # without being blocked by our bootstrap or row locks.
        if self.needs_witness:
            deadline = time.monotonic() + JOIN_TIMEOUT
            while time.monotonic() < deadline:
                with self.store.pool.connection() as c:
                    verified = c.execute("""DELETE FROM hive_volume_checks v USING hive_members h
                        WHERE v.instance_id=%s AND h.instance_id=v.verified_by
                        AND LEAST(v.expires_at,h.expires_at)>""" + DB_NOW + " RETURNING v.instance_id",
                        (self.instance,)).fetchone()
                if verified:
                    break
                time.sleep(0.2)
            else:
                raise ClusterError("An online node could not confirm access to the shared workspace and receipt directory.")
        with self.store.pool.connection() as c, c.transaction():
            self.assert_current(c)
            self._check_checkpoint(c)
        self.loop.start()

    def _observe_joiners(self, c):
        checks = c.execute("""SELECT v.instance_id,h.proof_hash FROM hive_volume_checks v
            JOIN hive_members h ON h.instance_id=v.instance_id
            WHERE v.verified_by IS NULL AND v.instance_id<>%s
            AND LEAST(v.expires_at,h.expires_at)>""" + DB_NOW, (self.instance,)).fetchall()
        for row in checks:
            try:
                self._check_witness(row["instance_id"], row["proof_hash"])
            except ClusterError:
                # A bad mount on a joining node must not fence healthy nodes.
                continue
            c.execute("""UPDATE hive_volume_checks SET verified_by=%s
                      WHERE instance_id=%s AND verified_by IS NULL""", (self.instance, row["instance_id"]))

    def _check_volume(self):
        try:
            paths = [self.anchor, *(p / "anchor" for p in self.paths)]
            if (_hash(self.key.read_bytes()) == self.key_hash
                    and all(_hash(path.read_bytes()) == self.anchor_hash for path in paths)):
                return
        except OSError:
            pass
        raise ClusterError("The shared directory or key changed. Node writes have stopped.")

    def _check_witness(self, identifier, expected):
        try:
            if re.fullmatch("[a-f0-9]{32}", identifier) and all(
                    _hash((directory / identifier).read_bytes()) == expected for directory in self.paths):
                return
        except OSError:
            pass
        raise ClusterError("Nodes cannot read the same workspace and receipt directory.")

    def assert_current(self, c, *, commit=False):
        if self.fenced.is_set() or self.stopping.is_set():
            raise ConflictError("This node lost its cluster lease. Switch to an active node.")
        suffix = " FOR SHARE" if commit else ""
        valid = c.execute("""SELECT expires_at FROM hive_members WHERE node_id=%s AND instance_id=%s
            AND generation=%s AND release_sha=%s AND expires_at>""" + DB_NOW + suffix,
            (self.node, self.instance, self.generation, self.release)).fetchone()
        if not valid:
            self.fenced.set()
            raise ConflictError("Node lease invalid. Writes from the old process are blocked.")
        if commit:
            self._check_checkpoint(c)
            # A stalled mount can outlive the lease while we hold the row.
            if (self.fenced.is_set() or self.stopping.is_set() or
                    float(c.execute(f"SELECT {DB_NOW} AS t").fetchone()["t"]) >= valid["expires_at"]):
                self.fenced.set()
                raise ConflictError("The node lost its lease during the storage check. The write was rolled back.")

    def _check_checkpoint(self, c):
        try:
            # Release row locks server-side even if filesystem I/O stops returning.
            c.execute(f"SET LOCAL idle_in_transaction_session_timeout='{TTL}s'")
            return self.volume.current(c)
        except StorageDiverged as error:
            self.fenced.set()
            raise ConflictError(str(error)) from None

    def renew(self):
        if self.fenced.is_set() or self.stopping.is_set():
            raise ClusterError("A stopped node cannot resume writes on its own.")
        self._check_volume()
        self._check_witness(self.instance, self.proof_hash)
        with self.store.pool.connection() as c, c.transaction():
            c.execute("SET LOCAL lock_timeout='3s'")
            c.execute(f"SET LOCAL idle_in_transaction_session_timeout='{TTL}s'")
            now = _now(c)
            result = c.execute("""UPDATE hive_members SET heartbeat_at=%s,expires_at=%s
                    WHERE node_id=%s AND instance_id=%s AND generation=%s AND expires_at>""" + DB_NOW,
                    (now, now + TTL, self.node, self.instance, self.generation))
            if result.rowcount != 1:
                raise ClusterError("The node lease expired or was replaced.")
            try:
                self.volume.renew(c, RENEW_EVERY)
            except StorageDiverged as error:
                self.fenced.set()
                raise ClusterError(str(error)) from None
            self._observe_joiners(c)

    def _loop(self):
        while not self.stopping.wait(RENEW_EVERY):
            try:
                self.renew()
            except ClusterError:
                self.fenced.set()
                return
            except (psycopg.Error, TimeoutError):
                # Transient database errors can recover within the lease.
                # Writes still prove ownership against the DB on every commit.
                continue
            except Exception:
                self.fenced.set()
                return

    def _cleanup(self):
        for directory in self.paths:
            try:
                (directory / self.instance).unlink(missing_ok=True)
            except OSError:
                pass

    def close(self):
        if self.stopping.is_set():
            return
        self.stopping.set()
        if self.loop.ident is not None:
            self.loop.join(timeout=12)
        with self.store.pool.connection() as c, c.transaction():
            c.execute("UPDATE hive_members SET expires_at=0 WHERE node_id=%s AND instance_id=%s",
                      (self.node, self.instance))
            c.execute("DELETE FROM hive_volume_checks WHERE instance_id=%s", (self.instance,))
        self._cleanup()

    def status(self):
        with self.store.pool.connection() as c, c.transaction():
            self.assert_current(c)
            epoch = self._check_checkpoint(c)
            rows = c.execute("""SELECT node_id,generation,heartbeat_at,expires_at FROM hive_members h
                WHERE NOT EXISTS(SELECT 1 FROM hive_volume_checks v WHERE v.instance_id=h.instance_id)
                AND expires_at>""" + DB_NOW + " ORDER BY node_id").fetchall()
        return {"enabled": True, "cluster_id": self.cluster, "release_sha": self.release,
                "local_node": self.node, "lease_seconds": TTL, "members": rows,
                "storage_epoch": epoch, "storage_rotation_seconds": RENEW_EVERY}

