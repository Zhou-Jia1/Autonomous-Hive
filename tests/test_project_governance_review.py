"""Independent adversarial checks for accepted post-closeout work and recovery."""
import uuid
from contextlib import contextmanager

import pytest
from test_project_execution_governance import decimal_case as decimal_fixture
from test_project_execution_governance import decimal_pg_url as pg_fixture
from test_project_execution_governance import execution as execution_fixture
from test_project_execution_governance import governance as governance_fixture
from test_project_execution_governance import project_cost as project_cost_fixture

from hive.enterprise.permissions import AccessPolicy
from hive.enterprise.project_cost import BASELINES
from hive.enterprise.project_governance import HANDOFFS, ISSUES
from hive.enterprise.records import RECORDS, stable_id
from hive.enterprise.revenue_base import REVERSALS
from hive.store import AccessError, ConflictError

decimal_case = decimal_fixture
decimal_pg_url = pg_fixture
execution = execution_fixture
governance = governance_fixture
project_cost = project_cost_fixture


def _remaining(c, work, *, receiver=None):
    return {"kind": "work", "id": work["id"], "assignee_id": (receiver or c.member).user_id,
            "description": "交接后补齐真实交付成果", "due_date": "2026-11-16"}


def _accepted(c):
    c.calendar("2026-11-11")
    project = c.project()
    plan = c.publish(project, c.source(project))[0]["plan"]
    work = c.works(project)[0]
    source = c.closeout(project, plan, remaining=[_remaining(c, work)])
    result = c.governance.accept_handoff(c.member, source["id"], {
        "version": c.current(source)["version"], "item_id": work["id"],
        "evidence": "本人明确接收遗留工作", "idempotency_key": uuid.uuid4().hex})
    c.close(project, source)
    return project, work, source, result["handoff"]


def _complete(c, handoff, result, material, *, key=None):
    body = {"version": handoff["version"], "action": "complete", "evidence": "交接后真实完成并归档成果",
            "result_record_id": result["id"], "material_id": material["id"],
            "idempotency_key": key or uuid.uuid4().hex}
    return c.governance.handoff_action(c.member, handoff["id"], body), body


def test_receiver_without_domain_can_accept_and_finish_a_new_real_result(governance):
    c = governance
    c.calendar("2026-11-11")
    project = c.project()
    plan = c.publish(project, c.source(project))[0]["plan"]
    work = c.works(project)[0]
    source = c.closeout(project, plan, remaining=[_remaining(c, work)])
    for object_key in ("project", "project_plan", "project_closeout", "deliverable"):
        AccessPolicy(c.store).save(c.user, object_key, {
            "version": 0, "actions": {"domain": [{"type": "admin"}]}})
    accepted = c.governance.accept_handoff(c.member, source["id"], {
        "version": c.current(source)["version"], "item_id": work["id"],
        "evidence": "仅接收本人负责事项", "idempotency_key": uuid.uuid4().hex})
    c.close(project, source)
    original = c.current(project)
    actual, material = c.delivery(project)
    completed, _ = _complete(c, accepted["handoff"], actual, material)
    assert completed["handoff"]["state"] == "completed"
    assert completed["handoff"]["actual_deliverable_id"] == actual["id"]
    assert c.current(project)["values"] == original["values"]
    assert c.works(project)[0]["state"] == work["state"]
    current = c.service.summary(c.member, project["id"])
    assert current["governance"]["handoffs"][0]["state"] == "completed"


