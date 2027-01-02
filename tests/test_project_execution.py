"""Independent project execution contracts against real approved records and databases.

The fixture uses actual app schemas, workflow approval, project funding and
on-disk delivery evidence. Concurrency assertions observe persisted capacity
reservations, rather than trusting a command's response or a mocked store.
"""
import io
import json
import uuid
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from copy import deepcopy
from threading import Barrier
from types import SimpleNamespace

import pytest
from test_enterprise_decimal import decimal_case as decimal_fixture
from test_enterprise_decimal import decimal_pg_url as decimal_pg_fixture
from test_project_cost import project_cost as cost_fixture

from hive.enterprise.apps import APP_BY_KEY
from hive.enterprise.permissions import AccessPolicy
from hive.enterprise.records import RECORDS
from hive.store import AccessError, ConflictError

decimal_case = decimal_fixture
decimal_pg_url = decimal_pg_fixture
project_cost = cost_fixture


@pytest.fixture
def execution(project_cost):
    from hive.enterprise.project_execution import ProjectExecutionService

    c = project_cost
    c.records.install(c.user, APP_BY_KEY["project_execution"])
    service = ProjectExecutionService(c.store)
    zone = "Asia/Shanghai"

    def approve(record):
        c.processes.start(c.user, {"record_id": record["id"], "definition_id": c.definition["id"],
                                 "idempotency_key": "approve-" + record["id"]})
        return c.current(record)

    def funded_project():
        project, budget = c.project(), c.budget("10000")
        baseline, baseline_source, _ = c.baseline(project, budget, "600")
        return c.current(project), budget, baseline, baseline_source

    def delivery(project, *, actor=None):
        return c.create("deliverable", {"project_id": project["id"], "acceptance": "检查实际交付物"},
                        material=True, actor=actor or c.user)

    def package(project, *, key="work-a", start="2026-11-11", end=None, hours="4", predecessors=(),
                member=None, deliverable=None):
        deliverable = deliverable or delivery(project)[0]
        return {"key": key, "title": "明确交付任务 " + key, "deliverable_id": deliverable["id"],
                "assignee_id": (member or c.member).user_id, "start_date": start, "end_date": end or start,
                "daily_hours": hours, "predecessors": list(predecessors), "description": "批准范围内的实际工作"}

    def calendar(*days, hours="8", member=None, timezone=zone):
        return service.set_capacity(c.user, {
            "member_id": (member or c.member).user_id, "timezone": timezone,
            "days": [{"date": day, "available_hours": hours, "version": 0} for day in days],
            "reason": "核实成员明确可用工时", "idempotency_key": uuid.uuid4().hex,
        })

    def source(project, packages=None, *, timezone=zone, approve_source=True, scope_statement="经批准范围及交付计划"):
        result = service.create_plan(c.user, {
            "project_id": project["id"], "version": c.current(project)["version"],
            "title": "批准项目执行计划", "scope_statement": scope_statement, "timezone": timezone,
            "packages": packages or [package(project)], "change_reason": "首次计划或受控修订",
            "idempotency_key": uuid.uuid4().hex,
        })
        record = result["record"]
        return approve(record) if approve_source else record

    def publish(project, record, *, previous=None, change=None, key=None):
        body = {"version": c.current(record)["version"], "project_version": c.current(project)["version"],
                "expected_plan_id": previous["id"] if previous else None,
                "change_id": change["id"] if change else None, "idempotency_key": key or uuid.uuid4().hex}
        return service.publish(c.user, record["id"], body), body

    def works(project):
        from hive.enterprise.project_execution import WORKS
        return [item for item in c.store.list(WORKS, c.user) if item["project_id"] == project["id"]]

    def act(work, action, *, actor=None, material=None, result_record=None, key=None):
        from hive.enterprise.project_execution import WORKS
        body = {"version": c.store.get(WORKS, work["id"], c.user)["version"], "action": action,
                "evidence": "成员核实真实执行与交付", "idempotency_key": key or uuid.uuid4().hex}
        if material:
            body["material_id"] = material["id"]
        if result_record:
            body["result_record_id"] = result_record["id"]
        return service.act(actor or c.member, work["id"], body), body

    return SimpleNamespace(**{**vars(c), **locals(), "cost_service": c.service, "service": service})


