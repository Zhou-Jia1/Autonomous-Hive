from concurrent.futures import ThreadPoolExecutor
from datetime import date
from threading import Barrier

import pytest
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient
from pydantic import ValidationError

from hive.auth import Auth
from hive.enterprise.organisation import (
    ASSIGNMENTS,
    POSITIONS,
    UNITS,
    AssignmentCreate,
    AssignmentPatch,
    OrganisationService,
    PositionCreate,
    PositionPatch,
    UnitCreate,
    UnitPatch,
    install_organisation_routes,
)
from hive.store import AccessError, ConflictError, NotFoundError, Principal, Store


def colleague(store, admin, email="member@example.com"):
    auth = Auth(store)
    return auth.register(
        email, "a long enough password", "团队成员", invite_token=auth.invite(admin)
    )[0]


def company_position(service, user, name="研发公司"):
    unit = service.create_unit(user, UnitCreate(name=name, type="company"))
    position = service.create_position(user, PositionCreate(name="项目负责人", unit_id=unit["id"]))
    return unit, position


def test_directory_is_scoped_and_never_exposes_login_secrets_or_private_tasks(environment):
    store, admin, *_ = environment
    member = colleague(store, admin)
    service = OrganisationService(store)
    unit, position = company_position(service, admin)
    assignment = service.create_assignment(
        admin, AssignmentCreate(user_id=member.user_id, position_id=position["id"], start_date="2026-11-10")
    )
    private = store.create("tasks", {"title": "个人研究", "goal": "保密"}, admin)
    snapshot = service.snapshot(member, date(2026, 11, 9))
    assert {entry["id"] for entry in snapshot["units"]} == {unit["id"]}
    assert snapshot["assignments"][0]["effective"] is False
    assert service.snapshot(member, date(2026, 11, 10))["assignments"][0]["effective"] is True
    assert set(snapshot["members"][0]) == {"id", "name", "email", "role", "enabled", "status_version"}
    assert store.list("tasks", member) == []
    assert store.get("tasks", private["id"], admin)["scope"] == "private"
    outsider, _ = Auth(store).register("outsider@example.com", "a long enough password", "外部")
    assert service.snapshot(outsider)["units"] == []
    assert service.snapshot(outsider)["assignments"] == []
    assert assignment["user_id"] == member.user_id


def test_only_current_database_administrator_can_mutate(environment):
    store, admin, *_ = environment
    service = OrganisationService(store)
    member = colleague(store, admin)
    unit, position = company_position(service, admin)
    with pytest.raises(AccessError, match="管理员"):
        service.create_unit(member, UnitCreate(name="越权"))
    with pytest.raises(AccessError):
        service.create_position(member, PositionCreate(name="越权", unit_id=unit["id"]))
    with pytest.raises(AccessError):
        service.create_assignment(member, AssignmentCreate(user_id=member.user_id, position_id=position["id"]))
    forged_role = Principal(member.user_id, member.tenant_id, member.name, member.email, "admin")
    with pytest.raises(AccessError):
        service.create_unit(forged_role, UnitCreate(name="伪造角色"))
    with store._transaction() as connection:
        connection.execute("UPDATE users SET role='member' WHERE id=?", (admin.user_id,))
    with pytest.raises(AccessError):
        service.update_unit(admin, unit["id"], UnitPatch(version=unit["version"], name="旧会话越权"))


def test_cross_tenant_references_and_members_are_rejected(environment):
    store, admin, *_ = environment
    outsider, _ = Auth(store).register("other@example.com", "a long enough password", "其他团队")
    service = OrganisationService(store)
    foreign, foreign_position = company_position(service, outsider)
    _, own_position = company_position(service, admin)
    with pytest.raises(NotFoundError):
        service.create_unit(admin, UnitCreate(name="跨团队子部门", parent_id=foreign["id"]))
    with pytest.raises(NotFoundError):
        service.create_position(admin, PositionCreate(name="跨团队岗位", unit_id=foreign["id"]))
    with pytest.raises(NotFoundError):
        service.create_assignment(
            admin, AssignmentCreate(user_id=admin.user_id, position_id=foreign_position["id"])
        )
    with pytest.raises(ValueError, match="有效成员"):
        service.create_assignment(
            admin, AssignmentCreate(user_id=outsider.user_id, position_id=own_position["id"])
        )
    with pytest.raises(ValueError, match="有效成员"):
        service.create_assignment(
            admin, AssignmentCreate(user_id="missing", position_id=own_position["id"])
        )


