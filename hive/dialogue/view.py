"""Small conversation projections. Sessions remain isolated even within one team."""

from __future__ import annotations

import json

from hive.enterprise.artifact_proofs import read_verified_artifact
from hive.store import AccessError, ConflictError, NotFoundError

from . import preferences
from .threads import brief, owned

_STATES = {
    "paused": "stopped",
    "cancelled": "cancelled",
    "blocked": "interrupted",
    "failed": "failed",
    "completed": "completed",
}
_BLOCKS = {
    "execution_budget": "The run reached its budget or cannot verify model pricing.",
    "external_write": "An operation needs reconciliation in the workspace.",
    "permission": "Check the active grant before continuing.",
}


def _predicate(store):
    return (
        "kind='tasks' AND tenant_id=? AND owner_id=? AND scope='private' AND "
        + store._json_text_field("chat_session")
        + "=?"
    )


def _rows(store, c, user, session_id, before_index, count):
    seq = "CAST(" + store._json_text_field("chat_index") + " AS INTEGER)"
    rows = c.execute(
        "SELECT id FROM documents WHERE "
        + _predicate(store)
        + " AND "
        + seq
        + "<? ORDER BY "
        + seq
        + " DESC LIMIT ?",
        (user.tenant_id, user.user_id, session_id, before_index, count),
    )
    ids = [r["id"] for r in rows]
    return [store._get(c, "tasks", identifier, user) for identifier in ids]


def _cursor(store, c, user, session_id):
    row = c.execute(
        "SELECT MAX(id) AS last FROM events WHERE tenant_id=? AND owner_id=? AND source_kind='tasks' "
        "AND task_id IN (SELECT id FROM documents WHERE " + _predicate(store) + ")",
        (user.tenant_id, user.user_id, user.tenant_id, user.user_id, session_id),
    ).fetchone()
    return row["last"] or 0


def cursor(store, user, session_id):
    with store._read_snapshot() as c:
        owned(store, c, user, session_id)
        return _cursor(store, c, user, session_id)


def _delivery(store, c, user, task):
    if task["chat_phase"] == "dialog":
        return task.get("chat_text", "")
    if task["status"] != "completed":
        return ""
    identifier = task.get("verified_artifact")
    if not identifier:
        raise ConflictError("No verified delivery.")
    proof = read_verified_artifact(store, c, user, task["id"], identifier)
    output = proof.output
    if isinstance(output, dict) and len(output) == 1:
        key, value = next(iter(output.items()))
        if key in {"answer", "content", "report", "result", "text", "markdown"} and isinstance(value, str):
            return value
    return json.dumps(output, ensure_ascii=False, indent=2)


def _work(store, c, user, task):
    rows = c.execute(
        "SELECT id FROM documents WHERE kind='tasks' AND tenant_id=? AND owner_id=? AND scope='private' AND "
        + store._json_text_field("root_id")
        + "=? ORDER BY created_at,id",
        (user.tenant_id, user.user_id, task["id"]),
    )
    workers, total, complete = [], 0, 0
    for row in list(rows):
        worker = store._get(c, "tasks", row["id"], user)
        if worker["status"] == "cancelled" and worker.get("cancellation_kind") == "replanned":
            continue
        total += 1
        complete += int(worker["status"] == "completed")
        if len(workers) < 20:
            workers.append(
                {
                    "id": worker["id"],
                    "title": worker["title"][:120],
                    "status": worker["status"],
                    "review": bool(worker.get("is_verifier")),
                }
            )
    return {
        "id": task["id"],
        "status": task["status"],
        "total": total,
        "done": complete,
        "workers": workers,
        "blocked_reason": task.get("blocked_reason"),
    }


def _pair(store, c, user, task):
    from hive.run_budget import summary

    seq, identifier = int(task["chat_index"]) * 2, task["id"]
    common = {"turn_id": identifier, "created_at": task["created_at"]}
    prompt = {
        **common,
        "id": "q-" + identifier,
        "role": "user",
        "content": task["goal"],
        "status": "completed",
        "sequence": seq - 1,
        "attachment_count": task.get("attachment_count", 0),
        "memory_action": task.get("memory_action"),
    }
    work = task.get("chat_phase") == "work"
    state = _STATES.get(
        task["status"], "waiting_task" if work else "streaming" if task.get("chat_text") else task["status"]
    )
    error = None
    if state == "interrupted":
        error = (
            task.get("chat_notice") or _BLOCKS.get(task.get("blocked_reason")) or "This run needs attention."
        )
    elif state in {"failed", "stopped", "cancelled"}:
        error = {
            "failed": "The run failed. Review the task details.",
            "stopped": "Stopped.",
            "cancelled": "Cancelled.",
        }[state]
    reply = {
        **common,
        "id": "a-" + identifier,
        "role": "assistant",
        "task_id": identifier,
        "mode": task["chat_mode"],
        "status": state,
        "sequence": seq,
        "content": "",
        "error": error,
        "budget": summary(task),
    }
    try:
        reply["content"] = _delivery(store, c, user, task)
        if work:
            reply["swarm"] = _work(store, c, user, task)
            ops = c.execute(
                "SELECT id FROM documents WHERE tenant_id=? AND owner_id=? AND kind='operations' "
                "AND task_id=? ORDER BY created_at DESC,id DESC LIMIT 12",
                (user.tenant_id, user.user_id, identifier),
            )
            calls = [store._get(c, "operations", row["id"], user) for row in list(ops)]
            reply["tools"] = [{"name": o["name"], "status": o["status"]} for o in reversed(calls)]
    except (AccessError, ConflictError, NotFoundError):
        reply.update(status="restricted", content="The verified result is unavailable.", tools=[], swarm=None)
    return prompt, reply


def snapshot(store, user, session_id, before=None):
    with store._read_snapshot() as c:
        session = owned(store, c, user, session_id)
        # A high-water mark is captured before projection, including on PostgreSQL.
        high = _cursor(store, c, user, session_id)
        upper = (before + 1) // 2 if before else session["count"] + 1
        rows = _rows(store, c, user, session_id, upper, 21)
        messages = [m for row in reversed(rows[:20]) for m in _pair(store, c, user, row)]
        return {
            "session": brief(user, session),
            "messages": messages,
            "cursor": high,
            "next_before": messages[0]["sequence"] if len(rows) > 20 else None,
        }


def context(store, user, task):
    """Retrieve bounded, permission-checked background. Exclude rejected or forgotten commands."""
    with store._read_snapshot() as c:
        session = owned(store, c, user, task["chat_session"])
        previous = _rows(store, c, user, session["id"], task["chat_index"], 12)
        history = []
        for row in previous:
            if row.get("memory_action") or row["status"] != "completed" or preferences.sensitive(row["goal"]):
                continue
            try:
                text = _delivery(store, c, user, row)
            except (AccessError, ConflictError, NotFoundError):
                continue
            if text:
                history.append((row["goal"][:1200], text[:1600]))
            if len(history) == 5:
                break
        return {
            "previous_exchanges": list(reversed(history)),
            "preferences": preferences.recall(store, c, user, task["goal"]),
        }