def test_approved_source_publishes_real_delivery_and_preserves_cost_basis(execution):
    c = execution
    project, budget, baseline, baseline_source = c.funded_project()
    fixed = {record["id"]: deepcopy(c.current(record))["values"]
             for record in (project, budget, baseline_source)}
    expense, material = c.expense("12.34")
    c.post(project, expense, material, baseline)
    totals = c.cost_service.summary(c.user, project["id"])["totals"]
    c.calendar("2026-11-11")
    record = c.source(project)
    result, body = c.publish(project, record, key="first-publish")
    assert result["plan"]["project_id"] == project["id"]
    assert c.service.publish(c.user, record["id"], body)["replayed"]
    assert c.current(record)["status"] == "approved"
    assert len(c.works(project)) == 1
    assert c.cost_service.summary(c.user, project["id"])["totals"] == totals
    assert all(c.current({"id": identifier})["values"] == values for identifier, values in fixed.items())


def test_capacity_requires_an_explicit_calendar_and_cannot_hide_an_unknown_day(execution):
    c = execution
    project = c.project()
    record = c.source(project, [c.package(project, end="2026-11-12")])
    with pytest.raises(ConflictError):
        c.publish(project, record)
    assert not c.works(project)
    c.calendar("2026-11-11")
    with pytest.raises(ConflictError):
        c.publish(project, record)
    assert not c.works(project)
    c.calendar("2026-11-12")
    assert c.publish(project, record)[0]["plan"]


def test_two_projects_compete_atomically_for_the_same_member_day(execution):
    c = execution
    c.calendar("2026-11-11")
    pairs = [(p, c.source(p, [c.package(p, hours="6")])) for p in (c.project(), c.project())]
    gate = Barrier(2)

    def attempt(pair):
        gate.wait(timeout=10)
        try:
            return c.publish(*pair)[0]
        except ConflictError:
            return None

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(attempt, pairs))
    assert sum(result is not None for result in results) == 1
    assert sum(len(c.works(project)) for project, _ in pairs) == 1
    capacity = c.service.capacity(c.user, c.member.user_id, "2026-11-11", "2026-11-11", c.zone)
    assert capacity["days"][0]["occupied_hours"] == "6"
    assert capacity["days"][0]["remaining_hours"] == "2"


def test_one_member_calendar_prevents_same_day_capacity_relabelled_into_another_timezone(execution):
    c = execution
    c.calendar("2026-11-11")
    project = c.project()
    c.publish(project, c.source(project, [c.package(project, hours="8")]))
    with pytest.raises((ConflictError, ValueError)):
        c.calendar("2026-11-11", timezone="America/Los_Angeles")
    other = c.project()
    with pytest.raises((ConflictError, ValueError)):
        c.publish(other, c.source(other, [c.package(other, hours="8")], timezone="America/Los_Angeles"))
    assert not c.works(other)


@pytest.mark.parametrize("malformation", ["cycle", "foreign_delivery", "duplicate", "overlap"])
def test_graph_and_delivery_validation_precedes_persistence(execution, malformation):
    c = execution
    c.calendar("2026-11-11", "2026-11-12")
    project = c.project()
    first = c.package(project)
    second = c.package(project, key="work-b", start="2026-11-12", predecessors=["work-a"])
    if malformation == "cycle":
        first["predecessors"] = ["work-b"]
    elif malformation == "foreign_delivery":
        second["deliverable_id"] = c.delivery(c.project())[0]["id"]
    elif malformation == "duplicate":
        second["key"] = first["key"]
    else:
        second["start_date"] = first["start_date"]
    with pytest.raises((ConflictError, ValueError)):
        c.publish(project, c.source(project, [first, second]))
    assert not c.works(project)


