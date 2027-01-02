"""Review remedies exercise approved originals and persisted facts on SQLite/PG.

No test synthesizes a completed work item, an acceptance, or a handoff. The
shared fixture follows the public approval, evidence and closeout commands.
"""
import hashlib
import json
import uuid
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from copy import deepcopy
from pathlib import Path
from threading import Barrier
from types import SimpleNamespace

import pytest
from test_project_execution_governance import decimal_case as decimal_fixture
from test_project_execution_governance import decimal_pg_url as decimal_pg_fixture
from test_project_execution_governance import execution as execution_fixture
from test_project_execution_governance import governance as governance_fixture
from test_project_execution_governance import project_cost as cost_fixture

from hive.enterprise.apps import APP_BY_KEY
from hive.enterprise.permissions import AccessPolicy
from hive.enterprise.project_execution import HEADS, PLANS, RESERVATIONS, WORK_EVENTS, WORKS
from hive.enterprise.project_governance import CLOSEOUTS, HANDOFFS
from hive.enterprise.records import RECORDS
from hive.store import AccessError, ConflictError

decimal_case = decimal_fixture
decimal_pg_url = decimal_pg_fixture
project_cost = cost_fixture
execution = execution_fixture
governance = governance_fixture


@pytest.fixture
def review_case(governance):
    from hive.enterprise.project_review import ProjectReviewService

    c = governance
    c.records.install(c.user, APP_BY_KEY["project_review"])
    review = ProjectReviewService(c.store, c.service, c.governance, c.materials)

    def closed(*, completed=False, invalidate=False, funded=False, with_issue=False, handover_completed=False):
        project = c.funded_project()[0] if funded else c.project()
        package = c.package(project)
        plan = c.publish(project, c.source(project, [package]))[0]["plan"]
        work = next(w for w in c.works(project) if w["plan_id"] == plan["id"])
        actual = material = acceptance = None
        if completed:
            c.act(work, "start")
            actual, material = c.delivery(project)
            c.act(work, "complete", material=material, result_record=actual)
            acceptance = c.acceptance(project, actual, material)
        remaining = [] if completed and not handover_completed else [{"kind": "work", "id": work["id"],
            "assignee_id": c.member.user_id, "description": "本人接收实际剩余交付", "due_date": "2026-11-16"}]
        issue = c.issue(project) if with_issue else None
        if issue:
            remaining.append({"kind": "issue", "id": issue["id"], "assignee_id": c.member.user_id,
                              "description": "明确接收未解决问题", "due_date": "2026-11-16"})
        source = c.closeout(project, plan, complete=completed and not handover_completed,
                            acceptances=[acceptance] if acceptance and not handover_completed else [], remaining=remaining)
        for item in remaining:
            c.governance.accept_handoff(c.member, source["id"], {
                "version": c.current(source)["version"], "item_id": item["id"],
                "evidence": "本人确认后续交接责任", "idempotency_key": uuid.uuid4().hex})
        closeout = c.close(project, source)[0]["closeout"]
        if invalidate:
            c.cost_service.revenue.reverse(c.user, "acceptance", acceptance["id"], {
                "version": c.current(actual)["version"], "reason": "核验后确认原验收失效，保留事实待批准复核",
                "idempotency_key": uuid.uuid4().hex})
        handoffs = [h for h in c.store.list(HANDOFFS, c.user) if h["closeout_id"] == closeout["id"]]
        return SimpleNamespace(**locals())

    def new_target(old, *, day="2026-11-12", hours="4", approve=True, package=None):
        package = package or {**old.package, "start_date": day, "end_date": day, "daily_hours": hours}
        return c.source(old.project, [package], approve_source=approve)

    def create_review(old, target=None, *, mode="reopen", approve=True, work_action="redo",
                      handoff_action="transfer", assignee=None, proposal=None, key=None):
        assignee = assignee or c.member
        if proposal is None:
            proposal = {"scope_impact": "经批准范围不变，重新核验实际交付及后续责任", "cost_delta": "0", "currency": "CNY",
                "due_date_before": "2026-11-11", "due_date_after": "2026-11-12",
                "work_dispositions": [{"work_id": old.work["id"], "action": work_action,
                    **({"target_key": old.package["key"]} if work_action != "drop" else {}),
                    "reason": "明确保留或重新完成旧任务，不改原执行事实"}],
                "handoff_dispositions": [{"handoff_id": h["id"], "action": handoff_action,
                    **({"target_key": old.package["key"], "assignee_id": assignee.user_id}
                       if handoff_action == "transfer" else {}), "reason": "明确旧交接的后续处理"}
                    for h in old.handoffs]}
            if old.plan.get("funding_baseline_record_id"):
                proposal.update(baseline_from_id=old.plan["funding_baseline_record_id"],
                                baseline_to_id=old.plan["funding_baseline_record_id"])
        body = {"project_id": old.project["id"], "version": c.current(old.project)["version"],
                "from_closeout_id": old.closeout["id"], "mode": mode, "proposal": proposal,
                "reason": "原结项依据复核后须完成批准补救", "idempotency_key": key or uuid.uuid4().hex}
        if target:
            body["target_plan_record_id"] = target["id"]
        source = review.create(c.user, body)["record"]
        return (c.approve(source) if approve else source), body

    def ack(source, target, *, actor=None, key=None):
        body = {"version": c.current(source)["version"], "target_id": target,
                "evidence": "本人阅读新方案并确认承接职责", "idempotency_key": key or uuid.uuid4().hex}
        return review.acknowledge(actor or c.member, source["id"], body), body

    def acknowledge_all(old, source, *, actor=None):
        return [ack(source, "handoff:" + h["id"], actor=actor) for h in old.handoffs]

    def apply(old, source, target=None, *, key=None):
        body = {"version": c.current(source)["version"], "project_version": c.current(old.project)["version"],
                "idempotency_key": key or uuid.uuid4().hex}
        if target:
            body["plan_version"] = c.current(target)["version"]
        return review.apply(c.user, source["id"], body), body

    def frozen(old):
        facts = [(PLANS, old.plan), (WORKS, old.work), (CLOSEOUTS, old.closeout),
                 *[(HANDOFFS, h) for h in old.handoffs]]
        return {(kind, item["id"]): deepcopy(c.store.get(kind, item["id"], c.user)) for kind, item in facts}

    def assert_frozen(snapshot):
        assert all(c.store.get(kind, identifier, c.user) == original for (kind, identifier), original in snapshot.items())

    def head(project):
        return next(item for item in c.store.list(HEADS, c.user) if item["project_id"] == project["id"])

    def replacement(old, *, assignee=None, approve=True):
        assignee = assignee or c.member
        proposal = {"scope_impact": "核实原范围并更正明确后续接收人", "cost_delta": "0", "currency": "CNY",
            "due_date_before": "2026-11-11", "due_date_after": "2026-11-11", "work_dispositions": [],
            "handoff_dispositions": [{"handoff_id": h["id"], "action": "transfer",
                "assignee_id": assignee.user_id, "reason": "重新审批明确剩余职责及接收人"} for h in old.handoffs],
            "closeout": {"close_type": "handover", "acceptance_ids": [],
                "remaining": [{"kind": "work", "id": old.work["id"], "assignee_id": assignee.user_id,
                    "description": "经复核重新确认的未完交付", "due_date": "2026-11-18"}],
                "lessons": "新复核经验，完整保留旧结项经验", "summary": "更正后续接收职责"}}
        return create_review(old, mode="replace_closeout", proposal=proposal, approve=approve)

    return SimpleNamespace(**{**vars(c), **locals(), "governance": c.governance})


