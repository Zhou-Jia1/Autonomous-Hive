"""Approved changes, explicit receiving people and real acceptance evidence."""
import uuid
from copy import deepcopy
from types import SimpleNamespace

import pytest
from test_project_execution import decimal_case as decimal_fixture
from test_project_execution import decimal_pg_url as decimal_pg_fixture
from test_project_execution import execution as execution_fixture
from test_project_execution import project_cost as cost_fixture

from hive.enterprise.apps import APP_BY_KEY
from hive.enterprise.records import RECORDS
from hive.store import AccessError, ConflictError

decimal_case = decimal_fixture
decimal_pg_url = decimal_pg_fixture
project_cost = cost_fixture
execution = execution_fixture


@pytest.fixture
def governance(execution):
    from hive.enterprise.project_governance import ProjectGovernanceService

    c = execution
    service = ProjectGovernanceService(c.store, c.service)

    def issue(project):
        return service.create_issue(c.user, {
            "project_id": project["id"], "version": c.current(project)["version"], "kind": "issue",
            "title": "须落实遗留事项", "assignee_id": c.member.user_id, "due_date": "2026-11-16",
            "scope_impact": "遗留交付核验", "cost_impact": "0", "currency": "CNY",
            "schedule_impact": "11月16日前明确处理", "evidence": "人工核实项目遗留事项",
            "idempotency_key": uuid.uuid4().hex,
        })["issue"]

    def change(project, before, after, *, cost_delta="0", baseline_from=None, baseline_to=None, approve=True,
               scope_impact="范围不变，调整执行日期"):
        body = {"project_id": project["id"], "version": c.current(project)["version"],
                "from_plan_id": before["id"], "to_plan_record_id": after["id"],
                "scope_impact": scope_impact, "cost_delta": cost_delta, "currency": "CNY",
                "due_date_before": "2026-11-11", "due_date_after": "2026-11-12",
                "baseline_from_id": baseline_from["id"] if baseline_from else None,
                "baseline_to_id": baseline_to["id"] if baseline_to else None,
                "reason": "核实交付日期和成本变化", "idempotency_key": uuid.uuid4().hex}
        source = service.create_change(c.user, body)["record"]
        return c.approve(source) if approve else source

    def closeout(project, plan, *, complete=False, acceptances=(), remaining=(), approve=True):
        result = service.create_closeout(c.user, {
            "project_id": project["id"], "version": c.current(project)["version"], "plan_id": plan["id"],
            "close_type": "complete" if complete else "handover", "acceptance_ids": [a["id"] for a in acceptances],
            "remaining": list(remaining), "lessons": "保留真实交付和明确责任人的复盘经验",
            "summary": "项目执行与移交核验", "idempotency_key": uuid.uuid4().hex,
        })
        source = result["record"]
        return c.approve(source) if approve else source

    def close(project, source, *, key=None):
        body = {"version": c.current(source)["version"], "project_version": c.current(project)["version"],
                "evidence": "核对实际验收与遗留事项接收结果", "idempotency_key": key or uuid.uuid4().hex}
        return service.close(c.user, source["id"], body), body

    def acceptance(project, deliverable, material, *, previous=None):
        for key in ("crm", "contracts"):
            c.records.install(c.user, APP_BY_KEY[key])
        if previous:
            customer, contract, obligation = [c.current({"id": previous[key + "_id"]})
                                               for key in ("customer", "contract", "obligation")]
        else:
            customer = c.create("customer", {"customer_code": uuid.uuid4().hex, "company_name": "真实项目客户"})[0]
            contract = c.create("contract", {"counterparty": "真实项目客户", "amount": "1000", "currency": "CNY",
                                             "terms": "核验实际交付成果"})[0]
            obligation = c.create("contract_obligation", {"contract_id": contract["id"], "owner": "责任人",
                                                         "requirement": "确认真实交付"})[0]
        body = {"version": c.current(deliverable)["version"], "material_id": material["id"],
                "accepted_date": "2026-11-11", "confirmed_by": "实际验收人", "evidence": "比对批准范围及磁盘实文件",
                "idempotency_key": uuid.uuid4().hex}
        for key, record in {"customer": customer, "contract": contract, "obligation": obligation,
                            "project": project}.items():
            body[key + "_id"] = record["id"]
            body[key + "_version"] = c.current(record)["version"]
        return c.cost_service.revenue.accept_deliverable(c.user, deliverable["id"], body)["acceptance"]

    return SimpleNamespace(**{**vars(c), "governance": service, "issue": issue, "change": change,
                             "closeout": closeout, "close": close, "acceptance": acceptance})