def test_unapproved_plan_and_incompatible_scope_cannot_reserve_capacity(execution):
    c = execution
    c.calendar("2026-11-11")
    project = c.project()
    source = c.source(project, approve_source=False)
    with pytest.raises(ConflictError):
        c.publish(project, source)
    c.approve(source)
    c.store.update(RECORDS, source["id"], c.user, {"scope": "private"})
    with pytest.raises(AccessError):
        c.publish(project, source)
    assert not c.works(project)


def test_predecessor_completion_and_real_delivery_evidence_gate_assignee_actions(execution):
    c = execution
    c.calendar("2026-11-11", "2026-11-12")
    project = c.project()
    first_delivery, first_material = c.delivery(project)
    second_delivery, second_material = c.delivery(project)
    packages = [c.package(project, deliverable=first_delivery), c.package(project, key="work-b",
                start="2026-11-12", predecessors=["work-a"], deliverable=second_delivery)]
    c.publish(project, c.source(project, packages))
    first, second = sorted(c.works(project), key=lambda work: work["key"])
    with pytest.raises(ConflictError):
        c.act(second, "start", actor=c.member)
    c.act(first, "start", actor=c.member)
    with pytest.raises((ConflictError, ValueError)):
        c.act(first, "complete", actor=c.member)
    with pytest.raises((AccessError, ConflictError)):
        c.act(first, "complete", actor=c.member, material=second_material)
    c.act(first, "complete", actor=c.member, material=first_material)
    c.act(second, "start", actor=c.member)
    _, path = c.materials.download(c.user, second_material["id"])
    path.write_bytes(b"changed after approved upload")
    with pytest.raises(ConflictError):
        c.act(second, "complete", actor=c.member, material=second_material)


def test_publish_recovers_durable_commit_without_duplicate_capacity_and_rechecks_authority(execution, monkeypatch):
    from hive.enterprise.project_execution import PLANS, RESERVATIONS

    c = execution
    c.calendar("2026-11-11")
    project = c.project()
    source = c.source(project)
    body = {"version": source["version"], "project_version": c.current(project)["version"],
            "expected_plan_id": None, "change_id": None, "idempotency_key": "lost-publish"}
    transaction = c.store._transaction

    @contextmanager
    def lost_response():
        with transaction() as connection:
            yield connection
        raise ConnectionError("response lost after durable COMMIT")

    with monkeypatch.context() as patch:
        patch.setattr(c.store, "_transaction", lost_response)
        with pytest.raises(ConnectionError, match="durable COMMIT"):
            c.service.publish(c.user, source["id"], body)
    replay = c.service.publish(c.user, source["id"], body)
    assert replay["replayed"]
    assert len(c.store.list(PLANS, c.user)) == len(c.works(project)) == 1
    assert len(c.store.list(RESERVATIONS, c.user)) == 1
    AccessPolicy(c.store).save(c.user, "project_plan", {
        "version": 0, "actions": {"domain": []}},
    )
    with pytest.raises(AccessError):
        c.service.publish(c.user, source["id"], body)


@pytest.mark.parametrize("malformation", ["object", "invalid_json", "numeric_hours", "cycle", "foreign_predecessor"])
def test_standard_record_approval_cannot_bypass_the_typed_plan_graph(execution, malformation):
    c = execution
    c.calendar("2026-11-11", "2026-11-12")
    project = c.project()
    packages = [c.package(project), c.package(project, key="work-b", start="2026-11-12")]
    if malformation == "numeric_hours":
        packages[0]["daily_hours"] = 4
    elif malformation == "cycle":
        packages[0]["predecessors"] = ["work-b"]
        packages[1]["predecessors"] = ["work-a"]
    elif malformation == "foreign_predecessor":
        packages[1]["predecessors"] = ["work-in-another-plan"]
    graph = "{not valid JSON" if malformation == "invalid_json" else json.dumps(
        {"work_packages": packages} if malformation == "object" else packages,
    )
    source = c.create("project_plan", {"project_id": project["id"], "timezone": c.zone,
        "scope_statement": "标准表单直接录入", "work_packages": graph, "change_reason": "须领域重新校验"})[0]
    with pytest.raises((ConflictError, ValueError)):
        c.publish(project, source)
    assert not c.works(project)


