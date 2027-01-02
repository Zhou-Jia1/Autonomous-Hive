"""Read-only review of recorded project data. Evidence and report archives stay unopened."""

import json
from collections import Counter

from pydantic import BaseModel

from hive.store import NotFoundError

from .repository import ASSETS, CHECKS, EVIDENCE, FINDINGS, PROJECTS, REPORTS, RUNS


class CoverageCounts(BaseModel):
    total: int
    tested: int
    unreviewed: int
    passed: int
    observed: int
    failed: int
    skipped: int
    blocked: int


class RunCounts(BaseModel):
    total: int
    by_status: dict[str, int]


class FindingCounts(BaseModel):
    total: int
    pending_review: int
    without_evidence: int


class EvidenceCount(BaseModel):
    total: int


class ReportCounts(BaseModel):
    total: int
    project_wide: int
    completed_runs_without_run_report: int


class ReviewActivity(BaseModel):
    seq: int
    type: str
    created_at: str


class ProjectReviewSummary(BaseModel):
    project_id: str
    coverage: CoverageCounts
    runs: RunCounts
    findings: FindingCounts
    evidence: EvidenceCount
    reports: ReportCounts
    recent_activity: list[ReviewActivity]


def coverage_counts(asset_ids, check_ids, latest):
    """Count only current asset/check pairs, using the same latest receipts as the coverage graph."""
    assets = set(asset_ids)
    checks = set(check_ids)
    counts = Counter(
        record["status"] for (asset, check), record in latest.items() if asset in assets and check in checks
    )
    total = len(assets) * len(checks)
    return {
        "total": total,
        "tested": counts["passed"] + counts["observed"],
        "unreviewed": total - sum(counts.values()),
        **{key: counts[key] for key in ("passed", "observed", "failed", "skipped", "blocked")},
    }


# Limit activities to events issued by the review domain. Metadata and free-text event payloads are private.
REVIEW_EVENTS = tuple(
    "security." + event
    for event in (
        "project.created",
        "project.updated",
        "asset.added",
        "run.created",
        "run.claimed",
        "run.stop",
        "run.resume",
        "run.retest",
        "run.finished",
        "check.recorded",
        "finding.created",
        "finding.updated",
        "evidence.recorded",
        "report.created",
        "verification.completed",
        "goal.evaluated",
        "regression.compared",
    )
)
RUN_STATES = {"queued", "running", "stopped", "completed", "blocked", "failed", "cancelled"}


def review_summary(service, actor, project_id):
    with service.repo.read() as c:
        # The public summary cannot act as a directory of another member's private projects.
        visible = c.execute(
            "SELECT id FROM documents WHERE kind=? AND id=? AND tenant_id=? AND owner_id=? "
            "AND scope='private'",
            (PROJECTS, project_id, actor.tenant_id, actor.user_id),
        ).fetchone()
        if visible is None:
            raise NotFoundError("安全工作区对象不存在。")
        project = service.project(actor, project_id, c=c)
        text_field = service.store._json_text_field

        def records(kind, fields=(), *, chronological=False):
            # The column and JSON field names are fixed by the callers below.
            columns = ["id", *(f"{text_field(field)} AS {field}" for field in fields)]
            sql = (
                f"SELECT {','.join(columns)} FROM documents WHERE kind=? AND tenant_id=? AND owner_id=? "
                f"AND scope='private' AND {text_field('project_id')}=?"
            )
            if chronological:
                sql += " ORDER BY created_at,id"
            return c.execute(sql, (kind, actor.tenant_id, actor.user_id, project_id))

        assets = {r["id"] for r in records(ASSETS)}
        receipts = {
            (r["asset_id"], r["check_id"]): r
            for r in records(CHECKS, ("asset_id", "check_id", "status"), chronological=True)
        }
        coverage = coverage_counts(assets, project["allowed_checks"], receipts)

        runs = {
            r["id"]: r["status"] if r["status"] in RUN_STATES else "unknown"
            for r in records(RUNS, ("status",))
        }
        evidence_ids = {r["id"] for r in records(EVIDENCE)}
        total = pending = without_evidence = 0
        for row in records(FINDINGS, ("status", "evidence_ids")):
            total += 1
            pending += row["status"] == "open"
            refs = json.loads(row["evidence_ids"] or "[]")
            linked = isinstance(refs, list) and any(
                isinstance(ref, str) and ref in evidence_ids for ref in refs
            )
            without_evidence += not linked

        report_runs = [r["run_id"] for r in records(REPORTS, ("run_id",))]
        reported = set(report_runs)
        placeholders = ",".join("?" for _ in REVIEW_EVENTS)
        recent = c.execute(
            "SELECT id AS seq,event_type AS type,created_at FROM events "
            "WHERE tenant_id=? AND owner_id=? AND scope='private' AND source_kind=? AND source_id=? "
            f"AND event_type IN ({placeholders}) ORDER BY id DESC LIMIT 10",
            (actor.tenant_id, actor.user_id, PROJECTS, project_id, *REVIEW_EVENTS),
        )
        return {
            "project_id": project_id,
            "coverage": coverage,
            "runs": {"total": len(runs), "by_status": dict(Counter(runs.values()))},
            "findings": {"total": total, "pending_review": pending, "without_evidence": without_evidence},
            "evidence": {"total": len(evidence_ids)},
            "reports": {
                "total": len(report_runs),
                "project_wide": report_runs.count(None),
                "completed_runs_without_run_report": sum(
                    status == "completed" and run not in reported for run, status in runs.items()
                ),
            },
            "recent_activity": [dict(r) for r in recent],
        }