def test_replacement_requires_approved_change_and_moves_old_new_days_atomically(governance):
    from hive.enterprise.project_execution import RESERVATIONS

    c = governance
    c.calendar("2026-11-11", "2026-11-12")
    project = c.project()
    deliverable = c.delivery(project)[0]
    first = c.publish(project, c.source(project, [c.package(project, hours="6", deliverable=deliverable)]))[0]["plan"]
    other = c.project()
    c.publish(other, c.source(other, [c.package(other, start="2026-11-12", hours="4")]))
    target = c.source(project, [c.package(project, start="2026-11-12", hours="6", deliverable=deliverable)])
    with pytest.raises(ConflictError):
        c.publish(project, target, previous=first)
    change = c.change(project, first, target, approve=False)
    with pytest.raises(ConflictError):
        c.publish(project, target, previous=first, change=change)
    c.approve(change)
    before = deepcopy(c.store.list(RESERVATIONS, c.user))
    with pytest.raises(ConflictError):
        c.publish(project, target, previous=first, change=change)
    assert c.store.list(RESERVATIONS, c.user) == before
    c.act(c.works(other)[0], "cancel")
    applied = c.publish(project, target, previous=first, change=change)[0]
    assert applied["plan"]["id"] != first["id"]
    new_project = c.project()
    # The old date is reusable only after the replacement commits successfully.
    c.publish(new_project, c.source(new_project, [c.package(new_project, hours="8")]))


def test_declared_cost_delta_cannot_change_funding_without_an_activated_approved_baseline(governance):
    c = governance
    c.calendar("2026-11-11", "2026-11-12")
    project, budget, _, baseline_source = c.funded_project()
    deliverable = c.delivery(project)[0]
    first = c.publish(project, c.source(project, [c.package(project, deliverable=deliverable)]))[0]["plan"]
    target = c.source(project, [c.package(project, start="2026-11-12", deliverable=deliverable)])
    before = c.cost_service.summary(c.user, project["id"])["totals"]
    with pytest.raises((ConflictError, ValueError)):
        change = c.change(project, first, target, cost_delta="100", baseline_from=baseline_source)
        c.publish(project, target, previous=first, change=change)
    assert c.cost_service.summary(c.user, project["id"])["totals"] == before
    assert c.current(budget)["values"]["planned_amount"] == "10000"


def test_approved_nonzero_change_uses_the_actual_activated_funding_delta(governance):
    from hive.enterprise.project_governance import CHANGES

    c = governance
    c.calendar("2026-11-11", "2026-11-12")
    project, budget, baseline, old_source = c.funded_project()
    parent_values = deepcopy(c.current(project)["values"])
    deliverable = c.delivery(project)[0]
    first = c.publish(project, c.source(project, [c.package(project, deliverable=deliverable)]))[0]["plan"]
    new_baseline, new_source, _ = c.baseline(project, budget, "700", previous=baseline)
    new_scope = "经批准范围及交付计划；增加部署核验文档"
    target = c.source(project, [c.package(project, start="2026-11-12", deliverable=deliverable)], scope_statement=new_scope)
    change = c.change(project, first, target, cost_delta="100", baseline_from=old_source, baseline_to=new_source,
                      scope_impact="增加部署核验文档，并批准相应费用和期限")
    applied = c.publish(project, target, previous=first, change=change)[0]
    assert applied["plan"]["id"] != first["id"]
    changes = c.store.list(CHANGES, c.user)
    assert len(changes) == 1 and changes[0]["cost_delta"] == "100"
    assert changes[0]["old_scope"] == "经批准范围及交付计划" and changes[0]["new_scope"] == new_scope
    assert changes[0]["due_date_before"] == "2026-11-11" and changes[0]["due_date_after"] == "2026-11-12"
    summary = c.cost_service.summary(c.user, project["id"])
    assert summary["totals"]["allocated_amount"] == "700"
    assert summary["baseline"]["id"] == new_baseline["id"]
    assert c.current(project)["values"] == parent_values


