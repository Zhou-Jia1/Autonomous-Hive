"""Tenant-scoped organisation, positions and time-bounded assignments.

The organisation directory never changes the access rules of existing tasks or memories.
All mutations and their audit events commit in one existing Store transaction.
"""

from __future__ import annotations

from datetime import UTC, date, datetime
from typing import Annotated, Literal

from fastapi import Depends, Query
from pydantic import BaseModel, ConfigDict, Field, StrictInt, StringConstraints, model_validator

from hive.store import ConflictError, NotFoundError

UNITS = "enterprise_units"
POSITIONS = "enterprise_positions"
ASSIGNMENTS = "enterprise_assignments"

Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=160)]
Identifier = Annotated[
    str, StringConstraints(min_length=1, max_length=128, pattern=r"^[A-Za-z0-9][A-Za-z0-9_-]*$")
]
Code = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=64)]


class OrganisationContract(BaseModel):
    model_config = ConfigDict(extra="forbid")


class UnitCreate(OrganisationContract):
    name: Name
    type: Literal["company", "department"] = "department"
    parent_id: Identifier | None = None
    code: Code | None = None


class UnitPatch(OrganisationContract):
    version: StrictInt = Field(ge=1)
    name: Name | None = None
    parent_id: Identifier | None = None
    code: Code | None = None
    active: bool | None = None

    @model_validator(mode="after")
    def changes_required(self):
        if not self.model_fields_set - {"version"}:
            raise ValueError("请至少填写一项组织变更。")
        if "name" in self.model_fields_set and self.name is None:
            raise ValueError("组织名称不能为空。")
        if "active" in self.model_fields_set and self.active is None:
            raise ValueError("启用状态不能为空。")
        return self


class PositionCreate(OrganisationContract):
    name: Name
    unit_id: Identifier
    code: Code | None = None


class PositionPatch(OrganisationContract):
    version: StrictInt = Field(ge=1)
    name: Name | None = None
    code: Code | None = None
    active: bool | None = None

    @model_validator(mode="after")
    def changes_required(self):
        if not self.model_fields_set - {"version"}:
            raise ValueError("请至少填写一项岗位变更。")
        if "name" in self.model_fields_set and self.name is None:
            raise ValueError("岗位名称不能为空。")
        if "active" in self.model_fields_set and self.active is None:
            raise ValueError("启用状态不能为空。")
        return self


class AssignmentCreate(OrganisationContract):
    user_id: Identifier
    position_id: Identifier
    start_date: date | None = None
    end_date: date | None = None

    @model_validator(mode="after")
    def valid_dates(self):
        if self.start_date and self.end_date and self.end_date < self.start_date:
            raise ValueError("任职结束日期不能早于开始日期。")
        return self


class AssignmentPatch(OrganisationContract):
    version: StrictInt = Field(ge=1)
    active: bool | None = None
    start_date: date | None = None
    end_date: date | None = None

    @model_validator(mode="after")
    def changes_required(self):
        if not self.model_fields_set - {"version"}:
            raise ValueError("请至少填写一项任职变更。")
        if "active" in self.model_fields_set and self.active is None:
            raise ValueError("启用状态不能为空。")
        return self


def _today():
    return datetime.now(UTC).date()


def _interval(assignment):
    start = date.fromisoformat(assignment["start_date"]) if assignment.get("start_date") else date.min
    end = date.fromisoformat(assignment["end_date"]) if assignment.get("end_date") else date.max
    if end < start:
        raise ValueError("任职结束日期不能早于开始日期。")
    return start, end