def test_invalidated_complete_closeout_still_blocks_the_original_publish_path(review_case):
    c = review_case
    c.calendar("2026-11-11", "2026-11-12")
    old = c.closed(completed=True, invalidate=True)
    before = c.frozen(old)
    target = c.new_target(old)
    change = c.create("project_change", {
        "project_id": old.project["id"], "from_plan_id": old.plan["id"], "to_plan_record_id": target["id"],
        "scope_impact": "普通批准计划变更不能重新开启冻结结项", "cost_delta": "0", "currency": "CNY",
        "due_date_before": "2026-11-11", "due_date_after": "2026-11-12", "reason": "普通变更路径须仍然封闭"})[0]
    with pytest.raises(ConflictError):
        c.publish(old.project, target, previous=old.plan, change=change)
    assert c.head(old.project)["state"] == "closed"
    c.assert_frozen(before)


def test_approved_review_reopens_only_after_explicit_recipient_ack_and_preserves_originals(review_case):
    c = review_case
    c.calendar("2026-11-11", "2026-11-12")
    old = c.closed()
    frozen = c.frozen(old)
    parent = deepcopy(c.current(old.project)["values"])
    target = c.new_target(old)
    source, _ = c.create_review(old, target)
    with pytest.raises(ConflictError):
        c.apply(old, source, target)
    assert c.head(old.project)["state"] == "closed"
    with pytest.raises(AccessError):
        c.ack(source, "handoff:" + old.handoffs[0]["id"], actor=c.user)
    c.acknowledge_all(old, source)
    source_versions = {"review": {"id": source["id"], "version": c.current(source)["version"]},
                       "target_plan": {"id": target["id"], "version": c.current(target)["version"]},
                       "project": {"id": old.project["id"], "version": c.current(old.project)["version"]}}
    applied, body = c.apply(old, source, target, key="approved-reopen")
    assert applied["plan"]["id"] != old.plan["id"]
    assert c.head(old.project)["current_plan_id"] == applied["plan"]["id"]
    assert c.head(old.project)["state"] == "active"
    assert c.review.apply(c.user, source["id"], body)["replayed"]
    assert c.current(old.project)["values"] == parent
    c.assert_frozen(frozen)
    # Preserve real fixture originals and exact after-images for the review
    # evidence report. These are isolated test facts, never production data.
    before = [snapshot for _, snapshot in sorted(frozen.items())]
    after = [c.store.get(kind, identifier, c.user) for kind, identifier in sorted(frozen)]
    def digest(value):
        return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True).encode()).hexdigest()
    artifact = Path(__file__).resolve().parents[1] / ".hive/diagnostics/enterprise-project-review-20261110"
    artifact.mkdir(parents=True, exist_ok=True)
    backend = "postgres" if getattr(c.store, "database_url", None) else "sqlite"
    (artifact / f"DOMAIN-original-snapshots-{backend}.json").write_text(json.dumps({
        "backend": backend, "fixture_database": str(c.store.data_dir), "source_versions_before_apply": source_versions,
        "old_facts_before": before, "old_facts_after": after, "before_sha256": digest(before),
        "after_sha256": digest(after), "new_plan_id": applied["plan"]["id"],
    }, ensure_ascii=False, indent=2), encoding="utf-8")


def test_no_capacity_review_apply_rolls_back_without_reopening_or_new_plan(review_case):
    c = review_case
    c.calendar("2026-11-11", "2026-11-12")
    old = c.closed()
    competitor = c.project()
    c.publish(competitor, c.source(competitor, [c.package(competitor, start="2026-11-12", hours="6")]))
    target = c.new_target(old, hours="4")
    source, _ = c.create_review(old, target)
    c.acknowledge_all(old, source)
    before = {kind: deepcopy(c.store.list(kind, c.user)) for kind in (PLANS, WORKS, HEADS, RESERVATIONS)}
    with pytest.raises(ConflictError):
        c.apply(old, source, target)
    assert all(c.store.list(kind, c.user) == saved for kind, saved in before.items())
    c.act(c.works(competitor)[0], "cancel")
    assert c.apply(old, source, target)[0]["plan"]


@pytest.mark.parametrize("unapproved", ["review", "target"])
def test_review_and_new_plan_both_require_completed_approval(review_case, unapproved):
    c = review_case
    c.calendar("2026-11-11", "2026-11-12")
    old = c.closed(completed=True)
    target = c.new_target(old, approve=unapproved != "target")
    with pytest.raises(ConflictError):
        source, _ = c.create_review(old, target, approve=unapproved != "review")
        c.apply(old, source, target)
    assert c.head(old.project)["state"] == "closed"


