"""Permission-aware work queues for reviewing independent delivery evidence.

Transport and partner effects have independent states. A receiver can still see
its transport history when access to a source changes, but neither filtering
nor counting may reveal that source's downstream business result.
"""
from __future__ import annotations

from .authorization import ReadPermissions
from .contracts import PlatformError

GROUPS = frozenset({"all", "in_flight", "attention", "awaiting", "indexed", "partner",
                    "rejected", "superseded", "cancelled", "restricted"})
_PAGE = 400
_REVIEW = """SELECT d.event_id,d.state,d.attempts,d.due,d.created_at,d.updated_at,
                   e.topic,e.resource_id,e.source_version,e.company_id,e.dept_id,d.tenant_id,d.receiver_id,
                   r.outcome AS review_outcome,r.effect AS review_effect
    FROM platform_dispatch d
    JOIN platform_events e ON e.tenant_id=d.tenant_id AND e.event_id=d.event_id
    LEFT JOIN platform_receiver_results r ON r.tenant_id=d.tenant_id AND r.receiver_id=d.receiver_id
        AND r.event_id=d.event_id WHERE d.tenant_id=? AND d.receiver_id=?"""


def _group(row):
    if row["state"] in ("dead", "blocked"):
        return "attention"
    if row["state"] == "cancelled":
        return "cancelled"
    if row["state"] != "confirmed":
        return "in_flight"
    outcome = row["review_outcome"]
    if not outcome:
        return "awaiting"
    if outcome in ("superseded", "rejected"):
        return outcome
    if outcome == "applied":
        if row["review_effect"] == "metadata_index":
            return "indexed"
        if row["review_effect"] == "partner_record":
            return "partner"
    # Do not invent a successful delivery label for an unknown future effect.
    return "attention"


def review_page(receivers, c, ctx, receiver, view, limit, offset):
    """Compute exact authorized totals and an ordered page in the same snapshot.

    Scan narrow projections in fixed-size windows. The CLI's lightweight
    status call never enters this path. No statements, keys, event payloads or
    source bodies are included in the returned summaries.
    """
    if view not in GROUPS:
        raise PlatformError(422, "DELIVERY_VIEW", "未知的交付处理筛选条件")
    groups = dict.fromkeys(sorted(GROUPS), 0)
    scope = ReadPermissions(receivers.auth, ctx, c)
    ref = ctx.tenant_id, receiver["id"]
    after, page, permitted = (), [], set()
    while True:
        seek = " AND (d.updated_at<? OR (d.updated_at=? AND d.event_id>?))" if after else ""
        rows = c.execute(_REVIEW + seek + " ORDER BY d.updated_at DESC,d.event_id LIMIT ?",
                         (*ref, *after, _PAGE)).fetchall()
        if not rows:
            break
        visible = receivers._batch_permissions(c, ctx, receiver, rows, scope=scope)
        for row in rows:
            identifier = row["event_id"]
            group = _group(row) if identifier in visible else "restricted"
            groups["all"] += 1
            groups[group] += 1
            if (view == "all" or view == group) and offset < groups[view] <= offset + limit:
                page.append(row)
                if identifier in visible:
                    permitted.add(identifier)
        if len(rows) < _PAGE:
            break
        end = rows[-1]
        after = end["updated_at"], end["updated_at"], end["event_id"]
    return page, permitted, {"review": view, "review_counts": groups, "matched": groups[view]}