def test_accept_close_and_handoff_complete_recover_durable_commits(governance, monkeypatch):
    c = governance
    c.calendar("2026-11-11")
    project = c.project()
    plan = c.publish(project, c.source(project))[0]["plan"]
    work = c.works(project)[0]
    source = c.closeout(project, plan, remaining=[_remaining(c, work)])
    original_transaction = c.store._transaction

    @contextmanager
    def lost_response():
        with original_transaction() as connection:
            yield connection
        raise ConnectionError("response lost after durable COMMIT")

    accept = {"version": c.current(source)["version"], "item_id": work["id"],
              "evidence": "本人确认接收", "idempotency_key": "review-accept-unknown"}
    with monkeypatch.context() as patch:
        patch.setattr(c.store, "_transaction", lost_response)
        with pytest.raises(ConnectionError, match="durable COMMIT"):
            c.governance.accept_handoff(c.member, source["id"], accept)
    accepted = c.governance.accept_handoff(c.member, source["id"], accept)
    assert accepted["replayed"]
    assert c.service.command_status(c.member, project["id"], "handoff_accept", accept["idempotency_key"])["found"]

    close = {"version": c.current(source)["version"], "project_version": c.current(project)["version"],
             "evidence": "接收人已明确确认后结项", "idempotency_key": "review-close-unknown"}
    with monkeypatch.context() as patch:
        patch.setattr(c.store, "_transaction", lost_response)
        with pytest.raises(ConnectionError, match="durable COMMIT"):
            c.governance.close(c.user, source["id"], close)
    assert c.governance.close(c.user, source["id"], close)["replayed"]
    assert c.service.command_status(c.user, project["id"], "close", close["idempotency_key"])["found"]

    actual, material = c.delivery(project, actor=c.member)
    complete = {"version": accepted["handoff"]["version"], "action": "complete", "evidence": "已归档真实成果",
                "result_record_id": actual["id"], "material_id": material["id"],
                "idempotency_key": "review-handoff-unknown"}
    with monkeypatch.context() as patch:
        patch.setattr(c.store, "_transaction", lost_response)
        with pytest.raises(ConnectionError, match="durable COMMIT"):
            c.governance.handoff_action(c.member, accepted["handoff"]["id"], complete)
    assert c.governance.handoff_action(c.member, accepted["handoff"]["id"], complete)["replayed"]
    status = c.service.command_status(c.member, project["id"], "handoff_complete", complete["idempotency_key"])
    assert status["found"] and status["handoff"]["state"] == "completed"
    assert len(c.store.list(HANDOFFS, c.user)) == 1
    assert [item["action"] for item in status["handoff"]["history"]] == ["accept", "complete"]


def test_handoff_result_rejects_an_unapproved_transitive_business_source(governance):
    c = governance
    project, _, _, handoff = _accepted(c)
    schema = next(item for item in c.records.schemas(c.user) if item["key"] == "deliverable")
    c.records.revise_schema(c.user, "deliverable", {"version": schema["version"],
        "fields": [*schema["fields"], {"key": "cost_evidence_id", "label": "成果依据",
                                     "type": "string", "reference_key": "expense"}]})
    expense = c.create("expense", {"category": "差旅", "amount": "10", "currency": "CNY",
        "expense_date": "2026-11-10", "purpose": "未批准来源"}, approve=False)[0]
    actual, material = c.create("deliverable", {"project_id": project["id"],
        "acceptance": "对照批准范围核验", "cost_evidence_id": expense["id"]}, material=True, actor=c.member)
    assert c.current(actual)["status"] == "approved" and c.current(expense)["status"] == "draft"
    with pytest.raises(ConflictError):
        _complete(c, handoff, actual, material)


@pytest.mark.parametrize("decimal_case", ["postgres"], indirect=True)
def test_handoff_completion_locks_sorted_complete_actual_closure_before_archiving_it(governance, monkeypatch):
    c = governance
    project, _, source, handoff = _accepted(c)
    schema = next(item for item in c.records.schemas(c.user) if item["key"] == "deliverable")
    c.records.revise_schema(c.user, "deliverable", {"version": schema["version"],
        "fields": [*schema["fields"], {"key": "cost_evidence_id", "label": "成果依据",
                                     "type": "string", "reference_key": "expense"}]})
    expense = c.expense()[0]
    actual, material = c.create("deliverable", {"project_id": project["id"],
        "acceptance": "核对批准成果与完整来源", "cost_evidence_id": expense["id"]}, material=True, actor=c.member)
    calls = []
    original_transaction = c.store._transaction

    class TrackingConnection:
        def __init__(self, connection):
            self.connection = connection

        def execute(self, query, parameters=()):
            calls.append((query.strip(), parameters))
            return self.connection.execute(query, parameters)

    @contextmanager
    def tracked_transaction():
        with original_transaction() as connection:
            yield TrackingConnection(connection)

    with monkeypatch.context() as patch:
        patch.setattr(c.store, "_transaction", tracked_transaction)
        completed, _ = _complete(c, handoff, actual, material)
    assert completed["handoff"]["state"] == "completed"
    business_locks = [(i, args[1]) for i, (query, args) in enumerate(calls)
                      if query.startswith("SELECT * FROM documents WHERE kind=? AND id=?") and args[0] == RECORDS]
    identifiers = [identifier for _, identifier in business_locks]
    assert identifiers == sorted(set(identifiers))
    assert {project["id"], source["id"], actual["id"], expense["id"]} <= set(identifiers)
    guard = stable_id(c.member.tenant_id, "project-execution-project", project["id"])
    guard_indices = [i for i, (query, args) in enumerate(calls)
                     if "pg_advisory_xact_lock" in query and args == (guard,)]
    assert len(guard_indices) == 1 and guard_indices[0] < min(i for i, _ in business_locks)
    for record in (actual, expense, project):
        assert c.current(record)["domain_locks"]["project_controls"] is True