def test_apply_lost_response_recovers_one_durable_plan_and_full_body_identity(review_case, monkeypatch):
    from hive.enterprise.project_review import REVIEWS

    c = review_case
    c.calendar("2026-11-11", "2026-11-12")
    old = c.closed()
    target = c.new_target(old)
    source, _ = c.create_review(old, target)
    c.acknowledge_all(old, source)
    body = {"version": c.current(source)["version"], "project_version": c.current(old.project)["version"],
            "plan_version": c.current(target)["version"], "idempotency_key": "durable-review-reopen"}
    transaction = c.store._transaction

    @contextmanager
    def lost_response():
        with transaction() as connection:
            yield connection
        raise ConnectionError("response lost after durable COMMIT")

    with monkeypatch.context() as patch:
        patch.setattr(c.store, "_transaction", lost_response)
        with pytest.raises(ConnectionError, match="durable COMMIT"):
            c.review.apply(c.user, source["id"], body)
    replay = c.review.apply(c.user, source["id"], body)
    assert replay["replayed"]
    assert len([r for r in c.store.list(REVIEWS, c.user) if r["project_id"] == old.project["id"]]) == 1
    assert len([r for r in c.store.list(PLANS, c.user) if r["project_id"] == old.project["id"]]) == 2
    capacity = c.service.capacity(c.user, c.member.user_id, "2026-11-12", "2026-11-12", c.zone)
    assert capacity["days"][0]["occupied_hours"] == "4"
    for key in ("version", "project_version", "plan_version"):
        with pytest.raises(ConflictError):
            c.review.apply(c.user, source["id"], {**body, key: body[key] + 1})


@pytest.mark.parametrize("restriction", ["private", "field", "domain"])
def test_current_access_and_domain_rechecked_after_approval_before_atomic_apply(review_case, restriction):
    c = review_case
    c.calendar("2026-11-11", "2026-11-12")
    old = c.closed()
    target = c.new_target(old)
    source, _ = c.create_review(old, target)
    c.acknowledge_all(old, source)
    if restriction == "private":
        c.store.update(RECORDS, target["id"], c.user, {"scope": "private"})
    elif restriction == "field":
        AccessPolicy(c.store).save(c.user, "project_review", {"version": 0, "fields": {"proposal": {"read": []}}})
    else:
        AccessPolicy(c.store).save(c.user, "project", {"version": 0, "actions": {"domain": []}})
    with pytest.raises((AccessError, ConflictError)):
        c.apply(old, source, target)
    assert c.head(old.project)["state"] == "closed"


def test_standard_record_cannot_forge_an_approved_review_proposal(review_case):
    c = review_case
    c.calendar("2026-11-11", "2026-11-12")
    old = c.closed()
    target = c.new_target(old)
    source, _ = c.create_review(old, target)
    c.acknowledge_all(old, source)
    current = c.current(source)
    # Trusted corruption probe: approval status alone cannot authenticate a
    # source body that differs from the exact proposal reviewers approved.
    c.store.update(RECORDS, source["id"], c.user, {
        "values": {**current["values"], "reason": "篡改原批准复核内容"}})
    with pytest.raises(ConflictError):
        c.apply(old, source, target)
    assert c.head(old.project)["state"] == "closed"


def test_completed_work_redo_after_acceptance_reversal_preserves_the_original_receipt(review_case):
    from hive.enterprise.revenue_base import ACCEPTANCES

    c = review_case
    c.calendar("2026-11-11", "2026-11-12")
    old = c.closed(completed=True, invalidate=True, funded=True)
    frozen = c.frozen(old)
    receipts = deepcopy(c.store.list(WORK_EVENTS, c.user))
    acceptance = deepcopy(c.store.get(ACCEPTANCES, old.acceptance["id"], c.user))
    target = c.new_target(old)
    source, _ = c.create_review(old, target, work_action="redo")
    applied, _ = c.apply(old, source, target)
    new = next(w for w in c.works(old.project) if w["plan_id"] == applied["plan"]["id"])
    assert new["state"] in {"pending", "ready"}
    assert not new.get("actual_deliverable_id") and not new.get("actual_material_id")
    assert c.store.list(WORK_EVENTS, c.user) == receipts
    assert c.store.get(ACCEPTANCES, old.acceptance["id"], c.user) == acceptance
    c.assert_frozen(frozen)
    summary = c.service.summary(c.user, old.project["id"])
    original = next(item for item in summary["governance"]["closeouts"] if item["id"] == old.closeout["id"])
    assert original["basis_valid"] is False
    artifact = Path(__file__).resolve().parents[1] / ".hive/diagnostics/enterprise-project-review-20261110"
    artifact.mkdir(parents=True, exist_ok=True)
    backend = "postgres" if getattr(c.store, "database_url", None) else "sqlite"
    before = {"facts": [snapshot for _, snapshot in sorted(frozen.items())],
              "work_receipts": receipts, "acceptance": acceptance}
    after = {"facts": [c.store.get(kind, identifier, c.user) for kind, identifier in sorted(frozen)],
             "work_receipts": c.store.list(WORK_EVENTS, c.user),
             "acceptance": c.store.get(ACCEPTANCES, old.acceptance["id"], c.user)}
    (artifact / f"DOMAIN-completed-receipts-{backend}.json").write_text(json.dumps({
        "backend": backend, "review_source_id": source["id"], "review_source_version": c.current(source)["version"],
        "old_facts_before": before, "old_facts_after": after,
        "before_sha256": hashlib.sha256(json.dumps(before, sort_keys=True).encode()).hexdigest(),
        "after_sha256": hashlib.sha256(json.dumps(after, sort_keys=True).encode()).hexdigest(),
        "new_work_id": new["id"], "new_work_state": new["state"], "old_closeout_basis_valid": original["basis_valid"],
    }, ensure_ascii=False, indent=2), encoding="utf-8")


def test_committed_review_recovery_rechecks_current_permissions(review_case):
    c = review_case
    c.calendar("2026-11-11", "2026-11-12")
    old = c.closed()
    target = c.new_target(old)
    source, _ = c.create_review(old, target)
    c.acknowledge_all(old, source)
    _, body = c.apply(old, source, target)
    AccessPolicy(c.store).save(c.user, "project_review", {"version": 0, "actions": {"domain": []}})
    before = deepcopy(c.store.list(RESERVATIONS, c.user))
    with pytest.raises(AccessError):
        c.review.apply(c.user, source["id"], body)
    assert c.store.list(RESERVATIONS, c.user) == before


