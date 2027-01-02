"""Recover candidate findings from durable decisions without promoting them to verified facts."""

import json


def compact_findings(findings, max_bytes=6000):
    """Prioritize recent source-backed candidates without copying the entire journal."""
    result, seen_sources = [], set()
    for finding in sorted(findings, key=lambda row: (row["created_at"], row["decision_id"]), reverse=True):
        sources = set(finding.get("evidence", []))
        if sources and sources <= seen_sources:
            continue
        item = {key: finding.get(key) for key in ("statement", "evidence", "step", "decision_id")}
        if len(json.dumps([*result, item], ensure_ascii=False).encode()) > max_bytes:
            continue
        result.append(item)
        seen_sources.update(sources)
    return result


def history(store, principal, task):
    records, cursor = [], None
    while True:
        page = store.observe_universe(
            principal,
            task.get("root_id", task["id"]),
            kind="decisions",
            worker_id=task["id"],
            cursor=cursor,
            limit=500,
        )
        records.extend(page["records"]["decisions"])
        cursor = page["pages"]["decisions"]["next_cursor"]
        if not cursor:
            break
    findings = {}
    for record in sorted(records, key=lambda record: (record["created_at"], record["id"])):
        if record.get("status") == "rejected" or record.get("goal_version", 1) != task.get("goal_version", 1):
            continue
        progress = record.get("decision", {}).get("progress") or {}
        for finding in progress.get("findings", []):
            key = json.dumps(finding, sort_keys=True, ensure_ascii=False)
            findings[key] = {
                **finding,
                "decision_id": record["id"],
                "step": record.get("step"),
                "created_at": record["created_at"],
                "status": "not_verified",
            }
    return list(findings.values())
