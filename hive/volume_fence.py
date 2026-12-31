"""A moving checkpoint shared by PostgreSQL and both RWX mount points.

The DB row chooses one of two fixed slots. Under its exclusive row lock a
writer replaces only the inactive slot on both volumes before alternating the
pointer. A partial filesystem write or failed commit cannot invalidate the
last committed checkpoint. Consumers take a shared lock only at the end of a
business transaction, never while doing model work or waiting on other nodes.
"""

from hashlib import sha256
import os
from pathlib import Path
import secrets
import uuid


SCHEMA = """
CREATE TABLE IF NOT EXISTS hive_storage_checkpoint (
    singleton INTEGER PRIMARY KEY CHECK(singleton=1),
    epoch BIGINT NOT NULL CHECK(epoch > 0),
    digest TEXT NOT NULL,
    rotated_at DOUBLE PRECISION NOT NULL
)
"""
_CURRENT = "SELECT epoch,digest,rotated_at FROM hive_storage_checkpoint WHERE singleton=1"
_CLOCK = "EXTRACT(EPOCH FROM clock_timestamp())"


class StorageDiverged(RuntimeError):
    """Operator-safe error; the filename, mount and key material stay private."""


class VolumeFence:
    def __init__(self, root: Path):
        self.directories = tuple(root / name / ".hive-checkpoint" for name in ("workspaces", "receipts"))

    def _verify(self, row):
        if not row:
            raise StorageDiverged("Shared storage checkpoint missing. Automatic reconstruction is disabled")
        try:
            for folder in self.directories:
                path = folder / str(row["epoch"] % 2)
                if path.is_symlink() or not path.is_file():
                    raise StorageDiverged("Shared storage checkpoint unavailable")
                with path.open("rb") as handle:
                    proof = handle.read(33)
                if len(proof) != 32 or sha256(proof).hexdigest() != row["digest"]:
                    raise StorageDiverged("Shared storage checkpoint differs from the database")
        except OSError:
            raise StorageDiverged("Could not read the shared storage checkpoint") from None
        return row["epoch"]

    def current(self, c):
        return self._verify(c.execute(_CURRENT + " FOR SHARE").fetchone())

    @staticmethod
    def _store(directory: Path, slot: str, value: bytes):
        # Each temporary path belongs to only this attempt. Never overwrite a
        # committed slot even if the previous owner's last transaction aborted.
        tmp = directory / (".pending-" + uuid.uuid4().hex)
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        try:
            with os.fdopen(fd, "wb") as handle:
                handle.write(value)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(tmp, directory / slot)
            if hasattr(os, "O_DIRECTORY"):
                fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY)
                try:
                    os.fsync(fd)
                finally:
                    os.close(fd)
        finally:
            tmp.unlink(missing_ok=True)

    def _prepare(self, epoch, *, first=False):
        value = secrets.token_bytes(32)
        digest = sha256(value).hexdigest()
        try:
            for directory in self.directories:
                if first:
                    directory.mkdir(exist_ok=True)
                self._store(directory, str(epoch % 2), value)
        except OSError:
            raise StorageDiverged("Could not write the shared storage checkpoint") from None
        self._verify({"epoch": epoch, "digest": digest})
        return digest

    def enroll(self, c, *, initialize):
        # Called only inside the deployment bootstrap transaction. A database
        # already on this version must never recreate a missing checkpoint.
        row = c.execute(_CURRENT + " FOR UPDATE").fetchone()
        enrolled = c.execute("SELECT 1 FROM schema_migrations WHERE version='volume-checkpoint-1'").fetchone()
        if row or not initialize or enrolled:
            return self._verify(row)
        digest = self._prepare(1, first=True)
        c.execute(f"""INSERT INTO hive_storage_checkpoint(singleton,epoch,digest,rotated_at)
                   VALUES(1,1,%s,{_CLOCK})""", (digest,))
        c.execute("INSERT INTO schema_migrations(version) VALUES('volume-checkpoint-1')")
        return 1

    def renew(self, c, interval):
        row = c.execute(_CURRENT + " FOR UPDATE").fetchone()
        epoch = self._verify(row)
        now = float(c.execute(f"SELECT {_CLOCK} AS t").fetchone()["t"])
        if now - row["rotated_at"] < interval:
            return epoch
        digest = self._prepare(epoch + 1)
        c.execute(f"""UPDATE hive_storage_checkpoint SET epoch=%s, digest=%s, rotated_at={_CLOCK}
                    WHERE singleton=1""", (epoch + 1, digest))
        return epoch + 1