def test_create_review_command_fingerprints_include_versions_and_complete_proposal(review_case):
    c = review_case
    c.calendar("2026-11-11", "2026-11-12")
    old = c.closed()
    target = c.new_target(old)
    source, body = c.create_review(old, target, approve=False, key="create-review-identity")
    replay = c.review.create(c.user, body)
    assert replay["replayed"] and replay["record"]["id"] == source["id"]
    for altered in ({**body, "version": body["version"] + 1}, {**body, "reason": body["reason"] + "更正"},
                    {**body, "proposal": {**body["proposal"], "scope_impact": "不一样的范围"}}):
        with pytest.raises(ConflictError):
            c.review.create(c.user, altered)


def test_suspension_and_reenable_require_a_new_recipient_acknowledgement_generation(review_case):
    c = review_case
    c.calendar("2026-11-11", "2026-11-12")
    old = c.closed()
    target = c.new_target(old)
    source, _ = c.create_review(old, target)
    c.acknowledge_all(old, source)
    disabled = c.auth.set_member_status(c.user, c.member.user_id, {
        "version": 0, "enabled": False, "reason": "接收人在复核执行前暂停"})
    with pytest.raises((AccessError, ConflictError)):
        c.apply(old, source, target)
    c.auth.set_member_status(c.user, c.member.user_id, {
        "version": disabled["version"], "enabled": True, "reason": "重新启用须本人重新确认"})
    with pytest.raises((AccessError, ConflictError)):
        c.apply(old, source, target)
    current_member, _ = c.auth.login("cost-member@test.local", "project cost password")
    c.acknowledge_all(old, source, actor=current_member)
    assert c.apply(old, source, target)[0]["plan"]


def test_replacement_closeout_requires_new_assignee_confirmation_and_freezes_old_handoff(review_case):
    c = review_case
    c.calendar("2026-11-11")
    old = c.closed()
    frozen = c.frozen(old)
    receiver, _ = c.auth.register("new-project-review-receiver@test.local", "review receiver password", "新接收人",
                                 invite_token=c.auth.invite(c.user))
    source, _ = c.replacement(old, assignee=receiver)
    with pytest.raises(ConflictError):
        c.apply(old, source)
    with pytest.raises(AccessError):
        c.ack(source, "work:" + old.work["id"], actor=c.member)
    c.ack(source, "work:" + old.work["id"], actor=receiver)
    applied, body = c.apply(old, source, key="replacement-closeout")
    assert applied["closeout"]["id"] != old.closeout["id"]
    assert applied["closeout"]["state"] == "closed"
    assert c.head(old.project)["state"] == "closed"
    assert len([p for p in c.store.list(PLANS, c.user) if p["project_id"] == old.project["id"]]) == 1
    assert c.review.apply(c.user, source["id"], body)["replayed"]
    c.assert_frozen(frozen)
    actual, material = c.delivery(old.project)
    with pytest.raises((AccessError, ConflictError)):
        c.governance.handoff_action(c.member, old.handoffs[0]["id"], {
            "version": old.handoffs[0]["version"], "action": "complete", "material_id": material["id"],
            "result_record_id": actual["id"], "evidence": "旧接收人不能继续改写已替代后续交接",
            "idempotency_key": "old-replaced-handoff"})
    c.assert_frozen(frozen)


def test_real_completed_handoff_is_adopted_without_fabricating_a_second_work_receipt(review_case):
    c = review_case
    c.calendar("2026-11-11", "2026-11-12")
    old = c.closed()
    actual, material = c.delivery(old.project)
    handoff = old.handoffs[0]
    c.governance.handoff_action(c.member, handoff["id"], {
        "version": handoff["version"], "action": "complete", "material_id": material["id"],
        "result_record_id": actual["id"], "evidence": "本人提交结项后真实新成果及磁盘文件", "idempotency_key": "real-handoff-result"})
    old.handoffs = [c.store.get(HANDOFFS, handoff["id"], c.user)]
    frozen = c.frozen(old)
    receipts = deepcopy(c.store.list(WORK_EVENTS, c.user))
    target = c.new_target(old, package={**old.package, "deliverable_id": actual["id"],
        "start_date": "2026-11-12", "end_date": "2026-11-12"})
    proposal = {"scope_impact": "继承明确真实交接成果，范围不变", "cost_delta": "0", "currency": "CNY",
        "due_date_before": "2026-11-11", "due_date_after": "2026-11-12",
        "work_dispositions": [{"work_id": old.work["id"], "action": "adopt_handoff",
            "target_key": old.package["key"], "handoff_id": handoff["id"], "reason": "明确继承真实成果及原文件"}],
        "handoff_dispositions": [{"handoff_id": handoff["id"], "action": "preserve", "reason": "保留已完成交接"}]}
    source, _ = c.create_review(old, target, proposal=proposal)
    applied, _ = c.apply(old, source, target)
    new = next(w for w in c.works(old.project) if w["plan_id"] == applied["plan"]["id"])
    assert new["state"] == "completed" and new["actual_deliverable_id"] == actual["id"]
    assert new["actual_material_id"] == material["id"]
    assert c.store.list(WORK_EVENTS, c.user) == receipts
    capacity = c.service.capacity(c.user, c.member.user_id, "2026-11-12", "2026-11-12", c.zone)
    assert capacity["days"][0]["occupied_hours"] == "0"
    c.assert_frozen(frozen)