def test_closed_issue_is_completed_only_through_its_accepted_handoff_and_keeps_archive_facts(governance):
    c = governance
    c.calendar("2026-11-11")
    project = c.project()
    plan = c.publish(project, c.source(project))[0]["plan"]
    work = c.works(project)[0]
    issue = c.issue(project)
    remaining = [_remaining(c, work), {"kind": "issue", "id": issue["id"],
        "assignee_id": c.member.user_id, "description": "明确接收遗留问题", "due_date": "2026-11-16"}]
    source = c.closeout(project, plan, remaining=remaining)
    handoffs = {}
    for item in remaining:
        result = c.governance.accept_handoff(c.member, source["id"], {
            "version": c.current(source)["version"], "item_id": item["id"],
            "evidence": "本人明确接收", "idempotency_key": uuid.uuid4().hex})
        handoffs[item["kind"]] = result["handoff"]
    closed = c.close(project, source)[0]["closeout"]
    frozen = closed["facts"]
    public_issue = next(item for item in c.service.summary(c.member, project["id"])["governance"]["issues"] if item["id"] == issue["id"])
    assert not any(public_issue["actions"][action] for action in ("start", "assign", "resolve", "reopen"))
    ordinary = {"version": c.store.get(ISSUES, issue["id"], c.user)["version"], "action": "resolve",
                "evidence": "尝试绕过交接办理", "idempotency_key": uuid.uuid4().hex}
    with pytest.raises((AccessError, ConflictError)):
        c.governance.issue_action(c.member, issue["id"], ordinary)
    handoff = handoffs["issue"]
    body = {"version": handoff["version"], "action": "complete", "evidence": "接收后实际解决问题",
            "idempotency_key": uuid.uuid4().hex}
    completed = c.governance.handoff_action(c.member, handoff["id"], body)
    assert completed["handoff"]["state"] == "completed"
    resolved = c.store.get(ISSUES, issue["id"], c.user)
    assert resolved["state"] == "resolved" and resolved["history"][-1]["action"] == "handover_completed"
    public_resolved = next(item for item in c.service.summary(c.member, project["id"])["governance"]["issues"] if item["id"] == issue["id"])
    assert not any(public_resolved["actions"].values())
    assert c.governance.handoff_action(c.member, handoff["id"], body)["replayed"]
    assert c.store.get(ISSUES, issue["id"], c.user) == resolved
    summary = c.service.summary(c.member, project["id"])
    archived = next(item for item in summary["governance"]["closeouts"] if item["source_record_id"] == source["id"])
    assert archived["facts"] == frozen and archived["basis_valid"]


