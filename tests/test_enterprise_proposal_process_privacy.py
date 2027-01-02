"""Real native apply and authenticated manual review before parent-cache ACL tests."""
import json
from pathlib import Path

import pytest
from test_enterprise_proposal_tasks import (  # noqa: F401
    config_case,
    decimal_case,
    decimal_pg_url,
    forbidden_model,
    prepare_case,
    supplier_context,
)
from test_enterprise_proposal_worker import one
from test_enterprise_proposal_worker import worker_case as worker_fixture

from hive.enterprise.artifact_proofs import read_verified_artifact
from hive.enterprise.permissions import AccessPolicy
from hive.enterprise.processes import PROCESSES
from hive.enterprise.tool_review_waits import EnterpriseReviewWaits
from hive.store import AccessError, NotFoundError

worker_case = worker_fixture


def has_original_ai_bytes(value, output, summary):
    """Formal domain values alone are not an assertion of an AI output leak."""
    if isinstance(value, dict):
        return value == output or any(has_original_ai_bytes(item, output, summary) for item in value.values())
    if isinstance(value, list):
        return any(has_original_ai_bytes(item, output, summary) for item in value)
    return isinstance(value, str) and value == summary


def visible_events(store, user):
    result, after = [], 0
    while True:
        page = store.events(user, after=after, limit=1000)
        if not page:
            return result
        assert page[-1]["id"] > after
        result.extend(page)
        after = page[-1]["id"]


async def actual_applied_parent(c):
    assert c.client.get("/api/auth/me").status_code == 200
    for _ in range(4):
        row = await one(c)
    assert row["status"] == "waiting_review"
    source_review = c.processes.get(c.user, row["review_process_id"])
    approved = c.client.post(f"/api/enterprise/processes/{source_review['id']}/actions", json={
        "action": "approve", "version": source_review["version"],
        "comment": "Authenticated fixture owner checked the real original before application",
    })
    assert approved.status_code == 200, approved.text
    EnterpriseReviewWaits(c.store).tick()
    row = await one(c)
    assert row["status"] == "applied"
    assert [item["phase"] for item in row["history"]] == ["preview", "create", "attach", "submit", "apply"]
    task = c.store.get("tasks", c.task["id"], c.user)
    assert task["status"] == "completed" and task["enterprise_proposal_state"] == "applied"
    artifact = c.store.get("artifacts", task["verified_artifact"], c.user)
    fact = c.store.get(row["result_kind"], row["result_id"], c.user)
    assert fact["source_id"] == row["source_id"] and c.user.user_id in fact["actual_approval_actor_ids"]
    # This is the native parent consumer, not a forged Process.results update.
    c.processes.tick()
    parent = c.processes.get(c.user, c.adopted_process["id"])
    assert parent["current_node"] == "owner" and parent["status"] == "waiting_approval"
    assert parent["results"]["draft"]["business_outcome"]["status"] == "applied"
    assert parent["results"]["draft"]["output"] == artifact["output"]
    assert parent["results"]["draft"]["summary"] == artifact["summary"]
    # The parent has already advanced; this historical read cannot require
    # the old AI node to remain the current executable node.
    with c.store._read_snapshot() as connection:
        proof = read_verified_artifact(c.store, connection, c.user, task["id"], artifact["id"])
    assert proof.output == artifact["output"]
    assert artifact["summary"] and c.brain.calls == c.generation_calls
    return row, task, artifact, parent