@pytest.mark.parametrize("accepted_actual", [True, False])
def test_replace_complete_acceptance_must_match_the_real_inherited_handoff_result(review_case, accepted_actual):
    c = review_case
    c.calendar("2026-11-11")
    old = c.closed()
    actual, material = c.delivery(old.project)
    handoff = old.handoffs[0]
    c.governance.handoff_action(c.member, handoff["id"], {
        "version": handoff["version"], "action": "complete", "material_id": material["id"],
        "result_record_id": actual["id"], "evidence": "本人提交真实补充成果", "idempotency_key": "closeout-adopt-result"})
    old.handoffs = [c.store.get(HANDOFFS, handoff["id"], c.user)]
    chosen = actual if accepted_actual else c.current({"id": old.package["deliverable_id"]})
    chosen_material = material if accepted_actual else c.materials.list(c.user, chosen["id"])[0]
    accepted = c.acceptance(old.project, chosen, chosen_material)
    proposal = {"scope_impact": "实际交接成果通过验收后明确补充结项", "cost_delta": "0", "currency": "CNY",
        "due_date_before": "2026-11-11", "due_date_after": "2026-11-11",
        "work_dispositions": [{"work_id": old.work["id"], "action": "adopt_handoff",
            "target_key": old.package["key"], "handoff_id": handoff["id"], "reason": "明确继承真实成果及原文件"}],
        "handoff_dispositions": [{"handoff_id": handoff["id"], "action": "preserve", "reason": "保留已完成交接"}],
        "closeout": {"close_type": "complete", "acceptance_ids": [accepted["id"]], "remaining": [],
            "lessons": "补充真实验收后结项的经验", "summary": "全部工作实际验收完成"}}
    if accepted_actual:
        source, _ = c.create_review(old, mode="replace_closeout", proposal=proposal)
        assert c.apply(old, source)[0]["closeout"]["state"] == "closed"
    else:
        with pytest.raises((ConflictError, ValueError)):
            source, _ = c.create_review(old, mode="replace_closeout", proposal=proposal)
            c.apply(old, source)


def test_financial_originals_need_current_read_access_without_financial_domain_authority(review_case):
    c = review_case
    c.calendar("2026-11-11", "2026-11-12")
    old = c.closed(completed=True, invalidate=True, funded=True)
    target = c.new_target(old)
    for object_key in ("budget_plan", "project_baseline", "customer", "contract", "contract_obligation"):
        AccessPolicy(c.store).save(c.user, object_key, {"version": 0, "actions": {"domain": []}})
    source, _ = c.create_review(old, target)
    assert c.apply(old, source, target)[0]["plan"]


def test_restricted_actual_result_is_hidden_from_review_reads_and_command_recovery(review_case):
    c = review_case
    c.calendar("2026-11-11", "2026-11-12")
    old = c.closed(completed=True)
    target = c.new_target(old)
    source, _ = c.create_review(old, target)
    _, body = c.apply(old, source, target)
    c.store.update(RECORDS, old.actual["id"], c.user, {"scope": "private"})
    restricted = c.review.read_summary(c.member, old.project["id"])
    assert old.actual["id"] not in str(restricted) and old.material["id"] not in str(restricted)
    with pytest.raises((AccessError, ConflictError)):
        c.review.apply(c.user, source["id"], body)


@pytest.mark.parametrize("decimal_case", ["postgres"], indirect=True)
def test_postgres_review_read_projection_does_not_lock_its_historical_sources(review_case):
    c = review_case
    c.calendar("2026-11-11")
    old = c.closed()
    source, _ = c.replacement(old)
    with ThreadPoolExecutor(max_workers=1) as pool, c.store._transaction() as connection:
        c.store._get(connection, RECORDS, source["id"], c.user, write=True)
        result = pool.submit(c.review.read_summary, c.user, old.project["id"]).result(timeout=8)
        assert source["id"] in str(result)


def test_review_summary_and_command_status_routes_expose_real_ack_and_apply_results(review_case):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from hive.enterprise.project_review import install_project_review_routes

    c = review_case
    c.calendar("2026-11-11")
    old = c.closed()
    source, create_body = c.replacement(old)
    actor = [c.user]
    app = FastAPI()
    install_project_review_routes(app, c.store, lambda: actor[0], c.service, c.governance, c.materials, c.review)
    with TestClient(app) as client:
        created = client.post("/api/enterprise/project-reviews", json=create_body)
        assert created.status_code == 200 and created.json()["replayed"]
        assert created.json()["record"]["id"] == source["id"]
        response = client.get("/api/enterprise/project-reviews/summary", params={"record_id": old.project["id"]})
        assert response.status_code == 200 and source["id"] in response.text
        actor[0] = c.member
        acknowledged = client.post(f"/api/enterprise/project-reviews/{source['id']}/acknowledgements", json={
            "version": c.current(source)["version"], "target_id": "work:" + old.work["id"],
            "evidence": "本人通过真实接口确认新接收任务", "idempotency_key": "review-api-ack"})
        assert acknowledged.status_code == 200
        assert acknowledged.json()["acknowledgement"]["assignee_id"] == c.member.user_id
        actor[0] = c.user
        body = {"version": c.current(source)["version"], "project_version": c.current(old.project)["version"],
                "idempotency_key": "review-api-apply"}
        applied = client.post(f"/api/enterprise/project-reviews/{source['id']}/apply", json=body)
        assert applied.status_code == 200 and applied.json()["closeout"]["state"] == "closed"
        recovered = client.get("/api/enterprise/project-reviews/command-status", params={
            "record_id": old.project["id"], "action": "review_apply", "idempotency_key": body["idempotency_key"]})
        assert recovered.status_code == 200 and recovered.json()["found"] and recovered.json()["replayed"]