def test_open_work_and_issue_need_the_receiving_person_to_confirm_before_handover_close(governance):
    from hive.enterprise.project_governance import HANDOFFS

    c = governance
    c.calendar("2026-11-11")
    project = c.project()
    plan = c.publish(project, c.source(project))[0]["plan"]
    work = c.works(project)[0]
    issue = c.issue(project)
    remaining = [{"kind": kind, "id": fact["id"], "assignee_id": c.member.user_id,
                  "description": "明确遗留事项及接收责任", "due_date": "2026-11-16"}
                 for kind, fact in (("work", work), ("issue", issue))]
    source = c.closeout(project, plan, remaining=remaining)
    with pytest.raises(ConflictError):
        c.close(project, source)
    for item in remaining:
        body = {"version": c.current(source)["version"], "item_id": item["id"],
                "evidence": "本人明确接收后续事项", "idempotency_key": uuid.uuid4().hex}
        with pytest.raises(AccessError):
            c.governance.accept_handoff(c.user, source["id"], body)
        c.governance.accept_handoff(c.member, source["id"], body)
    result, body = c.close(project, source, key="handover-close")
    assert result["closeout"]
    assert c.governance.close(c.user, source["id"], body)["replayed"]
    assert len(c.store.list(HANDOFFS, c.user)) == 2
    with pytest.raises(ConflictError):
        c.act(work, "start", actor=c.member)


def test_complete_close_needs_actual_acceptance_and_retains_invalidated_acceptance_for_review(governance):
    from hive.enterprise.fulfillment import PLANS as FULFILLMENT_PLANS
    from hive.enterprise.fulfillment import FulfillmentService
    from hive.enterprise.project_cost import BASELINES, COSTS
    from hive.enterprise.revenue_base import ACCEPTANCES

    c = governance
    c.calendar("2026-11-11")
    project, budget, baseline, baseline_source = c.funded_project()
    parent_values = deepcopy(c.current(project)["values"])
    deliverable, material = c.delivery(project)
    expense, expense_material = c.expense("12.34")
    cost, _ = c.post(project, expense, expense_material, baseline)
    fulfillment = FulfillmentService(c.store).create(c.user, project["id"], {
        "version": c.current(project)["version"], "command_id": "unchanged-fulfillment-plan",
        "title": "原履约固定依据", "due_date": "2026-11-11", "assignee_id": c.member.user_id,
        "milestone_ids": [deliverable["id"]],
    })["plan"]
    plan = c.publish(project, c.source(project, [c.package(project, deliverable=deliverable)]))[0]["plan"]
    work = c.works(project)[0]
    c.act(work, "start", actor=c.member)
    actual_result, actual_material = c.delivery(project)
    c.act(work, "complete", actor=c.member, material=actual_material, result_record=actual_result)
    with pytest.raises((ConflictError, ValueError)):
        source = c.closeout(project, plan, complete=True)
        c.close(project, source)
    planned_acceptance = c.acceptance(project, deliverable, material)
    with pytest.raises((ConflictError, ValueError)):
        source = c.closeout(project, plan, complete=True, acceptances=[planned_acceptance])
        c.close(project, source)
    accepted = c.acceptance(project, actual_result, actual_material, previous=planned_acceptance)
    fixed_facts = [(BASELINES, baseline), (COSTS, cost["entry"]), (FULFILLMENT_PLANS, fulfillment),
                   (ACCEPTANCES, planned_acceptance), (ACCEPTANCES, accepted)]
    fact_snapshots = {(kind, fact["id"]): deepcopy(c.store.get(kind, fact["id"], c.user))
                      for kind, fact in fixed_facts}
    fixed_sources = [project, budget, baseline_source, expense, deliverable, actual_result]
    source_snapshots = {record["id"]: {key: deepcopy(c.current(record).get(key))
                        for key in ("values", "schema_snapshot", "schema_revision", "status", "material_ids")}
                        for record in fixed_sources}
    source = c.closeout(project, plan, complete=True, acceptances=[accepted])
    closed, _ = c.close(project, source)
    assert closed["closeout"]
    assert all(c.store.get(kind, identifier, c.user) == fixed for (kind, identifier), fixed in fact_snapshots.items())
    assert all({key: c.current({"id": identifier}).get(key) for key in fixed} == fixed
               for identifier, fixed in source_snapshots.items())
    c.cost_service.revenue.reverse(c.user, "acceptance", accepted["id"], {
        "version": c.current(actual_result)["version"], "reason": "验收依据实际冲销，需要复核",
        "idempotency_key": "reverse-closeout-acceptance",
    })
    summary = c.service.summary(c.user, project["id"])
    assert accepted["id"] in str(summary)
    closeout = next(item for item in summary["governance"]["closeouts"] if item["id"] == closed["closeout"]["id"])
    assert closeout["basis_valid"] is False and closeout["effective_state"] == "needs_review"
    assert c.current(project)["values"] == parent_values


