"""Assistant context protections shared by task, artifact and file read paths."""

import json
from contextvars import ContextVar

from hive.identity import active_principal
from hive.platform_v1.authorization import AuthorizationService
from hive.platform_v1.contracts import PlatformContext, PlatformError
from hive.platform_v1.identity import IdentityService

_SOURCE_CHECKS = ContextVar("assistant_source_checks", default=frozenset())


def _sources_readable(store, principal, turn):
    refs = turn.get("reference_sources")
    if not refs:
        return True
    service = getattr(store, "_assistant_service", None)
    identity = (principal.tenant_id, principal.user_id, turn["id"])
    checked = _SOURCE_CHECKS.get()
    if service is None or identity in checked:
        return False
    marker = _SOURCE_CHECKS.set(checked | {identity})
    try:
        service.features.validate_context_sources(principal, refs)
        return True
    except (PlatformError, ValueError, PermissionError):
        return False
    except Exception as error:
        from hive.store import AccessError, NotFoundError

        if isinstance(error, (AccessError, NotFoundError)):
            return False
        raise
    finally:
        _SOURCE_CHECKS.reset(marker)


def validate_session_context(store, c, principal, session):
    active_principal(store, c, principal)
    if session["owner_id"] != principal.user_id or session["tenant_id"] != principal.tenant_id:
        return False
    context = session.get("context")
    if context:
        repository = getattr(store, "_assistant_platform_repository", None)
        if repository is None:
            return False
        try:
            current = IdentityService(repository).validate_context(PlatformContext(**context), c=c)
            AuthorizationService(repository).require(current, "ai:assistant", c=c)
        except (PlatformError, ValueError, TypeError):
            return False
    return True


def task_readable(store, c, principal, document):
    """Return None for ordinary work; False denies a protected read everywhere."""
    document = dict(document)
    if document.get("kind") == "assistant_skills" and document.get("learning_id"):
        from .learning import validate_skill_sources

        service = getattr(store, "_assistant_service", None)
        if service is None:
            return False
        try:
            validate_skill_sources(service, principal, document)
        except (PlatformError, ValueError, PermissionError):
            return False
        except Exception as error:
            from hive.store import AccessError, NotFoundError

            if isinstance(error, (AccessError, NotFoundError)):
                return False
            raise
    if document.get("reference_sources") and not _sources_readable(store, principal, document):
        return False
    task_id = document["id"] if document.get("kind") == "tasks" else document.get("task_id")
    if not task_id:
        return None
    visited = set()
    while task_id:
        if task_id in visited:
            return False
        visited.add(task_id)
        row = c.execute(
            "SELECT * FROM documents WHERE kind='tasks' AND id=? AND tenant_id=?",
            (task_id, principal.tenant_id),
        ).fetchone()
        if not row:
            return None
        task = store._document(row)
        session_id = task.get("assistant_session_id")
        if session_id:
            row = c.execute(
                "SELECT * FROM documents WHERE kind='assistant_sessions' AND id=? AND tenant_id=?",
                (session_id, principal.tenant_id),
            ).fetchone()
            if not row:
                return False
            if not validate_session_context(store, c, principal, store._document(row)):
                return False
            media_id = task.get("assistant_media_job_id")
            if media_id:
                media_row = c.execute(
                    "SELECT * FROM documents WHERE kind='assistant_media_jobs' AND id=? AND tenant_id=? AND owner_id=?",
                    (media_id, principal.tenant_id, principal.user_id),
                ).fetchone()
                if not media_row or not _sources_readable(store, principal, store._document(media_row)):
                    return False
            origin_turn = task.get("assistant_turn_id") or task.get("assistant_origin_turn_id")
            if origin_turn:
                turn_row = c.execute(
                    "SELECT * FROM documents WHERE kind='assistant_turns' AND id=? AND tenant_id=?",
                    (origin_turn, principal.tenant_id),
                ).fetchone()
                if turn_row and not _sources_readable(store, principal, store._document(turn_row)):
                    return False
            return True
        task_id = task.get("root_id") if task.get("root_id") != task_id else None
        task_id = task_id or task.get("parent_id")
    return None


def event_readable(store, c, principal, row):
    if row["source_kind"] == "assistant_sessions" and row["source_id"]:
        source = c.execute(
            "SELECT * FROM documents WHERE kind='assistant_sessions' AND id=? AND tenant_id=?",
            (row["source_id"], principal.tenant_id),
        ).fetchone()
        if not source or not validate_session_context(store, c, principal, store._document(source)):
            return False
        payload = json.loads(row["payload"])
        if payload.get("turn_id"):
            turn = c.execute(
                "SELECT * FROM documents WHERE kind='assistant_turns' AND id=? AND tenant_id=?",
                (payload["turn_id"], principal.tenant_id),
            ).fetchone()
            if turn and not _sources_readable(store, principal, store._document(turn)):
                return False
        return True
    if row["task_id"]:
        return task_readable(store, c, principal, {"task_id": row["task_id"]})
    return None
