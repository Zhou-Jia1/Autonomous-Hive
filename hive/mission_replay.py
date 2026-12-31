"""Read-only mission replay over witnessed comb handoffs, never agent chat or prompts."""

from __future__ import annotations

import json
from typing import Any

from hive import swarm_publication as publication
from hive.comb import CANDIDATE, CELLS, CRITIQUE, FINDING, QUESTION, SEVERITY
from hive.store import AccessError, ConflictError

CLOSED = "colony.consensus.closed"
MAX_PAGE = 100
MAX_CURSOR = 2**63 - 1
# Only a transaction that names a real source can leave a replayable handoff.
# Exclude generic emit(), chatter, internal operations and unrelated doc.changed events.
_SOURCE = """FROM events WHERE tenant_id=? AND task_id=? AND source_kind=?
             AND owner_id=? AND scope=? AND event_type IN (?,?)"""


def _excerpt(text: str, size: int = 680) -> str:
    if not isinstance(text, str):
        raise TypeError("Invalid replay summary")
    return text if len(text) <= size else text[: size - 1] + "…"


def _handoff(cell: dict) -> dict:
    """Never copy a document wholesale. Mutable status would reveal the future."""
    kind = cell["type"]
    seed = cell["cell_protocol"] == publication.SEED_PROTOCOL
    frame = {
        "kind": "goal" if seed else kind,
        "cell": cell["id"],
        "summary": _excerpt(cell["text"]),
        "evidence_count": len(cell.get("evidence") or []),
    }
    if not seed:
        frame.update(worker=_excerpt(cell["author_handle"], 64), caste=_excerpt(cell["author_caste"], 32))
    if kind == CANDIDATE:
        frame.update(
            revision=cell["revision"],
            previous=cell.get("derived_from"),
            quorum=cell["quorum_snapshot"]["effective_quorum"],
            finding_count=len(cell.get("builds_on") or []),
        )
    elif kind == CRITIQUE:
        stance = cell["stance"]
        weight = cell["vote_snapshot"]["weight"]
        frame.update(
            candidate=cell["candidate_id"],
            revision=cell["candidate_revision"],
            stance=stance,
            lens=cell.get("lens"),
            severity=cell["severity"] if stance == "refute" else None,
            issues=[_excerpt(issue, 280) for issue in cell["issues"][:8]],
            weight=round(weight * (SEVERITY[cell["severity"]] if stance == "refute" else 1), 4),
        )
    elif kind == FINDING:
        frame.update(question=cell.get("question_id"), confidence=cell.get("confidence"))
    elif kind != QUESTION:
        raise ValueError("Unknown handoff")
    return frame


def _decision(store, c, actor, task, cell, event) -> dict:
    """Only a durable close can declare a verdict. Never guess from vote counts."""
    payload = json.loads(event["payload"])
    outcome = payload.get("outcome")
    if (
        cell["type"] != CANDIDATE
        or payload.get("id") != cell["id"]
        or outcome not in {"approved", "rejected"}
    ):
        raise ValueError("Invalid closure")
    if outcome == "approved":
        artifact = store._get(c, "artifacts", task.get("verified_artifact"), actor)
        consensus = artifact.get("consensus") or {}
        if (
            cell["status"] != "committed"
            or artifact["task_id"] != task["id"]
            or artifact.get("status") != "verified"
            or not artifact.get("colony")
            or artifact.get("goal_version") != task["goal_version"]
            or artifact.get("policy_version") != task["policy_version"]
            or consensus.get("candidate_id") != cell["id"]
            or consensus.get("revision") != cell["revision"]
            or consensus.get("quorum") != cell["quorum_snapshot"]["effective_quorum"]
            or any(consensus[k] != payload[k] for k in ("support", "refute"))
        ):
            raise ValueError("Unmatched publication")
    elif cell.get("status") not in {"refuted", "superseded"}:
        raise ValueError("Unmatched rejection")
    return {"kind": "decision", "candidate": cell["id"], "revision": cell["revision"], "outcome": outcome}


def mission_replay(
    store,
    actor,
    task_id: str,
    *,
    after: int = 0,
    through: int | None = None,
    snapshot: str | None = None,
    limit: int = 60,
) -> dict[str, Any]:
    """Page one goal generation with an immutable upper bound and live ACL checks.

    Source ids are local event ids here, not the PostgreSQL event-stream cursor.
    Replays must not publish pending delivery offsets. A count at the pinned bound
    detects a late transaction filling a gap; clients must restart on conflict.
    """
    if (
        type(limit) is not int
        or not 1 <= limit <= MAX_PAGE
        or type(after) is not int
        or not 0 <= after <= MAX_CURSOR
        or (through is not None and (type(through) is not int or not after <= through <= MAX_CURSOR))
        or (through is None) != (snapshot is None)
        or (after and through is None)
    ):
        raise ValueError("Invalid replay cursor or page size.")
    with store._read_snapshot() as c:
        actor = store._read_actor(c, actor)
        task = store._get(c, "tasks", task_id, actor)
        params = (
            actor.tenant_id,
            task_id,
            CELLS,
            task["owner_id"],
            task["scope"],
            publication.CELL_EVENT,
            CLOSED,
        )
        seen = c.execute(
            "SELECT COUNT(*) AS n, MAX(id) AS last_id " + _SOURCE + " AND id<=?",
            (*params, through if through is not None else MAX_CURSOR),
        ).fetchone()
        bound = seen["last_id"] or 0
        stamp = publication.stable_id(
            "replay-v1",
            actor.tenant_id,
            actor.user_id,
            task_id,
            task["scope"],
            task.get("goal_version"),
            task.get("policy_version"),
            publication.task_input_digest(task),
            bound,
            seen["n"],
        )
        if through is not None and (through != bound or snapshot != stamp):
            raise ConflictError("The task version or replay changed. Reload from the beginning.")
        rows = list(
            c.execute(
                "SELECT * " + _SOURCE + " AND id>? AND id<=? ORDER BY id LIMIT ?",
                (*params, after, bound, limit + 1),
            )
        )
        frames: list[dict] = []
        skipped = earlier = 0
        for row in rows[:limit]:
            if not store._event_readable(c, row, actor):
                continue
            try:
                cell = store._get(c, CELLS, row["source_id"], actor)
                if cell["task_id"] != task_id:
                    raise ValueError("Unmatched cell")
                if (cell.get("goal_version"), cell.get("policy_version")) != (
                    task.get("goal_version"),
                    task.get("policy_version"),
                ):
                    earlier += 1
                    continue
                publication._validate_cell(store, c, actor, task, cell)
                detail = (
                    _handoff(cell)
                    if row["event_type"] == publication.CELL_EVENT
                    else _decision(store, c, actor, task, cell, row)
                )
                frames.append({"seq": row["id"], "at": row["created_at"], **detail})
            except AccessError:
                raise
            except (KeyError, TypeError, IndexError, ValueError, AttributeError):
                # A damaged handoff must not produce a fabricated step or raw error text.
                skipped += 1
        return {
            "schema": "hive.replay.v1",
            "task": {
                "id": task_id,
                "title": _excerpt(task["title"], 200),
                "mode": task.get("mode"),
                "status": task["status"],
                "goal_version": task.get("goal_version"),
                "policy_version": task.get("policy_version"),
            },
            "frames": frames,
            "skipped": skipped,
            "earlier": earlier,
            "through": bound,
            "snapshot": stamp,
            "next_after": rows[limit - 1]["id"] if len(rows) > limit else None,
        }
