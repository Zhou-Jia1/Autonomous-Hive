"""Wire boundaries reject ambiguous approval instructions before persistence."""
from copy import deepcopy

import pytest
from pydantic import ValidationError

from hive.enterprise.project_review_models import AcknowledgeReview, ApplyReview, CreateReview


def request():
    return {"project_id": "project", "version": 1, "from_closeout_id": "closeout", "mode": "reopen",
            "target_plan_record_id": "new-plan", "reason": "明确固定复核依据", "idempotency_key": "review-command",
            "proposal": {"scope_impact": "明确批准范围", "cost_delta": "0", "currency": "CNY",
                "due_date_before": "2026-11-11", "due_date_after": "2026-11-12",
                "work_dispositions": [{"work_id": "old-work", "action": "redo", "target_key": "new-work",
                                       "reason": "明确重新执行"}]}}


@pytest.mark.parametrize("mutation", [
    "numeric_money", "bool_version", "missing_old_closeout", "missing_new_plan", "unknown_mode",
    "extra_authority", "duplicate_old_work", "duplicate_target", "invalid_day", "completed_claim",
    "drop_with_target", "adopt_without_fact", "redo_with_handoff", "replace_without_closeout",
])
def test_malformed_review_wire_contract_cannot_be_approved(mutation):
    body = request()
    proposal = body["proposal"]
    work = proposal["work_dispositions"][0]
    if mutation == "numeric_money":
        proposal["cost_delta"] = 0
    elif mutation == "bool_version":
        body["version"] = True
    elif mutation == "missing_old_closeout":
        body.pop("from_closeout_id")
    elif mutation == "missing_new_plan":
        body.pop("target_plan_record_id")
    elif mutation == "unknown_mode":
        body["mode"] = "unlock"
    elif mutation == "extra_authority":
        body["force"] = True
    elif mutation == "duplicate_old_work":
        proposal["work_dispositions"].append(deepcopy(work))
    elif mutation == "duplicate_target":
        proposal["work_dispositions"].append({**work, "work_id": "another-work"})
    elif mutation == "invalid_day":
        proposal["due_date_after"] = "2026-2-1"
    elif mutation == "completed_claim":
        work["action"] = "completed"
    elif mutation == "drop_with_target":
        work["action"] = "drop"
    elif mutation == "adopt_without_fact":
        work["action"] = "adopt_handoff"
    elif mutation == "redo_with_handoff":
        work["handoff_id"] = "unrelated-handoff"
    else:
        body["mode"] = "replace_closeout"
        body.pop("target_plan_record_id")
    with pytest.raises(ValidationError):
        CreateReview.model_validate(body)


@pytest.mark.parametrize("model,body", [
    (AcknowledgeReview, {"version": 1, "target_id": "handoff:h", "evidence": "本人接收", "idempotency_key": "ack", "assignee_id": "someone-else"}),
    (ApplyReview, {"version": 1, "project_version": True, "plan_version": 1, "idempotency_key": "apply"}),
    (ApplyReview, {"version": 1, "project_version": 1, "idempotency_key": "apply", "force": True}),
])
def test_ack_and_apply_cannot_override_current_identity_or_versions(model, body):
    with pytest.raises(ValidationError):
        model.model_validate(body)