def test_unlisted_open_items_cannot_disappear_from_an_approved_handover(governance):
    c = governance
    c.calendar("2026-11-11")
    project = c.project()
    plan = c.publish(project, c.source(project))[0]["plan"]
    c.issue(project)
    with pytest.raises((ConflictError, ValueError)):
        source = c.closeout(project, plan, remaining=[])
        c.close(project, source)


def test_change_source_target_project_and_due_dates_cannot_be_forged(governance):
    c = governance
    c.calendar("2026-11-11", "2026-11-12")
    project = c.project()
    plan = c.publish(project, c.source(project))[0]["plan"]
    other = c.project()
    target = c.source(other, [c.package(other, start="2026-11-12")])
    with pytest.raises((ConflictError, ValueError)):
        change = c.change(project, plan, target)
        c.publish(project, target, previous=plan, change=change)
    target = c.source(project, [c.package(project, start="2026-11-12")])
    change = c.change(project, plan, target)
    # Trusted corruption probe: an approved source cannot authorize a different
    # schedule merely because its status still says approved.
    current = c.current(change)
    c.store.update(RECORDS, change["id"], c.user, {"values": {**current["values"], "due_date_after": "2026-11-13"}})
    with pytest.raises(ConflictError):
        c.publish(project, target, previous=plan, change=change)


def test_approved_revision_carries_completed_actual_result_without_rewriting_history_or_replaying_capacity(governance):
    from hive.enterprise.project_execution import WORKS

    c = governance
    c.calendar("2026-11-11", "2026-11-12")
    project = c.project()
    package = c.package(project)
    first = c.publish(project, c.source(project, [package]))[0]["plan"]
    work = c.works(project)[0]
    c.act(work, "start")
    result, material = c.delivery(project)
    _, completion = c.act(work, "complete", result_record=result, material=material)
    original_work = deepcopy(c.store.get(WORKS, work["id"], c.user))
    rewritten = {**package, "start_date": "2026-11-12", "end_date": "2026-11-12"}
    invalid_target = c.source(project, [rewritten])
    invalid_change = c.change(project, first, invalid_target)
    with pytest.raises(ConflictError):
        c.publish(project, invalid_target, previous=first, change=invalid_change)
    next_package = c.package(project, key="work-b", start="2026-11-12", predecessors=[package["key"]])
    target = c.source(project, [package, next_package])
    change = c.change(project, first, target)
    replacement = c.publish(project, target, previous=first, change=change)[0]["plan"]
    carried = next(item for item in c.works(project) if item["plan_id"] == replacement["id"] and item["key"] == package["key"])
    assert carried["state"] == "completed" and carried["actual_deliverable_id"] == result["id"]
    assert carried["actual_material_id"] == material["id"]
    assert c.store.get(WORKS, work["id"], c.user) == original_work
    assert c.service.act(c.member, work["id"], completion)["replayed"]
    capacity = c.service.capacity(c.user, c.member.user_id, "2026-11-11", "2026-11-12", c.zone)
    assert [day["occupied_hours"] for day in capacity["days"]] == ["0", "4"]


def test_closed_handover_archive_cannot_leak_a_completed_result_after_its_access_is_revoked(governance):
    c = governance
    c.calendar("2026-11-11")
    project = c.project()
    plan = c.publish(project, c.source(project))[0]["plan"]
    work = c.works(project)[0]
    c.act(work, "start")
    result, material = c.delivery(project)
    c.act(work, "complete", result_record=result, material=material)
    # The work exists, but formal acceptance remains an explicit handover item.
    source = c.closeout(project, plan, remaining=[{"kind": "work", "id": work["id"],
        "assignee_id": c.member.user_id, "description": "接收待核验的实际成果", "due_date": "2026-11-16"}])
    c.governance.accept_handoff(c.member, source["id"], {"version": c.current(source)["version"],
        "item_id": work["id"], "evidence": "本人明确接收并跟踪验收", "idempotency_key": "accept-result-handover"})
    c.close(project, source)
    c.store.update(RECORDS, result["id"], c.user, {"scope": "private"})
    summary = c.service.summary(c.member, project["id"])
    assert result["id"] not in str(summary) and material["id"] not in str(summary)
    assert summary["totals_visibility"] == "restricted"