def test_project_owner_closes_using_readable_finance_basis_without_finance_write_authority(governance):
    c = governance
    manager = c.member
    c.calendar("2026-11-11")
    project = c.create("project", {"manager": "普通成员项目经理", "due_date": "2026-11-30",
        "scope": "经理自己负责的批准范围", "budget": "1000"}, actor=manager)[0]
    deliverable, material = c.delivery(project, actor=manager)
    package = c.package(project, deliverable=deliverable)
    plan_source = c.service.create_plan(manager, {
        "project_id": project["id"], "version": c.current(project)["version"], "title": "经理本人执行计划",
        "scope_statement": "经理负责的真实交付", "timezone": c.zone, "packages": [package],
        "change_reason": "首次发布", "idempotency_key": uuid.uuid4().hex})["record"]
    c.processes.start(manager, {"record_id": plan_source["id"], "definition_id": c.definition["id"],
        "idempotency_key": uuid.uuid4().hex})
    plan = c.service.publish(manager, plan_source["id"], {
        "version": c.current(plan_source)["version"], "project_version": c.current(project)["version"],
        "expected_plan_id": None, "change_id": None, "idempotency_key": uuid.uuid4().hex})["plan"]
    work = c.works(project)[0]
    c.act(work, "start", actor=manager)
    c.act(work, "complete", actor=manager, material=material, result_record=deliverable)
    acceptance = c.acceptance(project, deliverable, material)
    finance = {acceptance[field]: c.current({"id": acceptance[field]})
               for field in ("customer_id", "contract_id", "obligation_id")}
    with c.store._read_snapshot() as connection:
        for record in finance.values():
            assert record["owner_id"] == c.user.user_id
            c.records.policy.require(connection, manager, record, "read", full=True)
            with pytest.raises(AccessError):
                c.records.policy.require(connection, manager, record, "domain", full=True)
    source = c.governance.create_closeout(manager, {
        "project_id": project["id"], "version": c.current(project)["version"], "plan_id": plan["id"],
        "close_type": "complete", "acceptance_ids": [acceptance["id"]], "remaining": [],
        "lessons": "引用可读验收资料完成本人项目", "summary": "批准交付已经完成并有效验收",
        "idempotency_key": uuid.uuid4().hex})["record"]
    c.processes.start(manager, {"record_id": source["id"], "definition_id": c.definition["id"],
        "idempotency_key": uuid.uuid4().hex})
    for own in (project, plan_source, source):
        assert c.current(own)["owner_id"] == manager.user_id
        assert c.current(own)["status"] == "approved"
    close = {"version": c.current(source)["version"], "project_version": c.current(project)["version"],
             "evidence": "项目经理核对批准交付与有效验收后结项", "idempotency_key": uuid.uuid4().hex}
    result = c.governance.close(manager, source["id"], close)
    assert result["closeout"]["state"] == "closed" and result["closeout"]["basis_valid"]
    assert all(c.current({"id": identifier}) == before for identifier, before in finance.items())

    with pytest.raises(AccessError):
        c.cost_service.revenue.reverse(manager, "acceptance", acceptance["id"], {
            "version": c.current(deliverable)["version"], "reason": "项目权限不能扩展成财务冲销权限",
            "idempotency_key": uuid.uuid4().hex})
    assert not c.store.list(REVERSALS, c.user)
    assert all(c.current({"id": identifier}) == before for identifier, before in finance.items())

    frozen_source, frozen_project = c.current(source), c.current(project)
    policy = AccessPolicy(c.store)
    for object_key in ("project", "project_closeout"):
        denied = policy.save(c.user, object_key, {
            "version": 0, "actions": {"domain": [{"type": "admin"}]}})
        with pytest.raises(AccessError):
            c.governance.close(manager, source["id"], close)
        status = c.service.command_status(manager, project["id"], "close", close["idempotency_key"])
        assert status["found"] and status["closeout"]["state"] == "closed"
        assert not status["closeout"]["actions"]["close"]
        assert c.records.get(manager, source["id"])["id"] == source["id"]
        assert c.current(source) == frozen_source and c.current(project) == frozen_project
        policy.save(c.user, object_key, {"version": denied["version"], "actions": {}})
        assert c.governance.close(manager, source["id"], close)["replayed"]

    policy.save(c.user, "contract", {"version": 0, "actions": {"read": [{"type": "admin"}]}})
    with pytest.raises(AccessError):
        c.service.command_status(manager, project["id"], "close", close["idempotency_key"])