def test_publish_failure_rolls_back_source_parent_versions_and_capacity(execution, monkeypatch):
    from hive.enterprise.project_execution import COMMANDS, PLANS, RESERVATIONS

    c = execution
    c.calendar("2026-11-11")
    project = c.project()
    source = c.source(project)
    before_records = (deepcopy(c.current(project)), deepcopy(c.current(source)))
    before_commands = deepcopy(c.store.list(COMMANDS, c.user))
    create = c.store._create

    def fail_command(connection, kind, *args, **kwargs):
        if kind == COMMANDS:
            raise RuntimeError("injected failure persisting execution command")
        return create(connection, kind, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(c.store, "_create", fail_command)
        with pytest.raises(RuntimeError, match="execution command"):
            c.publish(project, source)
    assert not c.store.list(PLANS, c.user) and not c.store.list(RESERVATIONS, c.user)
    assert not c.works(project)
    assert c.store.list(COMMANDS, c.user) == before_commands
    assert (c.current(project), c.current(source)) == before_records
    assert c.publish(project, source)[0]["plan"]


def test_same_approved_source_cannot_publish_twice_under_different_command_keys(execution):
    from hive.enterprise.project_execution import PLANS, RESERVATIONS

    c = execution
    c.calendar("2026-11-11")
    project = c.project()
    source = c.source(project)
    c.publish(project, source)
    with pytest.raises(ConflictError):
        c.publish(project, source)
    assert len(c.store.list(PLANS, c.user)) == len(c.store.list(RESERVATIONS, c.user)) == 1


def test_current_member_suspension_rejects_an_already_committed_work_action_replay(execution, monkeypatch):
    from hive.enterprise.project_execution import WORK_EVENTS, WORKS

    c = execution
    c.calendar("2026-11-11")
    project = c.project()
    c.publish(project, c.source(project))
    work = c.works(project)[0]
    body = {"version": work["version"], "action": "start", "evidence": "成员实际开工",
            "idempotency_key": "member-lost-start"}
    transaction = c.store._transaction

    @contextmanager
    def lost_response():
        with transaction() as connection:
            yield connection
        raise ConnectionError("response lost after durable COMMIT")

    with monkeypatch.context() as patch:
        patch.setattr(c.store, "_transaction", lost_response)
        with pytest.raises(ConnectionError):
            c.service.act(c.member, work["id"], body)
    assert c.service.act(c.member, work["id"], body)["replayed"]
    count = len(c.store.list(WORK_EVENTS, c.user))
    c.auth.set_member_status(c.user, c.member.user_id, {
        "version": 0, "enabled": False, "reason": "暂停后重新验证所有执行权限",
    })
    with pytest.raises(AccessError):
        c.service.act(c.member, work["id"], body)
    assert c.store.get(WORKS, work["id"], c.user)["state"] == "in_progress"
    assert len(c.store.list(WORK_EVENTS, c.user)) == count


@pytest.mark.parametrize("decimal_case", ["postgres"], indirect=True)
def test_postgres_publish_summary_does_not_lock_unrelated_historical_delivery(execution):
    c = execution
    c.calendar("2026-11-11", "2026-11-12")
    first = c.project()
    first_delivery = c.delivery(first)[0]
    c.publish(first, c.source(first, [c.package(first, deliverable=first_delivery)]))
    second = c.project()
    source = c.source(second, [c.package(second, start="2026-11-12")])
    with ThreadPoolExecutor(max_workers=1) as pool, c.store._transaction() as connection:
        c.store._get(connection, RECORDS, first_delivery["id"], c.user, write=True)
        result, _ = pool.submit(c.publish, second, source).result(timeout=8)
        assert result["plan"]["project_id"] == second["id"]


@pytest.mark.parametrize("decimal_case", ["postgres"], indirect=True)
def test_postgres_two_member_plans_lock_in_one_order_and_cannot_overallocate(execution):
    c = execution
    colleague, _ = c.auth.register("execution-colleague@test.local", "project member password", "另一个成员",
                                   invite_token=c.auth.invite(c.user))
    for member in (c.member, colleague):
        c.calendar("2026-11-11", hours="4", member=member)
    pairs = []
    for members in ((c.member, colleague), (colleague, c.member)):
        project = c.project()
        packages = [c.package(project, key="work-" + str(index), member=member, hours="3")
                    for index, member in enumerate(members)]
        pairs.append((project, c.source(project, packages)))
    gate = Barrier(2)

    def attempt(pair):
        gate.wait(timeout=10)
        try:
            return c.publish(*pair)[0]
        except ConflictError:
            return None

    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(attempt, pair) for pair in pairs]
        results = [future.result(timeout=15) for future in futures]
    assert sum(result is not None for result in results) == 1
    for member in (c.member, colleague):
        capacity = c.service.capacity(c.user, member.user_id, "2026-11-11", "2026-11-11", c.zone)
        assert capacity["days"][0]["occupied_hours"] == "3"
        assert capacity["days"][0]["remaining_hours"] == "1"