def test_new_replacement_handoff_can_complete_real_delivery_and_receive_a_later_approved_closeout(review_case):
    c = review_case
    c.calendar("2026-11-11")
    old = c.closed()
    original = c.frozen(old)
    source, _ = c.replacement(old)
    c.ack(source, "work:" + old.work["id"])
    first, _ = c.apply(old, source)
    new_handoff = next(h for h in c.store.list(HANDOFFS, c.user) if h["closeout_id"] == first["closeout"]["id"])
    actual, material = c.delivery(old.project)
    completed = c.governance.handoff_action(c.member, new_handoff["id"], {
        "version": new_handoff["version"], "action": "complete", "material_id": material["id"],
        "result_record_id": actual["id"], "evidence": "新结项明确接收人产出真实成果",
        "idempotency_key": "new-handoff-real-complete"})["handoff"]
    assert completed["state"] == "completed"
    accepted = c.acceptance(old.project, actual, material)
    successor = SimpleNamespace(**{**vars(old), "closeout": first["closeout"],
                                  "handoffs": [c.store.get(HANDOFFS, new_handoff["id"], c.user)]})
    proposal = {"scope_impact": "新的接收成果已经实际验收", "cost_delta": "0", "currency": "CNY",
        "due_date_before": "2026-11-11", "due_date_after": "2026-11-11",
        "work_dispositions": [{"work_id": old.work["id"], "action": "adopt_handoff",
            "target_key": old.package["key"], "handoff_id": new_handoff["id"], "reason": "继承替代交接的真实成果"}],
        "handoff_dispositions": [{"handoff_id": new_handoff["id"], "action": "preserve", "reason": "完整保留新交接回执"}],
        "closeout": {"close_type": "complete", "acceptance_ids": [accepted["id"]], "remaining": [],
            "lessons": "重新接收和实际验收的闭环经验", "summary": "实际验收后批准完成结项"}}
    final_source, _ = c.create_review(successor, mode="replace_closeout", proposal=proposal)
    final, _ = c.apply(successor, final_source)
    assert final["closeout"]["basis_valid"] and final["closeout"]["close_type"] == "complete"
    assert final["closeout"]["id"] != first["closeout"]["id"]
    assert c.head(old.project)["closeout_id"] == final["closeout"]["id"]
    # A third approved remedy must use the second closeout's effective actual
    # completion, while the original WORKS row remains the initial pending fact.
    previous_closings = {item["closeout"]["id"]: deepcopy(c.store.get(CLOSEOUTS, item["closeout"]["id"], c.user))
                         for item in (first, final)}
    third_basis = SimpleNamespace(**{**vars(old), "closeout": final["closeout"], "handoffs": []})
    carry_proposal = {**proposal,
        "work_dispositions": [{"work_id": old.work["id"], "action": "carry", "target_key": old.package["key"],
                               "reason": "再次批准继承此前真实验收完成成果"}],
        "handoff_dispositions": []}
    third_source, _ = c.create_review(third_basis, mode="replace_closeout", proposal=carry_proposal)
    third, _ = c.apply(third_basis, third_source)
    assert third["closeout"]["basis_valid"] and third["closeout"]["close_type"] == "complete"
    assert third["closeout"]["facts"]["works"][0]["actual_deliverable_id"] == actual["id"]
    assert c.store.get(WORKS, old.work["id"], c.user)["state"] == "pending"
    assert all(c.store.get(CLOSEOUTS, identifier, c.user) == saved for identifier, saved in previous_closings.items())
    c.assert_frozen(original)


def test_approved_stop_and_issue_cancellation_remain_cancelled_instead_of_completed(review_case):
    from hive.enterprise.project_governance import ISSUES

    c = review_case
    c.calendar("2026-11-11")
    old = c.closed(with_issue=True)
    frozen = c.frozen(old)
    proposal = {"scope_impact": "批准停止该项工作并取消未解决问题，保留原事实", "cost_delta": "0", "currency": "CNY",
        "due_date_before": "2026-11-11", "due_date_after": "2026-11-11",
        "work_dispositions": [{"work_id": old.work["id"], "action": "drop", "reason": "明确批准停止，不冒充交付完成"}],
        "handoff_dispositions": [{"handoff_id": h["id"], "action": "cancel", "reason": "对应工作或问题已经批准停止"}
                                 for h in old.handoffs],
        "issue_dispositions": [{"issue_id": old.issue["id"], "action": "cancel", "reason": "批准取消问题，未声称已实际解决"}],
        "closeout": {"close_type": "complete", "acceptance_ids": [], "remaining": [],
            "lessons": "批准停止须明确区分实际交付完成", "summary": "批准取消后进行结项"}}
    source, _ = c.create_review(old, mode="replace_closeout", proposal=proposal)
    applied, _ = c.apply(old, source)
    assert applied["closeout"]["facts"]["works"][0]["state"] == "cancelled"
    issue = c.store.get(ISSUES, old.issue["id"], c.user)
    assert issue["state"] == "cancelled" and issue["history"][-1]["action"] != "resolve"
    c.assert_frozen(frozen)


def test_explicit_completed_carry_keeps_real_actual_result_without_reserving_work_twice(review_case):
    c = review_case
    c.calendar("2026-11-11", "2026-11-12")
    old = c.closed(completed=True)
    frozen = c.frozen(old)
    target = c.new_target(old)
    source, _ = c.create_review(old, target, work_action="carry")
    applied, _ = c.apply(old, source, target)
    new = next(w for w in c.works(old.project) if w["plan_id"] == applied["plan"]["id"])
    assert new["state"] == "completed" and new["actual_deliverable_id"] == old.actual["id"]
    assert new["actual_material_id"] == old.material["id"]
    capacity = c.service.capacity(c.user, c.member.user_id, "2026-11-12", "2026-11-12", c.zone)
    assert capacity["days"][0]["occupied_hours"] == "0"
    c.assert_frozen(frozen)


def test_redo_can_replace_physically_invalid_old_completion_without_rewriting_its_receipt(review_case):
    c = review_case
    c.calendar("2026-11-11", "2026-11-12")
    old = c.closed(completed=True)
    _, old_path = c.materials.download(c.user, old.material["id"])
    old_path.write_bytes(b"evidence was physically corrupted after original closeout")
    frozen = c.frozen(old)
    receipts = deepcopy(c.store.list(WORK_EVENTS, c.user))
    target = c.new_target(old)
    source, _ = c.create_review(old, target)
    applied, _ = c.apply(old, source, target)
    new = next(w for w in c.works(old.project) if w["plan_id"] == applied["plan"]["id"])
    assert new["state"] == "pending" and not new.get("actual_material_id")
    assert c.store.list(WORK_EVENTS, c.user) == receipts
    c.assert_frozen(frozen)


def test_current_role_is_loaded_again_when_old_principal_applies_review(review_case):
    c = review_case
    c.calendar("2026-11-11", "2026-11-12")
    old = c.closed()
    target = c.new_target(old)
    AccessPolicy(c.store).save(c.user, "project", {"version": 0, "actions": {"domain": [{"type": "admin"}]}})
    source, _ = c.create_review(old, target)
    c.acknowledge_all(old, source)
    with c.store._transaction() as connection:
        connection.execute("UPDATE users SET role='member' WHERE id=? AND tenant_id=?", (c.user.user_id, c.user.tenant_id))
    with pytest.raises(AccessError):
        c.apply(old, source, target)
    assert c.head(old.project)["state"] == "closed"


