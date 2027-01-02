"""Additional enterprise restrictions, evaluated against current organisation membership.

These policies intersect the existing tenant/private/team boundary; no policy grants
access to somebody else's private data or overrides the base owner/admin write rule.
Missing rules retain the base behaviour, while an explicit empty audience denies it.
"""

from __future__ import annotations

import copy
from datetime import datetime
from typing import Literal
from zoneinfo import ZoneInfo

from fastapi import Depends
from pydantic import BaseModel, ConfigDict, Field, model_validator

from hive.store import AccessError, ConflictError, Principal

POLICIES = "enterprise_access_policies"
ACTIONS = ("read", "create", "update", "archive", "submit", "export", "domain")
COLUMNS = "kind,id,tenant_id,owner_id,scope,task_id,data,version,created_at,updated_at"


class Subject(BaseModel):
    model_config = ConfigDict(extra="forbid")
    type: Literal["owner", "admin", "member", "user", "unit", "position"]
    id: str | None = Field(default=None, min_length=1, max_length=100)

    @model_validator(mode="after")
    def identifier(self):
        if (self.type in {"user", "unit", "position"}) != (self.id is not None):
            raise ValueError("指定人员、部门或岗位须填写标识，其他主体不能填写标识。")
        return self


class FieldRule(BaseModel):
    model_config = ConfigDict(extra="forbid")
    read: list[Subject] | None = Field(default=None, max_length=200)
    write: list[Subject] | None = Field(default=None, max_length=200)


class PolicyEdit(BaseModel):
    model_config = ConfigDict(extra="forbid")
    version: int = Field(ge=0)
    enabled: bool = True
    actions: dict[str, list[Subject]] = Field(default_factory=dict, max_length=7)
    fields: dict[str, FieldRule] = Field(default_factory=dict, max_length=100)

    @model_validator(mode="after")
    def valid_actions(self):
        if set(self.actions) - set(ACTIONS) or any(len(audience) > 200 for audience in self.actions.values()):
            raise ValueError("权限动作或授权主体数量不合法。")
        return self


