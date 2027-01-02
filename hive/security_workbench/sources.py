"""Read-only security source upload; this never grants coding execution."""

import hashlib
import uuid
from pathlib import Path

from hive.coding.service import SOURCES
from hive.coding.sources import unpack_source
from hive.store import ConflictError

from .policy import current_grant
from .repository import stable


def upload_source(service, actor, content, name, grant_id, key=None):
    coding = service.runtime.tools.coding
    key = key or uuid.uuid4().hex
    if not isinstance(key, str) or not 1 <= len(key) <= 200:
        raise ValueError("源码上传幂等键须为1至200字。")
    identifier = stable("security-source", actor.tenant_id, actor.user_id, key)
    fingerprint = stable(hashlib.sha256(content).hexdigest(), name, grant_id)
    with service.repo.transaction() as c:
        actor = service.repo.admit(c, actor)
        current_grant(service.store, c, actor, grant_id, execute=True, tool="security.check.execute")
        service.repo.lock(c, actor, "source:" + identifier)
        previous = c.execute(
            "SELECT * FROM documents WHERE kind=? AND id=? AND tenant_id=?",
            (SOURCES, identifier, actor.tenant_id),
        ).fetchone()
        if previous:
            row = service.store._document(previous)
            if row.get("upload_fingerprint") != fingerprint:
                raise ConflictError("相同上传键已用于不同源码或授权。")
            if row.get("status") != "ready":
                raise ConflictError("原源码上传尚未就绪，请查看原请求。")
            return row
        row = service.store._create(
            c,
            SOURCES,
            {
                "name": Path(name).name[:200],
                "status": "importing",
                "purpose": "security_read_only",
                "upload_fingerprint": fingerprint,
            },
            actor,
            "private",
            None,
            identifier,
        )
    try:
        directory, facts = unpack_source(content, coding.source_directory(row))
        relative = directory.relative_to(coding.source_directory(row)).as_posix()
        with service.repo.transaction() as c:
            actor = service.repo.admit(c, actor)
            current_grant(service.store, c, actor, grant_id, execute=True, tool="security.check.execute")
            saved = service.store._get(c, SOURCES, row["id"], actor, write=True)
            return service.store._update(
                c, saved, actor, {**facts, "source_subdirectory": relative, "status": "ready"}
            )
    except Exception:
        # Preserve a failed immutable import receipt, without re-admitting effects.
        service.store.system_mutate(SOURCES, row["id"], actor.tenant_id, lambda current: {"status": "failed"})
        raise