class OrganisationService:
    def __init__(self, store):
        self.store = store

    def _lock_admin(self, connection, user):
        from hive.enterprise.lifecycle import membership_guard

        membership_guard(self.store, connection, user.tenant_id)
        from hive.enterprise.tool_read_access import authority_mutation_guard
        authority_mutation_guard(self.store,connection,user)
        # SQLite's BEGIN IMMEDIATE already serialises writers. The PostgreSQL adapter
        # needs a tenant lock so two concurrent hierarchy edits cannot create a cycle.
        if hasattr(self.store, "pool"):
            connection.execute(
                "SELECT pg_advisory_xact_lock(hashtextextended(?,0))",
                (f"enterprise:organisation:{user.tenant_id}",),
            )
        from hive.identity import active_principal

        active_principal(self.store, connection, user, admin=True, lock=True)

    def _get(self, connection, kind, identifier, user):
        try:
            return self.store._get(connection, kind, identifier, user)
        except NotFoundError as error:
            raise NotFoundError("当前团队中未找到该组织、岗位或任职。") from error

    def _all(self, connection, kind, user):
        return [
            self.store._document(row)
            for row in connection.execute(
                "SELECT * FROM documents WHERE kind=? AND tenant_id=? ORDER BY created_at,id",
                (kind, user.tenant_id),
            )
        ]

    def _audit(self, connection, user, operation, entity, changes):
        self.store._event(
            connection, user, None, f"enterprise.organization.{operation}",
            {"entity_id": entity["id"], "entity_kind": entity["kind"],
             "actor_id": user.user_id, "changes": changes},
            scope="team", source_kind=entity["kind"], source_id=entity["id"],
        )

    def _active_unit(self, connection, unit_id, user, forbidden_id=None, require_active=True):
        visited = set()
        current_id = unit_id
        first = None
        while current_id:
            if current_id == forbidden_id or current_id in visited:
                raise ConflictError("组织层级不能指向自身或形成环路。")
            visited.add(current_id)
            unit = self._get(connection, UNITS, current_id, user)
            if first is None:
                first = unit
            if require_active and not unit.get("active", True):
                raise ConflictError("所选组织或上级组织已停用。")
            current_id = unit.get("parent_id")
        return first

    def _unique(self, connection, kind, candidate, user):
        for other in self._all(connection, kind, user):
            if other["id"] == candidate.get("id"):
                continue
            if candidate.get("code") and (other.get("code") or "").casefold() == candidate["code"].casefold():
                raise ConflictError("当前团队中已存在相同编码。")
            parent_key = "parent_id" if kind == UNITS else "unit_id"
            if (
                candidate.get("active", True) and other.get("active", True)
                and candidate.get(parent_key) == other.get(parent_key)
                and candidate["name"].casefold() == other["name"].casefold()
            ):
                raise ConflictError("同一上级范围内已存在同名的有效组织或岗位。")

    @staticmethod
    def _version(document, expected):
        if document["version"] != expected:
            raise ConflictError("记录已发生变更，请刷新后再操作。")

    def snapshot(self, user, as_of=None):
        as_of = as_of or _today()
        with self.store._read_snapshot() as connection:
            from hive.identity import active_principal, member_state

            user = active_principal(self.store, connection, user)
            units = self._all(connection, UNITS, user)
            positions = self._all(connection, POSITIONS, user)
            assignments = self._all(connection, ASSIGNMENTS, user)
            members = [
                {"id": row["id"], "name": row["name"], "email": row["email"], "role": row["role"],
                 **{key: value for key, value in member_state(self.store, connection, user.tenant_id, row["id"]).items()
                    if key in {"enabled", "status_version"}}}
                for row in connection.execute(
                    "SELECT id,name,email,role FROM users WHERE tenant_id=? ORDER BY name,id", (user.tenant_id,)
                )
            ]
        units_by_id = {unit["id"]: unit for unit in units}
        positions_by_id = {position["id"]: position for position in positions}

        def unit_enabled(unit_id):
            seen = set()
            while unit_id:
                unit = units_by_id.get(unit_id)
                if unit is None or unit_id in seen or not unit.get("active", True):
                    return False
                seen.add(unit_id)
                unit_id = unit.get("parent_id")
            return True

        for assignment in assignments:
            position = positions_by_id.get(assignment["position_id"])
            start, end = _interval(assignment)
            assignment["effective"] = bool(
                assignment.get("active", True) and position and position.get("active", True)
                and unit_enabled(position["unit_id"]) and start <= as_of <= end
                and any(member["id"] == assignment["user_id"] and member["enabled"] for member in members)
            )
        return {"units": units, "positions": positions, "assignments": assignments, "members": members,
                "as_of": as_of.isoformat()}

    def create_unit(self, user, body: UnitCreate):
        fields = {**body.model_dump(mode="json"), "active": True}
        with self.store._transaction() as connection:
            self._lock_admin(connection, user)
            if body.parent_id:
                self._active_unit(connection, body.parent_id, user)
            self._unique(connection, UNITS, fields, user)
            document = self.store._create(connection, UNITS, fields, user, "team", None)
            self._audit(connection, user, "unit.created", document, fields)
            return document

    def update_unit(self, user, identifier, body: UnitPatch):
        changes = body.model_dump(mode="json", exclude_unset=True, exclude={"version"})
        with self.store._transaction() as connection:
            self._lock_admin(connection, user)
            document = self._get(connection, UNITS, identifier, user)
            self._version(document, body.version)
            candidate = {**document, **changes}
            if candidate.get("parent_id"):
                self._active_unit(
                    connection, candidate["parent_id"], user, forbidden_id=identifier,
                    require_active=candidate.get("active", True),
                )
            if candidate.get("active", True) is False:
                if any(unit.get("parent_id") == identifier and unit.get("active", True)
                       for unit in self._all(connection, UNITS, user)):
                    raise ConflictError("请先移交或停用下级组织，再停用该组织。")
                if any(position["unit_id"] == identifier and position.get("active", True)
                       for position in self._all(connection, POSITIONS, user)):
                    raise ConflictError("请先停用该组织的有效岗位，再停用组织。")
            self._unique(connection, UNITS, candidate, user)
            updated = self.store._update(connection, document, user, changes, body.version)
            self._audit(connection, user, "unit.updated", updated, changes)
            return updated

    def create_position(self, user, body: PositionCreate):
        fields = {**body.model_dump(mode="json"), "active": True}
        with self.store._transaction() as connection:
            self._lock_admin(connection, user)
            self._active_unit(connection, body.unit_id, user)
            self._unique(connection, POSITIONS, fields, user)
            document = self.store._create(connection, POSITIONS, fields, user, "team", None)
            self._audit(connection, user, "position.created", document, fields)
            return document

    def update_position(self, user, identifier, body: PositionPatch):
        changes = body.model_dump(mode="json", exclude_unset=True, exclude={"version"})
        with self.store._transaction() as connection:
            self._lock_admin(connection, user)
            document = self._get(connection, POSITIONS, identifier, user)
            self._version(document, body.version)
            candidate = {**document, **changes}
            if candidate.get("active", True):
                self._active_unit(connection, candidate["unit_id"], user)
            else:
                if any(assignment["position_id"] == identifier and assignment.get("active", True)
                       and _interval(assignment)[1] >= _today()
                       for assignment in self._all(connection, ASSIGNMENTS, user)):
                    raise ConflictError("岗位仍有当前或未来任职，请先交接或结束任职。")
            self._unique(connection, POSITIONS, candidate, user)
            updated = self.store._update(connection, document, user, changes, body.version)
            self._audit(connection, user, "position.updated", updated, changes)
            return updated

    def _validate_assignment(self, connection, candidate, user):
        start, end = _interval(candidate)
        if not candidate.get("active", True):
            return
        member = connection.execute(
            "SELECT id FROM users WHERE id=? AND tenant_id=?", (candidate["user_id"], user.tenant_id)
        ).fetchone()
        if member is None:
            raise ValueError("任职人员不是当前团队的有效成员。")
        from hive.identity import active_principal
        from hive.store import Principal

        active_principal(self.store, connection, Principal(candidate["user_id"], user.tenant_id, "", ""))
        position = self._get(connection, POSITIONS, candidate["position_id"], user)
        if not position.get("active", True):
            raise ConflictError("不能向已停用岗位添加有效任职。")
        self._active_unit(connection, position["unit_id"], user)
        for other in self._all(connection, ASSIGNMENTS, user):
            if other["id"] == candidate.get("id") or not other.get("active", True):
                continue
            if other["user_id"] != candidate["user_id"] or other["position_id"] != candidate["position_id"]:
                continue
            other_start, other_end = _interval(other)
            if start <= other_end and other_start <= end:
                raise ConflictError("该人员在相同岗位已有时间重叠的有效任职。")

    def create_assignment(self, user, body: AssignmentCreate):
        fields = {**body.model_dump(mode="json"), "active": True}
        with self.store._transaction() as connection:
            self._lock_admin(connection, user)
            self._validate_assignment(connection, fields, user)
            position = self._get(connection, POSITIONS, body.position_id, user)
            fields["unit_id"] = position["unit_id"]
            document = self.store._create(connection, ASSIGNMENTS, fields, user, "team", None)
            self._audit(connection, user, "assignment.created", document, fields)
            return document

    def update_assignment(self, user, identifier, body: AssignmentPatch):
        changes = body.model_dump(mode="json", exclude_unset=True, exclude={"version"})
        with self.store._transaction() as connection:
            self._lock_admin(connection, user)
            document = self._get(connection, ASSIGNMENTS, identifier, user)
            self._version(document, body.version)
            self._validate_assignment(connection, {**document, **changes}, user)
            updated = self.store._update(connection, document, user, changes, body.version)
            self._audit(connection, user, "assignment.updated", updated, changes)
            return updated