def test_manager_publishes_funded_plan_and_approved_change_without_other_owners_domain_authority(governance):
    c = governance
    manager = c.member
    c.calendar("2026-11-11", "2026-11-12")
    project = c.create("project", {"manager": "普通项目经理", "due_date": "2026-11-30",
        "scope": "已批准且有真实资金来源的项目", "budget": "1000"}, actor=manager)[0]
    budget = c.budget()
    baseline, baseline_source, activation = c.baseline(project, budget)
    deliverable, _ = c.delivery(project)
    foreign = {record["id"]: c.current(record) for record in (budget, baseline_source, deliverable)}
    funding_before = c.store.get(BASELINES, baseline["id"], c.user)
    with c.store._read_snapshot() as connection:
        for record in foreign.values():
            assert record["owner_id"] == c.user.user_id
            c.records.policy.require(connection, manager, record, "read", full=True)
            with pytest.raises(AccessError):
                c.records.policy.require(connection, manager, record, "domain", full=True)

    def own_source(day):
        source = c.service.create_plan(manager, {
            "project_id": project["id"], "version": c.current(project)["version"], "title": "经理负责的有资计划",
            "scope_statement": "批准范围与真实交付", "timezone": c.zone,
            "packages": [c.package(project, start=day, deliverable=deliverable)],
            "change_reason": "核实成员实际排期", "idempotency_key": uuid.uuid4().hex})["record"]
        c.processes.start(manager, {"record_id": source["id"], "definition_id": c.definition["id"],
            "idempotency_key": uuid.uuid4().hex})
        return c.current(source)

    first_source = own_source("2026-11-11")
    first = c.service.publish(manager, first_source["id"], {
        "version": first_source["version"], "project_version": c.current(project)["version"],
        "expected_plan_id": None, "change_id": None, "idempotency_key": uuid.uuid4().hex})["plan"]
    target = own_source("2026-11-12")
    change = c.governance.create_change(manager, {
        "project_id": project["id"], "version": c.current(project)["version"],
        "from_plan_id": first["id"], "to_plan_record_id": target["id"],
        "scope_impact": "范围和资金均不变，按批准时间改期", "cost_delta": "0", "currency": "CNY",
        "due_date_before": "2026-11-11", "due_date_after": "2026-11-12",
        "baseline_from_id": baseline_source["id"], "baseline_to_id": baseline_source["id"],
        "reason": "真实成员排期变化", "idempotency_key": uuid.uuid4().hex})["record"]
    c.processes.start(manager, {"record_id": change["id"], "definition_id": c.definition["id"],
        "idempotency_key": uuid.uuid4().hex})
    request = {"version": c.current(target)["version"], "project_version": c.current(project)["version"],
               "expected_plan_id": first["id"], "change_id": change["id"], "idempotency_key": uuid.uuid4().hex}
    replacement = c.service.publish(manager, target["id"], request)
    assert replacement["plan"]["id"] != first["id"]
    assert replacement["plan"]["funding_baseline_id"] == baseline["id"]
    assert c.service.publish(manager, target["id"], request)["replayed"]
    assert c.store.get(BASELINES, baseline["id"], c.user) == funding_before
    assert len(c.store.list(BASELINES, c.user)) == 1
    for identifier, before in foreign.items():
        current = c.current({"id": identifier})
        allowed_metadata = {"version", "updated_at", "domain_locks"}
        assert {key: value for key, value in current.items() if key not in allowed_metadata} == {
            key: value for key, value in before.items() if key not in allowed_metadata}

    with pytest.raises(AccessError):
        c.cost_service.activate_baseline(manager, baseline_source["id"], {
            **activation, "version": c.current(baseline_source)["version"],
            "project_version": c.current(project)["version"], "budget_version": c.current(budget)["version"],
            "idempotency_key": uuid.uuid4().hex})
    assert c.store.get(BASELINES, baseline["id"], c.user) == funding_before

    policy = AccessPolicy(c.store)
    for object_key in ("project", "project_plan", "project_change"):
        denied = policy.save(c.user, object_key, {
            "version": 0, "actions": {"domain": [{"type": "admin"}]}})
        with pytest.raises(AccessError):
            c.service.publish(manager, target["id"], request)
        status = c.service.command_status(manager, project["id"], "publish", request["idempotency_key"])
        assert status["found"] and status["plan"]["id"] == replacement["plan"]["id"]
        policy.save(c.user, object_key, {"version": denied["version"], "actions": {}})
        assert c.service.publish(manager, target["id"], request)["replayed"]
    policy.save(c.user, "budget_plan", {"version": 0, "actions": {"read": [{"type": "admin"}]}})
    with pytest.raises(AccessError):
        c.service.publish(manager, target["id"], request)
    with pytest.raises(AccessError):
        c.service.command_status(manager, project["id"], "publish", request["idempotency_key"])