class AccessPolicy:
    def __init__(self, store):
        self.store = store

    def _current(self, connection, user, *, admin=False):
        from hive.identity import active_principal

        return active_principal(self.store, connection, user, admin=admin)

    def _rows(self, connection, kind, tenant_id):
        return [self.store._document(row) for row in connection.execute(
            f"SELECT {COLUMNS} FROM documents WHERE kind=? AND tenant_id=? ORDER BY created_at,id",
            (kind, tenant_id),
        )]

    def _policy(self, connection, user, object_key):
        from hive.enterprise.records import stable_id

        row = connection.execute(
            f"SELECT {COLUMNS} FROM documents WHERE kind=? AND id=? AND tenant_id=?",
            (POLICIES, stable_id(user.tenant_id, "enterprise-policy", object_key), user.tenant_id),
        ).fetchone()
        return self.store._document(row) if row else None

    def _context(self, connection, user, record):
        user = self._current(connection, user)
        policy = self._policy(connection, user, record["object_key"])
        units, positions = set(), set()
        if policy and policy.get("enabled", True):
            today = datetime.now(ZoneInfo("Asia/Shanghai")).date().isoformat()
            unit_rows = {u["id"]: u for u in self._rows(connection, "enterprise_units", user.tenant_id)}
            position_rows = {p["id"]: p for p in self._rows(connection, "enterprise_positions", user.tenant_id)}
            for assignment in self._rows(connection, "enterprise_assignments", user.tenant_id):
                if (assignment.get("user_id") != user.user_id or not assignment.get("active", True)
                        or (assignment.get("start_date") and assignment["start_date"] > today)
                        or (assignment.get("end_date") and assignment["end_date"] < today)):
                    continue
                position = position_rows.get(assignment.get("position_id"))
                if not position or not position.get("active", True):
                    continue
                current, chain, valid = position.get("unit_id"), set(), True
                while current:
                    unit = unit_rows.get(current)
                    if current in chain or not unit or not unit.get("active", True):
                        valid = False
                        break
                    chain.add(current)
                    current = unit.get("parent_id")
                if valid:
                    positions.add(position["id"])
                    # Department subjects match explicit assignment, not all parent organisations.
                    units.add(position["unit_id"])
        return user, policy, units, positions

    @staticmethod
    def _matches(audience, user, record, units, positions):
        if audience is None:
            return True
        for subject in audience:
            kind, identifier = subject["type"], subject.get("id")
            if ((kind == "owner" and record["owner_id"] == user.user_id)
                    or (kind == "admin" and user.role == "admin") or kind == "member"
                    or (kind == "user" and identifier == user.user_id)
                    or (kind == "unit" and identifier in units)
                    or (kind == "position" and identifier in positions)):
                return True
        return False

    def access(self, connection, user, record, *, context=None):
        user, policy, units, positions = context or self._context(connection, user, record)
        enabled = policy and policy.get("enabled", True)
        rules = policy.get("actions", {}) if enabled else {}
        field_rules = policy.get("fields", {}) if enabled else {}
        readable = self.store._readable(record, user)
        from hive.enterprise.workforce_protection import readable as workforce_readable
        workforce_access = workforce_readable(self.store, connection, user, record)
        if workforce_access is not None:
            readable = workforce_access
        can_read = readable and self._matches(rules.get("read"), user, record, units, positions)
        writable = self.store._writable(record, user)
        actions = {
            action: bool(can_read and (writable if action in {"update", "archive", "submit", "domain"} else True)
                         and self._matches(rules.get(action), user, record, units, positions))
            for action in ACTIONS
        }
        if workforce_access is not None:
            from hive.enterprise.workforce_protection import sealed
            for action in ("create", "update", "archive", "domain"):
                actions[action] = False
            actions["submit"] = bool(actions["submit"] and sealed(self.store, connection, user, record["id"], {"submit"}))
        fields = {f["key"] for f in record.get("schema_snapshot", [])} | set(record.get("values", {}))
        read_fields, write_fields = [], []
        for field in sorted(fields):
            rule = field_rules.get(field, {})
            if can_read and self._matches(rule.get("read"), user, record, units, positions):
                read_fields.append(field)
                if actions["create" if record.get("_creating") else "update"] and self._matches(
                    rule.get("write"), user, record, units, positions
                ):
                    write_fields.append(field)
        return {"actions": actions, "readable_fields": read_fields, "writable_fields": write_fields,
                "policy_version": policy["version"] if policy else 0}

    def require(self, connection, user, record, action, *, full=False, context=None):
        if action not in ACTIONS:
            raise ValueError("未知企业权限动作。")
        access = self.access(connection, user, record, context=context)
        if not access["actions"][action]:
            raise AccessError("当前企业权限策略不允许此操作。")
        fields = {field["key"] for field in record.get("schema_snapshot", [])} | set(record.get("values", {}))
        if full and fields - set(access["readable_fields"]):
            raise AccessError("当前操作需读取全部业务字段，请先核对字段授权。")
        return access

    def present(self, connection, user, record, *, context=None):
        access = self.require(connection, user, record, "read", context=context)
        result = copy.deepcopy(record)
        # The deterministic idempotency fingerprint includes every original value;
        # exposing it would allow offline guesses of hidden fields.
        result.pop("creation_fingerprint", None)
        result["values"] = {k: v for k, v in record.get("values", {}).items() if k in access["readable_fields"]}
        result["access"] = access
        # A hidden reference must not be recoverable through an internal ledger pointer.
        if len(result["values"]) != len(record.get("values", {})) and result.get("domain_locks"):
            result["domain_locks"] = {key: bool(value) for key, value in result["domain_locks"].items()}
        return result

    def values(self, connection, user, record, requested, *, creating=False):
        access = self.require(connection, user, record, "create" if creating else "update")
        known = {field["key"] for field in record.get("schema_snapshot", [])}
        if set(requested) - known:
            raise ValueError("存在未定义的业务字段：" + "、".join(sorted(set(requested) - known)))
        writable = set(access["writable_fields"])
        # Always reject submitted read-only keys, even when the value happens to be
        # unchanged. Accepting equality would provide an oracle for hidden values.
        forbidden = set(requested) - writable
        if forbidden:
            raise AccessError("提交包含当前不可写的业务字段。")
        # Full replacement applies only to writable fields; hidden/read-only values survive.
        return {**{key: value for key, value in record.get("values", {}).items() if key not in writable},
                **{key: value for key, value in requested.items() if key in writable}}

    def require_ai(self, connection, user, record):
        self.require(connection, user, record, "submit", full=True)
        if record["scope"] == "team":
            # Team AI tasks and their verified artifacts inherit a team audience.
            # Do not put restricted input into that wider task/memory namespace.
            for row in connection.execute(
                "SELECT id,tenant_id,name,email,role FROM users WHERE tenant_id=?", (user.tenant_id,)
            ):
                member = Principal(row["id"], row["tenant_id"], row["name"], row["email"], row["role"])
                self.require(connection, member, record, "read", full=True)

    def effective(self, user, object_key, scope="private", record_id=None):
        if scope not in {"private", "team"}:
            raise ValueError("无效数据范围。")
        with self.store._read_snapshot() as connection:
            from hive.enterprise.records import stable_id

            schema = self.store._get(connection, "enterprise_schemas", stable_id(
                user.tenant_id, "schema", object_key
            ), user)
            record = {"tenant_id": user.tenant_id, "owner_id": user.user_id, "scope": scope, "_creating": True,
                      "object_key": object_key, "schema_snapshot": schema["fields"], "values": {}}
            if record_id:
                parent = self.store._get(connection, "enterprise_records", record_id, user)
                self.require(connection, user, parent, "read")
                if parent["object_key"] != object_key:
                    raise ValueError("记录不属于此业务对象。")
                record = {**parent, "schema_snapshot": schema["fields"]}
            return self.access(connection, user, record)

    def list(self, user):
        with self.store._read_snapshot() as connection:
            user = self._current(connection, user, admin=True)
            return self._rows(connection, POLICIES, user.tenant_id)

    def save(self, user, object_key, request):
        from hive.enterprise.lifecycle import membership_guard
        from hive.enterprise.records import current_user, lock_key, stable_id

        body = PolicyEdit.model_validate(request) if isinstance(request, dict) else request
        with self.store._transaction() as connection:
            membership_guard(self.store, connection, user.tenant_id)
            from hive.enterprise.tool_read_access import authority_mutation_guard
            authority_mutation_guard(self.store,connection,user)
            user = current_user(self.store, connection, user, admin=True)
            policy_id = stable_id(user.tenant_id, "enterprise-policy", object_key)
            lock_key(self.store, connection, policy_id)
            schema = self.store._get(connection, "enterprise_schemas", stable_id(
                user.tenant_id, "schema", object_key
            ), user)
            known_fields = {field["key"] for field in schema["fields"]}
            for revision in self._rows(connection, "enterprise_schema_versions", user.tenant_id):
                if revision.get("schema_key") == object_key:
                    known_fields.update(field["key"] for field in revision["fields"])
            if set(body.fields) - known_fields:
                raise ValueError("字段权限包含业务对象中不存在的字段。")
            data = body.model_dump(exclude={"version"}, exclude_none=True)
            audiences = [*data["actions"].values(), *[a for f in data["fields"].values() for a in f.values()]]
            for audience in audiences:
                for subject in audience:
                    if subject["type"] == "user":
                        row = connection.execute("SELECT id FROM users WHERE id=? AND tenant_id=?",
                                                 (subject["id"], user.tenant_id)).fetchone()
                        if row is None:
                            raise ValueError("权限主体必须是当前团队成员。")
                    elif subject["type"] in {"unit", "position"}:
                        kind = "enterprise_units" if subject["type"] == "unit" else "enterprise_positions"
                        self.store._get(connection, kind, subject["id"], user)
            previous = self._policy(connection, user, object_key)
            if body.version != (previous["version"] if previous else 0):
                raise ConflictError("权限配置已变更，请刷新后再保存。")
            data["object_key"] = object_key
            saved = (self.store._update(connection, previous, user, data, body.version) if previous
                     else self.store._create(connection, POLICIES, data, user, "team", None, policy_id))
            self.store._event(connection, user, None, "enterprise.permissions.changed", {
                "object_key": object_key, "policy_version": saved["version"], "actor_id": user.user_id,
            }, scope="team", source_kind=POLICIES, source_id=policy_id)
            return saved


def install_permission_routes(app, store, principal):
    service = AccessPolicy(store)

    @app.get("/api/enterprise/permissions")
    def policies(user=Depends(principal)):
        return service.list(user)

    @app.get("/api/enterprise/permissions/effective")
    def effective(object_key: str, scope: str = "private", record_id: str | None = None, user=Depends(principal)):
        return service.effective(user, object_key, scope, record_id)

    @app.put("/api/enterprise/permissions/{object_key}")
    def save(object_key: str, body: PolicyEdit, user=Depends(principal)):
        return service.save(user, object_key, body)

    return service