def install_organisation_routes(app, store, principal):
    service = OrganisationService(store)

    @app.get("/api/enterprise/organization")
    def organization(as_of: date | None = None, user=Depends(principal)):
        return service.snapshot(user, as_of)

    @app.post("/api/enterprise/organization/units")
    def create_unit(body: UnitCreate, user=Depends(principal)):
        return service.create_unit(user, body)

    @app.patch("/api/enterprise/organization/units/{identifier}")
    def update_unit(identifier: str, body: UnitPatch, user=Depends(principal)):
        return service.update_unit(user, identifier, body)

    @app.post("/api/enterprise/organization/positions")
    def create_position(body: PositionCreate, user=Depends(principal)):
        return service.create_position(user, body)

    @app.patch("/api/enterprise/organization/positions/{identifier}")
    def update_position(identifier: str, body: PositionPatch, user=Depends(principal)):
        return service.update_position(user, identifier, body)

    @app.post("/api/enterprise/organization/assignments")
    def create_assignment(body: AssignmentCreate, user=Depends(principal)):
        return service.create_assignment(user, body)

    @app.patch("/api/enterprise/organization/assignments/{identifier}")
    def update_assignment(identifier: str, body: AssignmentPatch, user=Depends(principal)):
        return service.update_assignment(user, identifier, body)

    @app.delete("/api/enterprise/organization/assignments/{identifier}")
    def deactivate_assignment(identifier: str, version: int = Query(ge=1), user=Depends(principal)):
        return service.update_assignment(user, identifier, AssignmentPatch(version=version, active=False))

    return service
