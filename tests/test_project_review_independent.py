"""Independent regressions for the current result closure of approved remedies."""
import pytest
import test_project_review as support

from hive.enterprise.permissions import AccessPolicy
from hive.enterprise.project_governance import HANDOFFS
from hive.enterprise.records import RECORDS
from hive.store import AccessError, ConflictError

decimal_case = support.decimal_case
decimal_pg_url = support.decimal_pg_url
execution = support.execution
governance = support.governance
project_cost = support.project_cost
review_case = support.review_case


@pytest.mark.parametrize("restriction", ["private", "field"])
def test_applied_review_checks_new_handoff_result_access_before_recovery(review_case, restriction):
    c = review_case
    c.calendar("2026-11-11")
    old = c.closed()
    source, _ = c.replacement(old)
    c.ack(source, "work:" + old.work["id"])
    applied, apply_body = c.apply(old, source)
    handoff = next(h for h in c.store.list(HANDOFFS, c.user)
                   if h["closeout_id"] == applied["closeout"]["id"])
    actual, material = c.delivery(old.project, actor=c.member)
    c.governance.handoff_action(c.member, handoff["id"], {
        "version": handoff["version"], "action": "complete", "material_id": material["id"],
        "result_record_id": actual["id"], "evidence": "替代接收人提交新的真实批准成果",
        "idempotency_key": "independent-new-result-completion"})

    if restriction == "private":
        c.store.update(RECORDS, actual["id"], c.user, {"scope": "private"})
    else:
        AccessPolicy(c.store).save(c.user, "deliverable", {
            "version": 0, "fields": {"acceptance": {"read": [{"type": "owner"}]}}})

    with c.store._read_snapshot() as connection:
        c.review._record(connection, c.user, old.package["deliverable_id"])
        with pytest.raises(AccessError):
            c.review._record(connection, c.user, actual["id"])
    with pytest.raises((AccessError, ConflictError)):
        c.review.command_status(c.user, old.project["id"], "review_apply", apply_body["idempotency_key"])
    with pytest.raises((AccessError, ConflictError)):
        c.review.apply(c.user, source["id"], apply_body)
    summary = c.review.read_summary(c.user, old.project["id"])
    assert summary["visibility"] == "restricted"
    assert not any(item["source_record_id"] == source["id"] and item.get("state") == "applied"
                   for item in summary["reviews"])


def test_adopt_completed_handoff_requires_the_new_responsible_persons_ack(review_case):
    c = review_case
    c.calendar("2026-11-11")
    old = c.closed()
    actual, material = c.delivery(old.project)
    handoff = old.handoffs[0]
    c.governance.handoff_action(c.member, handoff["id"], {
        "version": handoff["version"], "action": "complete", "material_id": material["id"],
        "result_record_id": actual["id"], "evidence": "原接收人完成真实批准成果",
        "idempotency_key": "independent-adopt-real-handoff"})
    old.handoffs = [c.store.get(HANDOFFS, handoff["id"], c.user)]
    receiver, _ = c.auth.register("independent-new-receiver@test.local", "new receiver password", "新接管人",
                                  invite_token=c.auth.invite(c.user))
    c.calendar("2026-11-12", member=receiver)
    target = c.new_target(old, package={**old.package, "deliverable_id": actual["id"],
        "assignee_id": receiver.user_id, "start_date": "2026-11-12", "end_date": "2026-11-12"})
    proposal = {"scope_impact": "真实交接成果由明确的新负责人接管", "cost_delta": "0", "currency": "CNY",
        "due_date_before": "2026-11-11", "due_date_after": "2026-11-12",
        "work_dispositions": [{"work_id": old.work["id"], "action": "adopt_handoff",
            "target_key": old.package["key"], "handoff_id": handoff["id"], "reason": "批准继承实际成果"}],
        "handoff_dispositions": [{"handoff_id": handoff["id"], "action": "preserve", "reason": "原回执保持"}]}
    source, _ = c.create_review(old, target, proposal=proposal)

    with pytest.raises((AccessError, ConflictError)):
        c.apply(old, source, target)
    c.ack(source, "work:" + old.work["id"], actor=receiver)
    applied, _ = c.apply(old, source, target)
    work = next(w for w in c.works(old.project) if w["plan_id"] == applied["plan"]["id"])
    assert work["state"] == "completed" and work["assignee_id"] == receiver.user_id
    assert work["completed_by"] == c.member.user_id