def test_review_is_stale_after_old_recipient_completes_real_handoff(review_case):
    c = review_case
    c.calendar("2026-11-11", "2026-11-12")
    old = c.closed()
    target = c.new_target(old)
    source, _ = c.create_review(old, target)
    c.acknowledge_all(old, source)
    actual, material = c.delivery(old.project)
    handoff = old.handoffs[0]
    c.governance.handoff_action(c.member, handoff["id"], {
        "version": handoff["version"], "action": "complete", "material_id": material["id"],
        "result_record_id": actual["id"], "evidence": "批准旧复核后交接人提交新的真实成果",
        "idempotency_key": "intervening-real-handoff"})
    with pytest.raises(ConflictError):
        c.apply(old, source, target)
    assert c.head(old.project)["state"] == "closed"


def test_replacement_handoff_can_produce_new_evidence_after_old_completed_source_becomes_invalid(review_case):
    c = review_case
    c.calendar("2026-11-11")
    old = c.closed(completed=True, handover_completed=True)
    c.store.update(RECORDS, old.actual["id"], c.user, {"status": "archived"})
    frozen = c.frozen(old)
    source, _ = c.replacement(old)
    c.ack(source, "work:" + old.work["id"])
    replaced, _ = c.apply(old, source)
    new_handoff = next(h for h in c.store.list(HANDOFFS, c.user) if h["closeout_id"] == replaced["closeout"]["id"])
    actual, material = c.delivery(old.project)
    result = c.governance.handoff_action(c.member, new_handoff["id"], {
        "version": new_handoff["version"], "action": "complete", "material_id": material["id"],
        "result_record_id": actual["id"], "evidence": "替代接收人制作并核验新的有效实文件",
        "idempotency_key": "replace-invalid-completion-real-result"})
    assert result["handoff"]["state"] == "completed"
    assert result["handoff"]["actual_deliverable_id"] == actual["id"]
    persisted = c.store.get(HANDOFFS, new_handoff["id"], c.user)
    assert old.actual["id"] not in persisted["result_snapshots"]
    assert c.current(old.actual)["status"] == "archived"
    c.assert_frozen(frozen)
    summary = c.service.summary(c.user, old.project["id"])
    history = next(h for h in summary["governance"]["handoffs"] if h["id"] == old.handoffs[0]["id"])
    assert history["state"] == "accepted" and history["effective_state"] == "superseded"
    assert history["actions"]["complete"] is False


def test_completed_carry_can_transfer_active_responsibility_after_old_performer_is_suspended(review_case):
    c = review_case
    c.calendar("2026-11-11")
    old = c.closed(completed=True)
    original = c.frozen(old)
    receipts = deepcopy(c.store.list(WORK_EVENTS, c.user))
    receiver, _ = c.auth.register("carry-project-receiver@test.local", "carry receiver password", "完成成果新负责人",
                                 invite_token=c.auth.invite(c.user))
    c.calendar("2026-11-12", member=receiver)
    c.auth.set_member_status(c.user, c.member.user_id, {
        "version": 0, "enabled": False, "reason": "原实际完成人已经停用，须明确新的承接人"})
    target = c.new_target(old, package={**old.package, "assignee_id": receiver.user_id,
        "start_date": "2026-11-12", "end_date": "2026-11-12"})
    source, _ = c.create_review(old, target, work_action="carry")
    with pytest.raises((ConflictError, AccessError)):
        c.apply(old, source, target)
    c.ack(source, "work:" + old.work["id"], actor=receiver)
    applied, _ = c.apply(old, source, target)
    new = next(w for w in c.works(old.project) if w["plan_id"] == applied["plan"]["id"])
    assert new["state"] == "completed" and new["assignee_id"] == receiver.user_id
    assert new["completed_by"] == c.member.user_id
    assert new["actual_deliverable_id"] == old.actual["id"] and new["actual_material_id"] == old.material["id"]
    capacity = c.service.capacity(c.user, receiver.user_id, "2026-11-12", "2026-11-12", c.zone)
    assert capacity["days"][0]["occupied_hours"] == "0"
    assert c.store.list(WORK_EVENTS, c.user) == receipts
    c.assert_frozen(original)


@pytest.mark.parametrize("decimal_case", ["postgres"], indirect=True)
def test_postgres_opposite_package_order_reopens_lock_shared_member_days_consistently(review_case):
    c = review_case
    c.calendar("2026-11-11")
    colleague, _ = c.auth.register("review-resource-colleague@test.local", "resource colleague password", "资源核验成员",
                                  invite_token=c.auth.invite(c.user))
    for member in (c.member, colleague):
        c.calendar("2026-11-12", member=member, hours="4")
    candidates = []
    for members in ((c.member, colleague), (colleague, c.member)):
        old = c.closed()
        first = {**old.package, "assignee_id": members[0].user_id, "start_date": "2026-11-12", "end_date": "2026-11-12"}
        second = c.package(old.project, key="work-b", start="2026-11-12", member=members[1])
        target = c.source(old.project, [first, second])
        source, _ = c.create_review(old, target, assignee=members[0])
        c.acknowledge_all(old, source, actor=members[0])
        candidates.append((old, source, target))
    gate = Barrier(2)

    def attempt(candidate):
        gate.wait(timeout=10)
        try:
            return c.apply(*candidate)[0]
        except ConflictError:
            return None

    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(attempt, candidate) for candidate in candidates]
        results = [future.result(timeout=15) for future in futures]
    assert sum(result is not None for result in results) == 1
    for member in (c.member, colleague):
        capacity = c.service.capacity(c.user, member.user_id, "2026-11-12", "2026-11-12", c.zone)
        assert capacity["days"][0]["occupied_hours"] == "4"


def test_review_preparation_context_keeps_invalid_completed_history_readable_and_all_actions_disabled(review_case):
    c = review_case
    c.calendar("2026-11-11")
    old = c.closed(completed=True, handover_completed=True, with_issue=True)
    c.store.update(RECORDS, old.actual["id"], c.user, {"status": "archived"})
    frozen = c.frozen(old)
    result = c.review.read_summary(c.user, old.project["id"])
    assert result["visibility"] == "full" and result["context"] is not None
    history = result["context"]
    assert history["head"]["state"] == "closed" and history["head"]["closeout_id"] == old.closeout["id"]
    assert history["work_items"][0]["state"] == "completed"
    assert history["work_items"][0]["actual_deliverable_id"] == old.actual["id"]
    assert history["governance"]["closeouts"][0]["basis_valid"] is False

    def assert_read_only(value):
        if isinstance(value, dict):
            if "actions" in value:
                assert all(action is False for action in value["actions"].values())
            for child in value.values():
                assert_read_only(child)
        elif isinstance(value, list):
            for child in value:
                assert_read_only(child)

    assert_read_only(history)
    c.assert_frozen(frozen)