def test_hierarchy_cycle_rejection_is_atomic_and_versions_are_checked(environment):
    store, admin, *_ = environment
    service = OrganisationService(store)
    root = service.create_unit(admin, UnitCreate(name="总部", type="company"))
    child = service.create_unit(admin, UnitCreate(name="部门", parent_id=root["id"]))
    leaf = service.create_unit(admin, UnitCreate(name="小组", parent_id=child["id"]))
    before = len(store.events(admin, limit=1000))
    with pytest.raises(ConflictError, match="环路"):
        service.update_unit(admin, root["id"], UnitPatch(version=1, parent_id=leaf["id"]))
    assert store.get(UNITS, root["id"], admin)["version"] == 1
    assert len(store.events(admin, limit=1000)) == before
    with pytest.raises(ConflictError):
        service.update_unit(admin, root["id"], UnitPatch(version=1, parent_id=root["id"]))
    changed = service.update_unit(admin, leaf["id"], UnitPatch(version=1, name="平台组"))
    assert changed["version"] == 2
    with pytest.raises(ConflictError, match="刷新"):
        service.update_unit(admin, leaf["id"], UnitPatch(version=1, name="过期修改"))
    detached = service.update_unit(admin, leaf["id"], UnitPatch(version=2, parent_id=None))
    assert detached["parent_id"] is None


def test_codes_and_active_sibling_names_are_unique(environment):
    store, admin, *_ = environment
    service = OrganisationService(store)
    first = service.create_unit(admin, UnitCreate(name="研发"))
    service.create_unit(admin, UnitCreate(name="销售", code="SALES"))
    with pytest.raises(ConflictError, match="编码"):
        service.create_unit(admin, UnitCreate(name="其他", code="sales"))
    with pytest.raises(ConflictError, match="同名"):
        service.create_unit(admin, UnitCreate(name=" 研发 "))
    service.create_position(admin, PositionCreate(name="负责人", unit_id=first["id"]))
    service.create_position(admin, PositionCreate(name="工程师", unit_id=first["id"], code="DEV"))
    with pytest.raises(ConflictError, match="编码"):
        service.create_position(admin, PositionCreate(name="架构师", unit_id=first["id"], code="dev"))
    with pytest.raises(ConflictError, match="同名"):
        service.create_position(admin, PositionCreate(name="负责人", unit_id=first["id"]))


def test_assignment_intervals_reject_overlap_allow_distinct_terms_and_check_patch(environment):
    store, admin, *_ = environment
    service = OrganisationService(store)
    _, position = company_position(service, admin)
    first = service.create_assignment(
        admin, AssignmentCreate(user_id=admin.user_id, position_id=position["id"],
                                start_date="2026-01-01", end_date="2026-06-30")
    )
    second = service.create_assignment(
        admin, AssignmentCreate(user_id=admin.user_id, position_id=position["id"],
                                start_date="2026-07-01", end_date="2026-12-31")
    )
    with pytest.raises(ConflictError, match="时间重叠"):
        service.create_assignment(
            admin, AssignmentCreate(user_id=admin.user_id, position_id=position["id"],
                                    start_date="2026-06-30", end_date="2026-07-02")
        )
    with pytest.raises(ConflictError):
        service.update_assignment(admin, first["id"], AssignmentPatch(version=1, end_date="2026-07-01"))
    with pytest.raises(ValueError, match="结束日期"):
        service.update_assignment(admin, second["id"], AssignmentPatch(version=1, end_date="2026-01-01"))
    ended = service.update_assignment(admin, second["id"], AssignmentPatch(version=1, active=False))
    assert ended["active"] is False
    service.update_assignment(admin, first["id"], AssignmentPatch(version=1, end_date="2026-08-01"))
    assert service.snapshot(admin, date(2026, 7, 2))["assignments"][0]["effective"]


def test_ending_assignments_is_required_before_disabling_a_position_and_unit(environment):
    store, admin, *_ = environment
    service = OrganisationService(store)
    unit, position = company_position(service, admin)
    assignment = service.create_assignment(
        admin, AssignmentCreate(user_id=admin.user_id, position_id=position["id"])
    )
    with pytest.raises(ConflictError, match="任职"):
        service.update_position(admin, position["id"], PositionPatch(version=1, active=False))
    with pytest.raises(ConflictError, match="岗位"):
        service.update_unit(admin, unit["id"], UnitPatch(version=1, active=False))
    service.update_assignment(admin, assignment["id"], AssignmentPatch(version=1, active=False))
    service.update_position(admin, position["id"], PositionPatch(version=1, active=False))
    service.update_unit(admin, unit["id"], UnitPatch(version=1, active=False))
    assert not service.snapshot(admin)["assignments"][0]["effective"]
    with pytest.raises(ConflictError, match="停用"):
        service.create_position(admin, PositionCreate(name="新岗位", unit_id=unit["id"]))
    with pytest.raises(ConflictError, match="停用"):
        service.create_assignment(
            admin, AssignmentCreate(user_id=admin.user_id, position_id=position["id"])
        )


def test_member_must_close_active_assignment_before_departure(environment):
    store, admin, *_ = environment
    member = colleague(store, admin)
    service = OrganisationService(store)
    _, position = company_position(service, admin)
    assignment = service.create_assignment(
        admin, AssignmentCreate(user_id=member.user_id, position_id=position["id"])
    )
    with pytest.raises(ConflictError, match="交接"):
        Auth(store).remove_member(admin, member.user_id)
    assert service.snapshot(admin)["assignments"][0]["effective"] is True
    assert service.update_assignment(
        admin, assignment["id"], AssignmentPatch(version=1, active=False)
    )["active"] is False
    Auth(store).remove_member(admin, member.user_id)
    assert service.snapshot(admin)["assignments"][0]["effective"] is False