def test_work_completion_releases_future_days_but_preserves_past_capacity_evidence(execution, monkeypatch):
    c = execution
    c.calendar("2026-11-09", "2026-11-10", "2026-11-11")
    project = c.project()
    delivery, material = c.delivery(project)
    monkeypatch.setattr(c.service, "_today", lambda timezone: "2026-11-09")
    c.publish(project, c.source(project, [c.package(project, start="2026-11-09", end="2026-11-11",
                                                   deliverable=delivery)]))
    work = c.works(project)[0]
    c.act(work, "start")
    monkeypatch.setattr(c.service, "_today", lambda timezone: "2026-11-10")
    c.act(work, "complete", material=material)
    capacity = c.service.capacity(c.user, c.member.user_id, "2026-11-09", "2026-11-11", c.zone)
    assert [day["occupied_hours"] for day in capacity["days"]] == ["4", "0", "0"]
    with pytest.raises(ConflictError):
        c.service.set_capacity(c.user, {"member_id": c.member.user_id, "timezone": c.zone,
            "days": [{"date": "2026-11-09", "available_hours": "3", "version": capacity["days"][0]["version"]}],
            "reason": "不能抹去历史工时占用", "idempotency_key": "lower-past-capacity"})


def test_restricted_plan_field_keeps_empty_and_populated_capacity_totals_private(execution):
    c = execution
    c.calendar("2026-11-11", "2026-11-12")
    project = c.project()
    c.publish(project, c.source(project))
    AccessPolicy(c.store).save(c.user, "project_plan", {"version": 0,
        "fields": {"work_packages": {"read": [{"type": "owner"}]}}})
    empty = c.service.capacity(c.member, c.member.user_id, "2026-11-12", "2026-11-12", c.zone)
    occupied = c.service.capacity(c.member, c.member.user_id, "2026-11-11", "2026-11-11", c.zone)
    for result in (empty, occupied):
        assert result["totals_visibility"] == "restricted"
        assert result["days"][0]["occupied_hours"] is None
        assert result["days"][0]["remaining_hours"] is None
        assert result["days"][0]["allocations"] == []