@pytest.mark.parametrize("restriction", ["private", "field"])
def test_invalid_first_actual_does_not_mask_current_access_denial_for_another_actual_in_context(review_case, restriction):
    c = review_case
    c.calendar("2026-11-11", "2026-11-12")
    project = c.project()
    packages = [c.package(project, key="work-a"), c.package(project, key="work-b", start="2026-11-12")]
    plan = c.publish(project, c.source(project, packages))[0]["plan"]
    actuals, acceptances = [], []
    for work in sorted(c.works(project), key=lambda item: item["key"]):
        c.act(work, "start")
        actual, material = c.delivery(project, actor=c.member)
        c.act(work, "complete", material=material, result_record=actual)
        accepted = c.acceptance(project, actual, material, previous=acceptances[0] if acceptances else None)
        actuals.append((actual, material))
        acceptances.append(accepted)
    source = c.closeout(project, plan, complete=True, acceptances=acceptances)
    c.close(project, source)
    c.store.update(RECORDS, actuals[0][0]["id"], c.user, {"status": "archived"})
    hidden, material = actuals[1]
    if restriction == "private":
        c.store.update(RECORDS, hidden["id"], c.user, {"scope": "private"})
    else:
        AccessPolicy(c.store).save(c.user, "deliverable", {
            "version": 0, "fields": {"acceptance": {"read": [{"type": "owner"}]}}})
    result = c.review.read_summary(c.user, project["id"])
    assert result["context"] is None and result["visibility"] == "restricted"
    assert hidden["id"] not in str(result) and material["id"] not in str(result)


def test_invalid_planned_delivery_cannot_mask_private_issue_in_archive_or_review_context(review_case):
    from hive.enterprise.project_governance import ISSUES

    c = review_case
    c.calendar("2026-11-11")
    old = c.closed(with_issue=True)
    c.store.update(RECORDS, old.package["deliverable_id"], c.user, {"status": "archived"})
    c.store.update(ISSUES, old.issue["id"], c.user, {"scope": "private"})
    with c.store._read_snapshot() as connection:
        with pytest.raises(AccessError):
            c.governance._closeout_public(connection, c.member,
                                         c.store.get(CLOSEOUTS, old.closeout["id"], c.user))
        with pytest.raises(AccessError):
            c.governance.summary(connection, c.member, c.current(old.project))
    result = c.review.read_summary(c.member, old.project["id"])
    assert result["context"] is None and result["visibility"] == "restricted"
    assert old.issue["id"] not in str(result)


def test_applied_reopen_hides_newly_private_issue_from_summary_and_original_ack_recovery(review_case):
    from hive.enterprise.project_governance import ISSUES

    c = review_case
    c.calendar("2026-11-11", "2026-11-12")
    old = c.closed(with_issue=True)
    target = c.new_target(old)
    proposal = {"scope_impact": "明确转交未完成工作及问题的后续责任", "cost_delta": "0", "currency": "CNY",
        "due_date_before": "2026-11-11", "due_date_after": "2026-11-12",
        "work_dispositions": [{"work_id": old.work["id"], "action": "redo", "target_key": old.package["key"],
                               "reason": "批准重新排期交付工作"}],
        "handoff_dispositions": [{"handoff_id": handoff["id"], "reason": "批准明确转交原接收责任",
            **({"action": "transfer", "target_key": old.package["key"], "assignee_id": c.member.user_id}
               if handoff["item_kind"] == "work" else
               {"action": "issue", "issue_id": old.issue["id"], "assignee_id": c.member.user_id})}
            for handoff in old.handoffs]}
    source, _ = c.create_review(old, target, proposal=proposal)
    acknowledgements = c.acknowledge_all(old, source)
    c.apply(old, source, target)
    c.store.update(ISSUES, old.issue["id"], c.user, {"scope": "private"})
    result = c.review.read_summary(c.member, old.project["id"])
    assert result["visibility"] == "restricted" and old.issue["id"] not in str(result)
    assert not any(item.get("source_record_id") == source["id"] and item.get("state") == "applied"
                   for item in result["reviews"])
    for _, body in acknowledgements:
        with pytest.raises(AccessError):
            c.review.command_status(c.member, old.project["id"], "review_ack", body["idempotency_key"])


def test_two_approved_reviews_of_one_closeout_cannot_both_apply(review_case):
    c = review_case
    c.calendar("2026-11-11", "2026-11-12")
    old = c.closed()
    pairs = []
    for _ in range(2):
        target = c.new_target(old)
        source, _ = c.create_review(old, target)
        c.acknowledge_all(old, source)
        pairs.append((source, target))
    gate = Barrier(2)

    def attempt(pair):
        gate.wait(timeout=10)
        try:
            return c.apply(old, *pair)[0]
        except ConflictError:
            return None

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(attempt, pairs))
    assert sum(result is not None for result in results) == 1
    assert len([p for p in c.store.list(PLANS, c.user) if p["project_id"] == old.project["id"]]) == 2


def test_concurrent_reopening_projects_cannot_oversell_shared_member_day(review_case):
    c = review_case
    c.calendar("2026-11-11", "2026-11-12")
    items = []
    for _ in range(2):
        old = c.closed()
        target = c.new_target(old, hours="6")
        source, _ = c.create_review(old, target)
        c.acknowledge_all(old, source)
        items.append((old, source, target))
    gate = Barrier(2)

    def attempt(item):
        gate.wait(timeout=10)
        try:
            return c.apply(*item)[0]
        except ConflictError:
            return None

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(attempt, items))
    assert sum(result is not None for result in results) == 1
    assert sorted(c.head(old.project)["state"] for old, _, _ in items) == ["active", "closed"]
    capacity = c.service.capacity(c.user, c.member.user_id, "2026-11-12", "2026-11-12", c.zone)
    assert capacity["days"][0]["occupied_hours"] == "6"