@pytest.mark.asyncio
@pytest.mark.parametrize("worker_case", [("hybrid", "apply"), ("colony", "apply")], indirect=True)
@pytest.mark.parametrize("withdrawal", ["grant", "source_acl"])
async def test_parent_process_cannot_republish_cached_ai_bytes_after_current_authority_loss(worker_case, withdrawal):
    c = worker_case
    row, task, artifact, parent = await actual_applied_parent(c)
    output, summary = artifact["output"], artifact["summary"]
    detail_path = f"/api/enterprise/processes/{parent['id']}"
    before = c.client.get(detail_path)
    assert before.status_code == 200 and has_original_ai_bytes(before.json(), output, summary)
    events_before = visible_events(c.store, c.user)
    if withdrawal == "grant":
        c.store.update("grants", c.prep_grant["id"], c.user, {"revoked": True})
    else:
        source = c.records.get(c.user, row["source_id"])
        AccessPolicy(c.store).save(c.user, source["object_key"], {
            "version": 0, "actions": {}, "fields": {"supplier_data": {"read": []}},
        })
    # Positive controls: the actual protected Root and Artifact now deny a
    # normal caller. Trusted raw inspection is not substituted for user read.
    with pytest.raises(AccessError):
        c.store.get("tasks", task["id"], c.user)
    with pytest.raises(AccessError):
        c.store.get("artifacts", artifact["id"], c.user)
    assert c.client.get(f"/api/tasks/{task['id']}").status_code == 403
    assert c.client.get("/api/auth/me").status_code == 200
    surfaces = {}
    statuses = {}
    for name, path in [("http_detail", detail_path), ("http_list", "/api/enterprise/processes"), ("http_inbox", "/api/enterprise/inbox")]:
        response = c.client.get(path)
        statuses[name] = response.status_code
        assert response.status_code in {200, 403, 404}, response.text
        surfaces[name] = response.json() if response.status_code == 200 else None
    for name, read in [("store_get", lambda: c.store.get(PROCESSES, parent["id"], c.user)),
                       ("store_list", lambda: c.store.list(PROCESSES, c.user)),
                       ("store_query", lambda: c.store.query(PROCESSES, c.user, filters={}))]:
        try:
            surfaces[name] = read()
        except (AccessError, NotFoundError):
            surfaces[name] = None
    surfaces["store_events"] = visible_events(c.store, c.user)
    leaked = [name for name, value in surfaces.items() if has_original_ai_bytes(value, output, summary)]
    report = {
        "backend": type(c.store).__name__, "mode": c.mode, "withdrawal": withdrawal,
        "real_native_phases": [item["phase"] for item in row["history"]],
        "authenticated_manual_review": True, "root_and_artifact_normal_reads_denied": True,
        "http_statuses": statuses, "leaked_surfaces": leaked,
        "old_events_had_ai_bytes": has_original_ai_bytes(events_before, output, summary),
        "current_events_have_ai_bytes": has_original_ai_bytes(surfaces["store_events"], output, summary),
        "provider_calls_after_apply": c.brain.calls, "provider_calls_at_verified_handoff": c.generation_calls,
        "fake_completed_verified_or_approval_facts": False,
    }
    destination = Path(__file__).resolve().parents[1] / "output/proposal-process-privacy-review-v1"
    destination.mkdir(parents=True, exist_ok=True)
    (destination / f"observed-{type(c.store).__name__}-{c.mode}-{withdrawal}.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
    assert not leaked, "Protected AI bytes escaped via parent Process caches: " + ", ".join(leaked)
    fact_before = c.store.system_get(row["result_kind"], row["result_id"], c.user.tenant_id)
    # The saved version came from a real readable pre-withdrawal parent. No
    # worker is running and grant/field changes did not mutate this Process.
    cancelled = c.client.post(detail_path + "/actions", json={
        "action": "cancel", "version": parent["version"], "comment": "Owner stops the unreadable parent using metadata only",
    })
    assert cancelled.status_code == 200, cancelled.text
    assert cancelled.json()["status"] == "cancelled"
    assert not has_original_ai_bytes(cancelled.json(), output, summary)
    c.processes.tick()
    # Explicit trusted inspection proves cleanup and immutable domain facts;
    # it is not claimed as a user-readable surface after the withdrawal.
    stopped = c.store.system_get(PROCESSES, parent["id"], c.user.tenant_id)
    assert stopped["status"] == "cancelled" and not stopped.get("cancellation_pending")
    assert c.store.system_get("tasks", task["id"], c.user.tenant_id)["status"] == "completed"
    assert c.store.system_get(row["result_kind"], row["result_id"], c.user.tenant_id) == fact_before
    assert c.brain.calls == c.generation_calls
    report.update(historical_strong_read_after_parent_advance=True, owner_metadata_cancel_http_200=True,
                  cancel_response_has_ai_bytes=False, cancellation_pending_cleared=True,
                  applied_domain_fact_unchanged=True)
    (destination / f"observed-{type(c.store).__name__}-{c.mode}-{withdrawal}.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