def test_draft_creation_replays_original_request_after_parent_version_changes_but_rejects_different_version(execution):
    c = execution
    c.calendar("2026-11-11")
    project = c.project()
    body = {"project_id": project["id"], "version": c.current(project)["version"], "title": "固定原请求",
            "scope_statement": "原批准范围", "timezone": c.zone, "packages": [c.package(project)],
            "change_reason": "明确原请求摘要", "idempotency_key": "recover-draft"}
    created = c.service.create_plan(c.user, body)
    c.approve(created["record"])
    c.publish(project, created["record"])
    replay = c.service.create_plan(c.user, body)
    assert replay["replayed"] and replay["record"]["id"] == created["record"]["id"]
    with pytest.raises(ConflictError):
        c.service.create_plan(c.user, {**body, "version": body["version"] + 1})


def test_member_can_create_a_new_physical_result_after_start_without_overwriting_planned_delivery(execution):
    from hive.enterprise.project_execution import WORKS

    c = execution
    c.calendar("2026-11-11")
    project = c.project()
    planned = c.create("deliverable", {"project_id": project["id"], "acceptance": "计划目标，工作尚未产出文件"})[0]
    c.publish(project, c.source(project, [c.package(project, deliverable=planned)]))
    work = c.works(project)[0]
    fixed_project, fixed_planned = deepcopy(c.current(project)["values"]), deepcopy(c.current(planned)["values"])
    c.act(work, "start")
    result, _ = c.create("deliverable", {"project_id": project["id"], "acceptance": "实际开工后编制的新成果"},
                         approve=False, actor=c.member)
    material = c.materials.upload(c.member, result["id"], result["version"], uuid.uuid4().hex,
        "actual-implementation-result.txt", io.BytesIO(b"Produced after work start: verified implementation result.\n"))["material"]
    c.processes.start(c.member, {"record_id": result["id"], "definition_id": c.definition["id"],
                                "idempotency_key": "approve-new-actual-result"})
    c.act(work, "complete", result_record=result, material=material)
    actual = c.store.get(WORKS, work["id"], c.user)
    assert actual["actual_deliverable_id"] == result["id"]
    assert actual["actual_material_id"] == material["id"]
    assert actual["deliverable_id"] == planned["id"]
    assert c.current(project)["values"] == fixed_project and c.current(planned)["values"] == fixed_planned


@pytest.mark.parametrize("invalid", ["unapproved", "foreign_project", "private"])
def test_actual_result_must_be_approved_visible_and_belong_to_this_project(execution, invalid):
    c = execution
    c.calendar("2026-11-11")
    project = c.project()
    c.publish(project, c.source(project))
    work = c.works(project)[0]
    c.act(work, "start")
    parent = c.project() if invalid == "foreign_project" else project
    result, material = c.create("deliverable", {"project_id": parent["id"], "acceptance": "实际工作成果"},
                                material=True, approve=invalid != "unapproved")
    if invalid == "private":
        c.store.update(RECORDS, result["id"], c.user, {"scope": "private"})
    with pytest.raises((AccessError, ConflictError, ValueError)):
        c.act(work, "complete", result_record=result, material=material)
    assert c.works(project)[0]["state"] == "in_progress"


def test_actual_result_current_access_is_rechecked_by_reads_and_committed_action_recovery(execution):
    c = execution
    c.calendar("2026-11-11", "2026-11-12")
    project = c.project()
    c.publish(project, c.source(project, [c.package(project), c.package(project, key="work-b",
        start="2026-11-12", predecessors=["work-a"])]))
    work, successor = sorted(c.works(project), key=lambda item: item["key"])
    c.act(work, "start")
    result, material = c.delivery(project)
    _, body = c.act(work, "complete", result_record=result, material=material, key="actual-result-completion")
    assert c.service.act(c.member, work["id"], body)["replayed"]
    c.store.update(RECORDS, result["id"], c.user, {"scope": "private"})
    with pytest.raises(AccessError):
        c.service.act(c.member, work["id"], body)
    with pytest.raises(AccessError):
        c.act(successor, "start")
    summary = c.service.summary(c.member, project["id"])
    assert result["id"] not in str(summary) and material["id"] not in str(summary)
    assert summary["totals_visibility"] == "restricted"
    assert all(value is None for value in summary["totals"].values())