def test_audit_failure_rolls_back_entity_and_change_events(environment, monkeypatch):
    store, admin, *_ = environment
    service = OrganisationService(store)
    original = store._event
    before = len(store.events(admin, limit=1000))

    def event(connection, user, task_id, event_type, payload, **kwargs):
        if event_type.startswith("enterprise.organization."):
            raise RuntimeError("audit unavailable")
        return original(connection, user, task_id, event_type, payload, **kwargs)

    monkeypatch.setattr(store, "_event", event)
    with pytest.raises(RuntimeError, match="audit unavailable"):
        service.create_unit(admin, UnitCreate(name="不能半提交"))
    assert store.list(UNITS, admin) == []
    assert len(store.events(admin, limit=1000)) == before


def test_concurrent_assignment_creation_commits_only_one_active_interval(environment):
    store, admin, *_ = environment
    _, position = company_position(OrganisationService(store), admin)
    stores = [Store(store.data_dir), Store(store.data_dir)]
    barrier = Barrier(2)

    def create(other_store):
        barrier.wait(timeout=10)
        try:
            OrganisationService(other_store).create_assignment(
                admin, AssignmentCreate(user_id=admin.user_id, position_id=position["id"])
            )
            return "created"
        except ConflictError:
            return "conflict"

    with ThreadPoolExecutor(max_workers=2) as executor:
        results = list(executor.map(create, stores))
    assert sorted(results) == ["conflict", "created"]
    assert len(store.list(ASSIGNMENTS, admin)) == 1


def test_contracts_reject_empty_names_unknown_fields_invalid_dates_and_empty_updates():
    with pytest.raises(ValidationError):
        UnitCreate(name=" ")
    with pytest.raises(ValidationError):
        UnitCreate(name="部门", tenant_id="another-tenant")
    with pytest.raises(ValidationError):
        AssignmentCreate(user_id="person", position_id="position", start_date="2026-02-30")
    with pytest.raises(ValidationError, match="结束日期"):
        AssignmentCreate(user_id="person", position_id="position",
                         start_date="2026-05-02", end_date="2026-05-01")
    with pytest.raises(ValidationError):
        UnitPatch(version=1)
    with pytest.raises(ValidationError):
        PositionPatch(version=1, name=None)
    with pytest.raises(ValidationError):
        AssignmentPatch(version=True, active=False)


def test_http_routes_validate_authentication_contracts_and_versions(tmp_path):
    store = Store(tmp_path)
    auth = Auth(store)
    user, token = auth.register("http@example.com", "a long enough password", "组织管理员")
    app = FastAPI()

    def principal(request: Request):
        authorization = request.headers.get("authorization", "")
        if not authorization.startswith("Bearer "):
            raise HTTPException(401)
        return auth.authenticate(authorization[7:])

    @app.exception_handler(ValueError)
    async def error_handler(request, error):
        status = 403 if isinstance(error, AccessError) else 404 if isinstance(error, NotFoundError) else 422
        if isinstance(error, ConflictError):
            status = 409
        return JSONResponse({"detail": str(error)}, status_code=status)

    install_organisation_routes(app, store, principal)
    with TestClient(app) as client:
        assert client.get("/api/enterprise/organization").status_code == 401
        client.headers["Authorization"] = f"Bearer {token}"
        assert client.post("/api/enterprise/organization/units", json={"name": "研发公司", "secret": 1}).status_code == 422
        unit = client.post("/api/enterprise/organization/units", json={"name": "研发公司", "type": "company"}).json()
        position = client.post("/api/enterprise/organization/positions", json={"name": "负责人", "unit_id": unit["id"]}).json()
        response = client.post("/api/enterprise/organization/assignments", json={"user_id": user.user_id, "position_id": position["id"]})
        assert response.status_code == 200
        assignment = response.json()
        snapshot = client.get("/api/enterprise/organization?as_of=2026-11-10").json()
        assert len(snapshot["units"]) == len(snapshot["positions"]) == len(snapshot["assignments"]) == 1
        assert client.patch(f"/api/enterprise/organization/units/{unit['id']}", json={"version": 1, "name": "研发中心"}).status_code == 200
        assert client.patch(f"/api/enterprise/organization/units/{unit['id']}", json={"version": 1, "name": "过期"}).status_code == 409
        assert client.delete(f"/api/enterprise/organization/assignments/{assignment['id']}").status_code == 422
        assert client.delete(f"/api/enterprise/organization/assignments/{assignment['id']}?version=1").json()["active"] is False
        audits = [e for e in store.events(user, limit=1000) if e["event_type"].startswith("enterprise.organization.")]
        assert len(audits) == 5
        assert all(event["payload"]["actor_id"] == user.user_id for event in audits)
        assert {item["kind"] for item in [unit, position]} == {UNITS, POSITIONS}
