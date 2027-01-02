"""Private evidence -> actual manual review -> protected approval -> minimal busy state.

This foundation neither calculates leave entitlement nor certifies medical facts.
"""

from __future__ import annotations

import hashlib
import json
import secrets
from contextlib import contextmanager
from datetime import UTC, datetime
from uuid import uuid4
from zoneinfo import ZoneInfo

from hive.enterprise import workforce_models as m
from hive.enterprise import workforce_protection as p
from hive.enterprise.materials import RecordMaterials
from hive.enterprise.permissions import AccessPolicy
from hive.enterprise.processes import ProcessService
from hive.enterprise.records import RecordService, lock_key, stable_id
from hive.enterprise.tool_invocation import require_user_control
from hive.enterprise.tool_read_access import authority_admission_guard, authority_mutation_guard
from hive.enterprise.tool_review_context import user_review_scope
from hive.identity import active_principal
from hive.store import AccessError, ConflictError, NotFoundError, utc_now

SCHEMA = """
CREATE TABLE IF NOT EXISTS enterprise_workforce_employees (
 id TEXT PRIMARY KEY,tenant_id TEXT NOT NULL,employee_code TEXT NOT NULL,owner_id TEXT NOT NULL,owner_epoch INTEGER NOT NULL,
 data TEXT NOT NULL,version INTEGER NOT NULL,created_at TEXT NOT NULL,updated_at TEXT NOT NULL,UNIQUE(tenant_id,employee_code));
CREATE TABLE IF NOT EXISTS enterprise_workforce_bindings (
 id TEXT PRIMARY KEY,tenant_id TEXT NOT NULL,employee_id TEXT NOT NULL,account_id TEXT NOT NULL,account_epoch INTEGER NOT NULL,
 state TEXT NOT NULL,data TEXT NOT NULL,version INTEGER NOT NULL,created_at TEXT NOT NULL,updated_at TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS enterprise_workforce_binding_account ON enterprise_workforce_bindings(tenant_id,account_id,state);
CREATE TABLE IF NOT EXISTS enterprise_workforce_evidence_grants (
 id TEXT PRIMARY KEY,tenant_id TEXT NOT NULL,employee_id TEXT NOT NULL,owner_id TEXT NOT NULL,owner_epoch INTEGER NOT NULL,
 verifier_id TEXT NOT NULL,verifier_epoch INTEGER NOT NULL,record_id TEXT NOT NULL,material_id TEXT NOT NULL,state TEXT NOT NULL,
 data TEXT NOT NULL,version INTEGER NOT NULL,created_at TEXT NOT NULL,updated_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS enterprise_workforce_verification_receipts (
 id TEXT PRIMARY KEY,tenant_id TEXT NOT NULL,grant_id TEXT NOT NULL,checker_id TEXT NOT NULL,checker_epoch INTEGER NOT NULL,
 sequence INTEGER NOT NULL,data TEXT NOT NULL,created_at TEXT NOT NULL,UNIQUE(grant_id,sequence));
CREATE TABLE IF NOT EXISTS enterprise_workforce_summary_registry (
 id TEXT PRIMARY KEY,tenant_id TEXT NOT NULL,owner_id TEXT NOT NULL,owner_epoch INTEGER NOT NULL,employee_id TEXT NOT NULL,
 binding_id TEXT NOT NULL,grant_id TEXT NOT NULL,receipt_id TEXT NOT NULL,token TEXT NOT NULL,immutable_json TEXT NOT NULL,
 immutable_sha256 TEXT NOT NULL,audience_json TEXT NOT NULL,approvers_json TEXT NOT NULL,expires_at TEXT NOT NULL,state TEXT NOT NULL,
 version INTEGER NOT NULL,created_at TEXT NOT NULL,updated_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS enterprise_workforce_availability_grants (
 id TEXT PRIMARY KEY,tenant_id TEXT NOT NULL,summary_id TEXT NOT NULL,owner_id TEXT NOT NULL,owner_epoch INTEGER NOT NULL,
 audience_json TEXT NOT NULL,expires_at TEXT NOT NULL,state TEXT NOT NULL,version INTEGER NOT NULL,created_at TEXT NOT NULL,updated_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS enterprise_workforce_commands (
 id TEXT PRIMARY KEY,tenant_id TEXT NOT NULL,user_id TEXT NOT NULL,user_epoch INTEGER NOT NULL,action TEXT NOT NULL,target_id TEXT NOT NULL,
 fingerprint TEXT NOT NULL,request_json TEXT NOT NULL,receipt_json TEXT NOT NULL,created_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS enterprise_workforce_audits (
 id TEXT PRIMARY KEY,tenant_id TEXT NOT NULL,user_id TEXT NOT NULL,user_epoch INTEGER NOT NULL,action TEXT NOT NULL,
 target_id TEXT NOT NULL,version INTEGER NOT NULL,created_at TEXT NOT NULL);
"""

FIELDS = [
    {"key": key, "label": label, "type": "string", "required": True}
    for key, label in (
        ("employee_id", "人员标识"),
        ("start_at", "开始时刻"),
        ("end_at", "结束时刻"),
        ("timezone", "业务时区"),
        ("unit", "计量单位"),
        ("quantity", "申请数量"),
        ("rule_version", "核验规则版本"),
        ("unit_id", "所属单位"),
        ("verification_status", "核验状态"),
    )
]


class CommandAbandonedError(ConflictError):
    """The original command key was permanently closed before business commit."""


class TransactionStore:
    """An independent ProcessService uses only this already admitted transaction."""

    def __init__(self, store, c):
        self._workforce_origin, self.c = store, c

    def __getattr__(self, name):
        return getattr(self._workforce_origin, name)

    @contextmanager
    def _transaction(self):
        yield self.c

    @contextmanager
    def _connect(self):
        yield self.c

    @contextmanager
    def _read_snapshot(self):
        yield self.c

    def system_get(self, kind, identifier, tenant_id):
        return p.raw(self._workforce_origin, self.c, tenant_id, kind, identifier)


class WorkforcePrivacyService:
    def __init__(self, store, runtime=None):
        self.store, self.materials = store, RecordMaterials(store)
        with store._transaction() as c:
            lock_key(store, c, "enterprise-workforce-privacy-schema-v1")
            for statement in SCHEMA.split(";"):
                if statement.strip():
                    c.execute(statement)

    def _admit(self, c, user, *, write=False, admin=False):
        (
            authority_mutation_guard(self.store, c, user)
            if write
            else authority_admission_guard(self.store, c, user.tenant_id)
        )
        return active_principal(self.store, c, user, admin=admin)

    def _row(self, c, table, user, identifier):
        row = c.execute(
            "SELECT * FROM " + table + " WHERE id=? AND tenant_id=?", (identifier, user.tenant_id)
        ).fetchone()
        if not row:
            raise NotFoundError("当前人员资料不可用。")
        return dict(row)

    def _command(self, c, user, action, target, body):
        identifier = stable_id(
            p.PROTOCOL, user.tenant_id, user.user_id, user.identity_version, body.idempotency_key
        )
        lock_key(self.store, c, identifier)
        fingerprint = stable_id(action, target, body.model_dump())
        row = c.execute("SELECT * FROM enterprise_workforce_commands WHERE id=?", (identifier,)).fetchone()
        if row and row["action"] == "request.abandoned":
            raise CommandAbandonedError("原请求键已明确永久放弃，迟到请求不能再提交。")
        if row and row["fingerprint"] != fingerprint:
            raise ConflictError("原请求键已用于不同动作、目标或正文。")
        return identifier, fingerprint, json.loads(row["receipt_json"]) if row else None

    def _finish(self, c, user, command, fingerprint, action, target, body, result, version=1):
        c.execute(
            "INSERT INTO enterprise_workforce_commands VALUES(?,?,?,?,?,?,?,?,?,?)",
            (
                command,
                user.tenant_id,
                user.user_id,
                user.identity_version,
                action,
                target,
                fingerprint,
                self.store._json(body.model_dump()),
                self.store._json(result),
                utc_now(),
            ),
        )
        c.execute(
            "INSERT INTO enterprise_workforce_audits VALUES(?,?,?,?,?,?,?,?)",
            (
                uuid4().hex,
                user.tenant_id,
                user.user_id,
                user.identity_version,
                action,
                target,
                version,
                utc_now(),
            ),
        )
        return result

    @staticmethod
    def _cas(row, version):
        if row["version"] != version:
            raise ConflictError("人员资料版本已变化，请刷新后核对。")

    @staticmethod
    def _public_employee(row):
        return {
            "employee_id": row["id"],
            "employee_code": row["employee_code"],
            "version": row["version"],
            **json.loads(row["data"]),
        }

    def _employee_view(self, c, user, row):
        result = self._public_employee(row)
        result.update(binding_version=None, actions={"create_evidence": False})
        try:
            binding = self._row(c, "enterprise_workforce_bindings", user, result["binding_id"])
            dates = json.loads(binding["data"])
            today = datetime.now(UTC).astimezone(ZoneInfo(dates["timezone"])).date().isoformat()
            p.identity(c, user.tenant_id, row["owner_id"], row["owner_epoch"], role="admin")
            if (
                binding["state"] == "confirmed"
                and (binding["account_id"], binding["account_epoch"]) == (user.user_id, user.identity_version)
                and dates["start_date"] <= today
                and (not dates.get("end_date") or today <= dates["end_date"])
            ):
                result.update(binding_version=binding["version"], actions={"create_evidence": True})
        except (AccessError, NotFoundError, KeyError, ValueError, TypeError):
            pass
        return result

    def register_employee(self, user, request):
        require_user_control()
        body = m.EmployeeCreate.model_validate(request)
        with self.store._transaction() as c:
            user = self._admit(c, user, write=True, admin=True)
            command, finger, replay = self._command(c, user, "employee.create", "", body)
            if replay is not None:
                return replay
            if body.version != 0:
                raise ConflictError("新人员版本须为0。")
            unit = self.store._get(c, "enterprise_units", body.unit_id, user)
            if not unit.get("active", True):
                raise AccessError("人员单位当前无效。")
            identifier, now = uuid4().hex, utc_now()
            lock_key(self.store, c, stable_id(user.tenant_id, "workforce-code", body.employee_code))
            if c.execute(
                "SELECT id FROM enterprise_workforce_employees WHERE tenant_id=? AND employee_code=?",
                (user.tenant_id, body.employee_code),
            ).fetchone():
                raise ConflictError("人员编号已登记。")
            data = {"display_name": body.display_name, "unit_id": body.unit_id, "binding_id": None}
            c.execute(
                "INSERT INTO enterprise_workforce_employees VALUES(?,?,?,?,?,?,1,?,?)",
                (
                    identifier,
                    user.tenant_id,
                    body.employee_code,
                    user.user_id,
                    user.identity_version,
                    self.store._json(data),
                    now,
                    now,
                ),
            )
            with p.summary_scope(self.store, c, user, stable_id(user.tenant_id, "schema", p.KEY), "schema"):
                if not c.execute(
                    "SELECT id FROM documents WHERE kind='enterprise_schemas' AND tenant_id=? AND id=?",
                    (user.tenant_id, stable_id(user.tenant_id, "schema", p.KEY)),
                ).fetchone():
                    RecordService(TransactionStore(self.store, c)).publish_schema(
                        user, {"key": p.KEY, "name": "人员可用性安全摘要", "fields": FIELDS}
                    )
            proof_key = "workforce_private_evidence"
            if not c.execute(
                "SELECT id FROM documents WHERE kind='enterprise_schemas' AND tenant_id=? AND id=?",
                (user.tenant_id, stable_id(user.tenant_id, "schema", proof_key)),
            ).fetchone():
                RecordService(TransactionStore(self.store, c)).publish_schema(
                    user,
                    {
                        "key": proof_key,
                        "name": "本人私有证明原件容器",
                        "fields": [
                            {
                                "key": "employee_id",
                                "label": "明确人员标识",
                                "type": "string",
                                "required": True,
                            },
                            {
                                "key": "binding_id",
                                "label": "本人确认绑定",
                                "type": "string",
                                "required": True,
                            },
                            {
                                "key": "private_description",
                                "label": "私有资料说明",
                                "type": "string",
                                "max_length": 2000,
                            },
                        ],
                    },
                )
            result = self._public_employee(self._row(c, "enterprise_workforce_employees", user, identifier))
            return self._finish(c, user, command, finger, "employee.create", identifier, body, result)

    def employee(self, user, identifier):
        with self.store._read_snapshot() as c:
            user = self._admit(c, user)
            row = self._row(c, "enterprise_workforce_employees", user, identifier)
            allowed = (row["owner_id"], row["owner_epoch"]) == (
                user.user_id,
                user.identity_version,
            ) and user.role == "admin"
            binding_id = json.loads(row["data"]).get("binding_id")
            if binding_id:
                binding = self._row(c, "enterprise_workforce_bindings", user, binding_id)
                allowed = (
                    allowed
                    or binding["state"] == "confirmed"
                    and (binding["account_id"], binding["account_epoch"])
                    == (user.user_id, user.identity_version)
                )
            if not allowed:
                raise NotFoundError("当前人员资料不可用。")
            return self._employee_view(c, user, row)

    def edit_employee(self, user, identifier, request):
        require_user_control()
        body = m.EmployeeCreate.model_validate(request)
        with self.store._transaction() as c:
            user = self._admit(c, user, write=True, admin=True)
            command, finger, replay = self._command(c, user, "employee.edit", identifier, body)
            row = self._row(c, "enterprise_workforce_employees", user, identifier)
            if (row["owner_id"], row["owner_epoch"]) != (user.user_id, user.identity_version):
                raise AccessError("需要原当前人员管理员办理。")
            if replay is not None:
                return replay
            lock_key(self.store, c, stable_id(user.tenant_id, "workforce-employee", identifier))
            self._cas(row, body.version)
            if body.employee_code != row["employee_code"]:
                raise ConflictError("独立人员编号不能由编辑或姓名重绑。")
            unit = self.store._get(c, "enterprise_units", body.unit_id, user)
            if not unit.get("active", True):
                raise AccessError("人员单位当前无效。")
            data = {**json.loads(row["data"]), "display_name": body.display_name, "unit_id": body.unit_id}
            c.execute(
                "UPDATE enterprise_workforce_employees SET data=?,version=version+1,updated_at=? WHERE id=? AND version=?",
                (self.store._json(data), utc_now(), identifier, body.version),
            )
            result = self._public_employee(self._row(c, "enterprise_workforce_employees", user, identifier))
            return self._finish(
                c, user, command, finger, "employee.edit", identifier, body, result, body.version + 1
            )

    def propose_binding(self, user, employee_id, request):
        require_user_control()
        body = m.BindingPropose.model_validate(request)
        with self.store._transaction() as c:
            user = self._admit(c, user, write=True, admin=True)
            command, finger, replay = self._command(c, user, "binding.propose", employee_id, body)
            employee = self._row(c, "enterprise_workforce_employees", user, employee_id)
            if employee["owner_id"] != user.user_id or employee["owner_epoch"] != user.identity_version:
                raise AccessError("需要原当前人员管理员显式办理。")
            if replay is not None:
                return replay
            lock_key(self.store, c, stable_id(user.tenant_id, "workforce-employee", employee_id))
            self._cas(employee, body.version)
            target = c.execute(
                "SELECT id,role FROM users WHERE id=? AND tenant_id=?", (body.account_id, user.tenant_id)
            ).fetchone()
            if not target:
                raise NotFoundError("绑定账号不是当前成员。")
            from hive.identity import member_state

            state = member_state(self.store, c, user.tenant_id, body.account_id)
            p.identity(c, user.tenant_id, body.account_id, state["status_version"])
            identifier, now = uuid4().hex, utc_now()
            data = {
                "start_date": body.start_date,
                "end_date": body.end_date,
                "timezone": body.timezone,
                "proposed_by": user.user_id,
                "proposer_epoch": user.identity_version,
            }
            c.execute(
                "INSERT INTO enterprise_workforce_bindings VALUES(?,?,?,?,?,'pending',?,1,?,?)",
                (
                    identifier,
                    user.tenant_id,
                    employee_id,
                    body.account_id,
                    state["status_version"],
                    self.store._json(data),
                    now,
                    now,
                ),
            )
            c.execute(
                "UPDATE enterprise_workforce_employees SET version=version+1,updated_at=? WHERE id=? AND version=?",
                (now, employee_id, body.version),
            )
            result = {
                "binding_id": identifier,
                "employee_id": employee_id,
                "account_id": body.account_id,
                "account_epoch": state["status_version"],
                "state": "pending",
                "version": 1,
                **data,
            }
            return self._finish(c, user, command, finger, "binding.propose", identifier, body, result)

    def confirm_binding(self, user, binding_id, request):
        require_user_control()
        body = m.BindingConfirm.model_validate(request)
        with self.store._transaction() as c:
            user = self._admit(c, user, write=True)
            command, finger, replay = self._command(c, user, "binding.confirm", binding_id, body)
            binding = self._row(c, "enterprise_workforce_bindings", user, binding_id)
            if (binding["account_id"], binding["account_epoch"]) != (user.user_id, user.identity_version):
                raise AccessError("账号绑定只能由指定当前本人确认。")
            if replay is not None:
                return replay
            lock_key(self.store, c, stable_id(user.tenant_id, "workforce-account", user.user_id))
            lock_key(self.store, c, stable_id(user.tenant_id, "workforce-employee", binding["employee_id"]))
            self._cas(binding, body.version)
            if binding["state"] != "pending":
                raise ConflictError("绑定已不再待本人确认。")
            employee = self._row(c, "enterprise_workforce_employees", user, binding["employee_id"])
            data = json.loads(binding["data"])
            p.identity(c, user.tenant_id, data["proposed_by"], data["proposer_epoch"], role="admin")
            for row in c.execute(
                "SELECT * FROM enterprise_workforce_bindings WHERE tenant_id=? AND account_id=? AND state='confirmed'",
                (user.tenant_id, user.user_id),
            ):
                other = json.loads(row["data"])
                if row["employee_id"] != employee["id"] and (
                    data["start_date"] <= (other["end_date"] or "9999-12-31")
                    and other["start_date"] <= (data["end_date"] or "9999-12-31")
                ):
                    raise ConflictError("账号在该日期区间已有其他人员绑定。")
            now = utc_now()
            c.execute(
                "UPDATE enterprise_workforce_bindings SET state='superseded',version=version+1,updated_at=? WHERE tenant_id=? AND employee_id=? AND state='confirmed'",
                (now, user.tenant_id, employee["id"]),
            )
            c.execute(
                "UPDATE enterprise_workforce_bindings SET state='confirmed',version=version+1,updated_at=? WHERE id=? AND version=?",
                (now, binding_id, body.version),
            )
            person = {**json.loads(employee["data"]), "binding_id": binding_id}
            c.execute(
                "UPDATE enterprise_workforce_employees SET data=?,version=version+1,updated_at=? WHERE id=?",
                (self.store._json(person), now, employee["id"]),
            )
            result = {
                "binding_id": binding_id,
                "state": "confirmed",
                "version": body.version + 1,
                "employee_id": employee["id"],
            }
            return self._finish(
                c, user, command, finger, "binding.confirm", binding_id, body, result, body.version + 1
            )

    def create_grant(self, user, request):
        require_user_control()
        body = m.EvidenceGrantCreate.model_validate(request)
        with self.store._transaction() as c:
            user = self._admit(c, user, write=True)
            command, finger, replay = self._command(c, user, "grant.create", "", body)
            employee = self._row(c, "enterprise_workforce_employees", user, body.employee_id)
            binding = self._row(c, "enterprise_workforce_bindings", user, body.binding_id)
            if (
                binding["employee_id"] != employee["id"]
                or binding["state"] != "confirmed"
                or json.loads(employee["data"]).get("binding_id") != binding["id"]
                or user.user_id not in {binding["account_id"], employee["owner_id"]}
            ):
                raise AccessError("需要人员当前显式确认绑定的本人或实际保管人。")
            p.identity(c, user.tenant_id, binding["account_id"], binding["account_epoch"])
            p.identity(c, user.tenant_id, employee["owner_id"], employee["owner_epoch"], role="admin")
            dates = json.loads(binding["data"])
            today = datetime.now(ZoneInfo(dates["timezone"])).date().isoformat()
            if dates["start_date"] > today or dates["end_date"] and dates["end_date"] < today:
                raise AccessError("账号绑定当前尚未生效或已结束。")
            material = self.materials.get_locked(c, user, body.material_id)
            record = self.materials._parent(c, user, body.record_id)
            if (
                material["record_id"] != record["id"]
                or record["scope"] != "private"
                or record["owner_id"] != user.user_id
            ):
                raise AccessError("仅原私有资料实际所有者可授权单材料。")
            if replay is not None:
                return replay
            if (
                body.version != 0
                or body.source_version != record["version"]
                or body.material_version != material["version"]
            ):
                raise ConflictError("证明来源或材料版本已变化。")
            if material["bytes"] <= 0:
                raise ConflictError("证明必须是实际非空上传原件。")
            self.materials._verify_bytes(material, self.materials._path(material))
            from hive.identity import member_state

            state = member_state(self.store, c, user.tenant_id, body.verifier_user_id)
            checker = p.identity(c, user.tenant_id, body.verifier_user_id, state["status_version"])
            if body.verifier_user_id == user.user_id:
                raise AccessError("请指定不同的实际人工核验人。")
            if datetime.fromisoformat(m.instant_utc(body.expires_at)) <= datetime.now(UTC):
                raise ConflictError("原件读取授权已过期。")
            unit = p.raw(
                self.store, c, user.tenant_id, "enterprise_units", json.loads(employee["data"])["unit_id"]
            )
            policy = AccessPolicy(self.store)._policy(c, user, record["object_key"])
            data = {
                "binding_id": binding["id"],
                "binding_version": binding["version"],
                "source_version": record["version"],
                "material_version": material["version"],
                "sha256": material["sha256"],
                "bytes": material["bytes"],
                "purpose": body.purpose,
                "rule_version": body.rule_version,
                "starts_at": m.instant_utc(body.starts_at),
                "expires_at": m.instant_utc(body.expires_at),
                "owner_role": user.role,
                "verifier_role": checker["role"],
                "policy_version": policy["version"] if policy else 0,
                "unit_version": unit["version"],
                "unit_id": unit["id"],
                "policy_event": c.execute(
                    "SELECT COALESCE(MAX(id),0) AS n FROM events WHERE tenant_id=? AND source_kind='enterprise_access_policies' AND source_id=?",
                    (user.tenant_id, stable_id(user.tenant_id, "enterprise-policy", record["object_key"])),
                ).fetchone()["n"],
            }
            identifier, now = uuid4().hex, utc_now()
            c.execute(
                "INSERT INTO enterprise_workforce_evidence_grants VALUES(?,?,?,?,?,?,?,?,?,'active',?,1,?,?)",
                (
                    identifier,
                    user.tenant_id,
                    employee["id"],
                    user.user_id,
                    user.identity_version,
                    body.verifier_user_id,
                    state["status_version"],
                    record["id"],
                    material["id"],
                    self.store._json(data),
                    now,
                    now,
                ),
            )
            result = {
                "grant_id": identifier,
                "version": 1,
                "purpose": body.purpose,
                "expires_at": data["expires_at"],
            }
            return self._finish(c, user, command, finger, "grant.create", identifier, body, result)

    def _grant_user(self, c, user, grant, *, owner=False):
        allowed = (grant["owner_id"], grant["owner_epoch"]) == (user.user_id, user.identity_version)
        if not owner:
            allowed = allowed or (grant["verifier_id"], grant["verifier_epoch"]) == (
                user.user_id,
                user.identity_version,
            )
        if not allowed:
            raise NotFoundError("当前人员资料不可用。")

    def create_evidence_record(self, user, request):
        require_user_control()
        body = m.EvidenceRecordCreate.model_validate(request)
        with self.store._transaction() as c:
            user = self._admit(c, user, write=True)
            command, finger, replay = self._command(c, user, "evidence.create", "", body)
            employee = self._row(c, "enterprise_workforce_employees", user, body.employee_id)
            binding = self._row(c, "enterprise_workforce_bindings", user, body.binding_id)
            if (
                binding["employee_id"] != employee["id"]
                or binding["state"] != "confirmed"
                or json.loads(employee["data"]).get("binding_id") != binding["id"]
                or (binding["account_id"], binding["account_epoch"]) != (user.user_id, user.identity_version)
            ):
                raise AccessError("只有当前明确确认绑定的本人可建立自己的私有证明。")
            p.identity(c, user.tenant_id, employee["owner_id"], employee["owner_epoch"], role="admin")
            if replay is not None:
                record = self.store._get(c, "enterprise_records", replay["record_id"], user)
                AccessPolicy(self.store).require(c, user, record, "read", full=True)
                return replay
            if body.version != 0:
                raise ConflictError("新证明容器版本须为0。")
            self._cas(employee, body.employee_version)
            self._cas(binding, body.binding_version)
            dates = json.loads(binding["data"])
            today = datetime.now(ZoneInfo(dates["timezone"])).date().isoformat()
            if dates["start_date"] > today or dates["end_date"] and today > dates["end_date"]:
                raise AccessError("本人绑定日期当前未生效或已结束。")
            record = RecordService(TransactionStore(self.store, c)).create(
                user,
                {
                    "object_key": "workforce_private_evidence",
                    "title": body.title,
                    "scope": "private",
                    "values": {
                        "employee_id": body.employee_id,
                        "binding_id": body.binding_id,
                        "private_description": body.description,
                    },
                    "idempotency_key": stable_id("workforce-proof-record", command),
                },
            )
            result = {
                "record_id": record["id"],
                "version": record["version"],
                "title": record["title"],
                "employee_id": body.employee_id,
                "binding_id": body.binding_id,
            }
            return self._finish(c, user, command, finger, "evidence.create", record["id"], body, result)

    def download(self, user, grant_id, purpose="workforce.evidence.verify"):
        require_user_control()
        with self.store._transaction() as c:
            user = self._admit(c, user)
            grant = self._row(c, "enterprise_workforce_evidence_grants", user, grant_id)
            if (grant["verifier_id"], grant["verifier_epoch"]) != (
                user.user_id,
                user.identity_version,
            ) or purpose != "workforce.evidence.verify":
                raise NotFoundError("当前人员资料不可用。")
            if (
                p.current_claim(
                    self.store, c, {"tenant_id": user.tenant_id, "grant_id": grant_id, "receipt_id": None}
                )
                != "usable"
            ):
                raise AccessError("单材料用途授权或原件当前不可核验。")
            material = self.materials._raw(c, user.tenant_id, grant["material_id"])
            payload = self.materials._path(material).read_bytes()
            if hashlib.sha256(payload).hexdigest() != material["sha256"] or len(payload) != material["bytes"]:
                raise ConflictError("原件当前完整性不可核验。")
            c.execute(
                "INSERT INTO enterprise_workforce_audits VALUES(?,?,?,?,?,?,?,?)",
                (
                    uuid4().hex,
                    user.tenant_id,
                    user.user_id,
                    user.identity_version,
                    "evidence.download",
                    grant_id,
                    grant["version"],
                    utc_now(),
                ),
            )
            return payload, material["sha256"]

    def verify(self, user, grant_id, request):
        require_user_control()
        body = m.VerificationCreate.model_validate(request)
        with self.store._transaction() as c:
            user = self._admit(c, user, write=True)
            command, finger, replay = self._command(c, user, "evidence.verify", grant_id, body)
            grant = self._row(c, "enterprise_workforce_evidence_grants", user, grant_id)
            if (grant["verifier_id"], grant["verifier_epoch"]) != (user.user_id, user.identity_version):
                raise NotFoundError("当前人员资料不可用。")
            now = datetime.now(UTC)
            data = json.loads(grant["data"])
            if grant["state"] != "active" or not datetime.fromisoformat(
                data["starts_at"]
            ) <= now < datetime.fromisoformat(data["expires_at"]):
                raise AccessError("当前核验用途读取授权已撤销或到期。")
            if replay is not None:
                return replay
            self._cas(grant, body.version)
            data = json.loads(grant["data"])
            if (
                data["rule_version"] != body.rule_version
                or p.current_claim(
                    self.store, c, {"tenant_id": user.tenant_id, "grant_id": grant_id, "receipt_id": None}
                )
                != "usable"
            ):
                raise AccessError("当前核验用途、规则或来源无效。")
            if not c.execute(
                "SELECT id FROM enterprise_workforce_audits WHERE tenant_id=? AND user_id=? AND user_epoch=? AND action='evidence.download' AND target_id=? AND version=?",
                (user.tenant_id, user.user_id, user.identity_version, grant_id, grant["version"]),
            ).fetchone():
                raise ConflictError("请本人先读取本次授权的实际单材料原件，再提交人工核验声明。")
            identifier, now = uuid4().hex, utc_now()
            sequence = c.execute(
                "SELECT COALESCE(MAX(sequence),0)+1 AS n FROM enterprise_workforce_verification_receipts WHERE tenant_id=? AND grant_id=?",
                (user.tenant_id, grant_id),
            ).fetchone()["n"]
            receipt = {
                "receipt_id": identifier,
                "grant_id": grant_id,
                "grant_version": grant["version"],
                "result": body.result,
                "rule_version": body.rule_version,
                "sha256": data["sha256"],
                "source_version": data["source_version"],
                "material_version": data["material_version"],
                "checked_by": user.user_id,
                "checker_epoch": user.identity_version,
                "version": 1,
                "sequence": sequence,
                "observed_at": now,
                "assertion": "local_manual_review_not_medical_or_official_certification",
            }
            c.execute(
                "INSERT INTO enterprise_workforce_verification_receipts VALUES(?,?,?,?,?,?,?,?)",
                (
                    identifier,
                    user.tenant_id,
                    grant_id,
                    user.user_id,
                    user.identity_version,
                    sequence,
                    self.store._json(receipt),
                    now,
                ),
            )
            return self._finish(c, user, command, finger, "evidence.verify", identifier, body, receipt)

    def receipts(self, user, grant_id):
        with self.store._read_snapshot() as c:
            user = self._admit(c, user)
            grant = self._row(c, "enterprise_workforce_evidence_grants", user, grant_id)
            self._grant_user(c, user, grant)
            if user.user_id != grant["owner_id"]:
                data = json.loads(grant["data"])
                if grant["state"] != "active" or not datetime.fromisoformat(
                    data["starts_at"]
                ) <= datetime.now(UTC) < datetime.fromisoformat(data["expires_at"]):
                    raise AccessError("当前没有读取完整核验历史的用途授权。")
            return {
                "items": [
                    json.loads(row["data"])
                    for row in c.execute(
                        "SELECT data FROM enterprise_workforce_verification_receipts WHERE tenant_id=? AND grant_id=? ORDER BY created_at,id",
                        (user.tenant_id, grant_id),
                    )
                ]
            }

    def revoke_grant(self, user, grant_id, request):
        return self._revoke(user, grant_id, request, "enterprise_workforce_evidence_grants", "grant.revoke")

    def revoke_availability(self, user, grant_id, request):
        return self._revoke(
            user, grant_id, request, "enterprise_workforce_availability_grants", "availability.revoke"
        )

    def revoke_summary(self, user, summary_id, request):
        return self._revoke(
            user, summary_id, request, "enterprise_workforce_summary_registry", "summary.revoke"
        )

    def _revoke(self, user, identifier, request, table, action):
        require_user_control()
        body = m.GrantRevoke.model_validate(request)
        with self.store._transaction() as c:
            user = self._admit(c, user, write=True)
            command, finger, replay = self._command(c, user, action, identifier, body)
            row = self._row(c, table, user, identifier)
            self._grant_user(c, user, row, owner=True)
            if replay is not None:
                return replay
            lock_key(self.store, c, identifier)
            self._cas(row, body.version)
            c.execute(
                "UPDATE "
                + table
                + " SET state='revoked',version=version+1,updated_at=? WHERE id=? AND version=?",
                (utc_now(), identifier, body.version),
            )
            if action == "summary.revoke":
                c.execute(
                    "UPDATE enterprise_workforce_availability_grants SET state='revoked',version=version+1,updated_at=? WHERE tenant_id=? AND summary_id=? AND state='active'",
                    (utc_now(), user.tenant_id, identifier),
                )
            result = {"id": identifier, "state": "revoked", "version": body.version + 1}
            return self._finish(c, user, command, finger, action, identifier, body, result, body.version + 1)

    def _epochs(self, c, user, identifiers):
        from hive.identity import member_state

        result = {}
        for identifier in identifiers:
            epoch = member_state(self.store, c, user.tenant_id, identifier)["status_version"]
            p.identity(c, user.tenant_id, identifier, epoch)
            result[identifier] = epoch
        return result

    def publish_summary(self, user, request):
        require_user_control()
        body = m.SummaryCreate.model_validate(request)
        with self.store._transaction() as c:
            user = self._admit(c, user, write=True)
            command, finger, replay = self._command(c, user, "summary.publish", "", body)
            grant = self._row(c, "enterprise_workforce_evidence_grants", user, body.grant_id)
            self._grant_user(c, user, grant, owner=True)
            if replay is not None:
                record = self.store._get(c, "enterprise_records", replay["summary_id"], user)
                AccessPolicy(self.store).require(c, user, record, "read", full=True)
                return replay
            if (
                body.version != 0
                or grant["employee_id"] != body.employee_id
                or json.loads(grant["data"])["binding_id"] != body.binding_id
            ):
                raise ConflictError("摘要人员或绑定来源不一致。")
            receipt = self._row(c, "enterprise_workforce_verification_receipts", user, body.receipt_id)
            data = json.loads(receipt["data"])
            if receipt["grant_id"] != grant["id"] or body.rule_version != data["rule_version"]:
                raise ConflictError("摘要核验来源或规则不一致。")
            reg = {"tenant_id": user.tenant_id, "grant_id": grant["id"], "receipt_id": receipt["id"]}
            if p.current_claim(self.store, c, reg) != "usable":
                raise ConflictError("证明当前待复核，不能发布新摘要。")
            if datetime.fromisoformat(m.instant_utc(body.release_expires_at)) <= datetime.now(UTC):
                raise ConflictError("派生使用授权已过期。")
            employee = self._row(c, "enterprise_workforce_employees", user, body.employee_id)
            binding = self._row(c, "enterprise_workforce_bindings", user, body.binding_id)
            binding_dates = json.loads(binding["data"])
            for instant in (body.start_at, body.end_at):
                day = (
                    datetime.fromisoformat(m.instant_utc(instant))
                    .astimezone(ZoneInfo(binding_dates["timezone"]))
                    .date()
                    .isoformat()
                )
                if (
                    day < binding_dates["start_date"]
                    or binding_dates["end_date"]
                    and day > binding_dates["end_date"]
                ):
                    raise ConflictError("申请区间超出明确账号绑定生效日期。")
            if user.user_id in body.approver_user_ids:
                raise AccessError("本基础要求由另一名明确主管实际审批。")
            values = {
                "employee_id": body.employee_id,
                "start_at": m.instant_utc(body.start_at),
                "end_at": m.instant_utc(body.end_at),
                "timezone": body.timezone,
                "unit": body.unit,
                "quantity": body.quantity,
                "rule_version": body.rule_version,
                "unit_id": json.loads(employee["data"])["unit_id"],
                "verification_status": "local_manual_receipt_recorded",
            }
            audience = self._epochs(c, user, [user.user_id, *body.approver_user_ids])
            busy_audience = self._epochs(c, user, body.availability_user_ids)
            identifier, now, token = uuid4().hex, utc_now(), secrets.token_hex(32)
            marker = {
                "protocol": p.PROTOCOL,
                "record_id": identifier,
                "tenant_id": user.tenant_id,
                "owner_id": user.user_id,
                "owner_epoch": user.identity_version,
                "input_version": 1,
                "token": token,
            }
            fields = {
                "object_key": p.KEY,
                "title": "人员可用性审批摘要",
                "values": values,
                "schema_snapshot": FIELDS,
                "schema_revision": 1,
                p.MARKER: marker,
                "status": "draft",
                "active_process_id": None,
            }
            immutable = p.immutable(fields)
            c.execute(
                "INSERT INTO enterprise_workforce_summary_registry VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,'active',1,?,?)",
                (
                    identifier,
                    user.tenant_id,
                    user.user_id,
                    user.identity_version,
                    body.employee_id,
                    body.binding_id,
                    body.grant_id,
                    body.receipt_id,
                    token,
                    self.store._json(immutable),
                    stable_id(immutable),
                    self.store._json(audience),
                    self.store._json(
                        {identifier: audience[identifier] for identifier in body.approver_user_ids}
                    ),
                    m.instant_utc(body.release_expires_at),
                    now,
                    now,
                ),
            )
            availability_id = uuid4().hex
            c.execute(
                "INSERT INTO enterprise_workforce_availability_grants VALUES(?,?,?,?,?,?,?,'active',1,?,?)",
                (
                    availability_id,
                    user.tenant_id,
                    identifier,
                    user.user_id,
                    user.identity_version,
                    self.store._json(busy_audience),
                    m.instant_utc(body.release_expires_at),
                    now,
                    now,
                ),
            )
            with p.summary_scope(self.store, c, user, identifier, "summary"):
                record = self.store._create(
                    c, "enterprise_records", fields, user, "private", None, identifier
                )
                RecordService(self.store)._revision(c, user, record, "created")
            result = {
                "summary_id": identifier,
                "version": 1,
                "availability_grant_id": availability_id,
                "values": values,
            }
            return self._finish(c, user, command, finger, "summary.publish", identifier, body, result)

    def summary(self, user, identifier):
        with self.store._read_snapshot() as c:
            user = self._admit(c, user)
            record = self.store._get(c, "enterprise_records", identifier, user)
            reg = p.registry(self.store, c, user.tenant_id, identifier)
            if not reg:
                raise NotFoundError("当前人员资料不可用。")
            return self._summary_view(c, user, reg, record)

    def _summary_view(self, c, user, reg, record):
        policy_service = AccessPolicy(self.store)
        policy_service.require(c, user, record, "read", full=True)
        actor, policy, units, positions = policy_service._context(c, user, record)
        submit_policy = (
            not policy
            or not policy.get("enabled", True)
            or policy_service._matches(
                policy.get("actions", {}).get("submit"), actor, record, units, positions
            )
        )
        process_id = record.get("active_process_id") or record.get("last_process_id")
        process = (
            p.raw(self.store, c, user.tenant_id, "enterprise_processes", process_id) if process_id else None
        )
        usable = p.current_claim(self.store, c, reg) == "usable" and (
            process is None or p.intact(self.store, c, reg, process)
        )
        owner = (reg["owner_id"], reg["owner_epoch"]) == (user.user_id, user.identity_version)
        responsible = bool(
            process
            and process["status"] == "waiting_approval"
            and user.user_id in process["assignee_ids"]
            and json.loads(reg["approvers_json"]).get(user.user_id) == user.identity_version
        )
        result = {
            "summary_id": reg["id"],
            "version": reg["version"],
            "values": record["values"],
            "approval_status": process["status"] if process else "not_submitted",
            "process_id": process_id,
            "process_version": process["version"] if process else None,
            "current_verification": "usable" if usable else "unknown",
            "actions": {
                "submit": owner
                and usable
                and submit_policy
                and record["status"] in {"draft", "rejected"}
                and not record.get("active_process_id"),
                "approve": responsible and usable,
                "reject": responsible and usable,
                "transfer": responsible and usable,
                "revoke": owner and reg["state"] == "active",
            },
        }
        approvers = []
        for identifier, epoch in json.loads(reg["approvers_json"]).items():
            try:
                p.identity(c, user.tenant_id, identifier, epoch)
                approvers.append(identifier)
            except AccessError:
                continue
        result["approver_user_ids"] = approvers
        if owner:
            release = c.execute(
                "SELECT id,version,state FROM enterprise_workforce_availability_grants WHERE tenant_id=? AND summary_id=?",
                (user.tenant_id, reg["id"]),
            ).fetchone()
            if release:
                result.update(
                    availability_grant_id=release["id"],
                    availability_grant_version=release["version"],
                    availability_grant_state=release["state"],
                )
        return result

    def bootstrap(self, user):
        with self.store._read_snapshot() as c:
            user = self._admit(c, user)
            definitions = []
            for row in c.execute(
                f"SELECT {p.COLUMNS} FROM documents WHERE tenant_id=? AND kind='enterprise_process_definitions' AND (owner_id=? OR scope='team') ORDER BY id",
                (user.tenant_id, user.user_id),
            ):
                try:
                    definition = self.store._get(c, "enterprise_process_definitions", row["id"], user)
                except (AccessError, NotFoundError):
                    continue
                if definition.get("object_key") == p.KEY and all(
                    node["type"] in {"approval", "end"} for node in definition["nodes"]
                ):
                    definitions.append(
                        {"id": definition["id"], "name": definition["name"], "version": definition["version"]}
                    )
            return {
                "protocol": p.PROTOCOL,
                "identity": {
                    "tenant_id": user.tenant_id,
                    "user_id": user.user_id,
                    "identity_version": user.identity_version,
                },
                "actions": {
                    "register_employee": user.role == "admin",
                    "propose_binding": user.role == "admin",
                    "confirm_binding": True,
                    "create_grant": True,
                    "verify": True,
                    "publish_summary": True,
                },
                "definition_options": definitions,
                "inbox_sections": [
                    "employees",
                    "bindings_pending",
                    "grants_sent",
                    "grants_received",
                    "summaries",
                    "approvals",
                    "evidence",
                ],
            }

    def inbox(self, user, section, after_id="", limit=30):
        tables = {
            "employees": "enterprise_workforce_employees",
            "bindings_pending": "enterprise_workforce_bindings",
            "grants_sent": "enterprise_workforce_evidence_grants",
            "grants_received": "enterprise_workforce_evidence_grants",
            "summaries": "enterprise_workforce_summary_registry",
            "approvals": "enterprise_workforce_summary_registry",
            "evidence": "documents",
        }
        if section not in tables or not 1 <= limit <= 50:
            raise ValueError("人员收件箱分区或页长无效。")
        with self.store._read_snapshot() as c:
            user = self._admit(c, user)
            result = []
            for row in c.execute(
                "SELECT * FROM " + tables[section] + " WHERE tenant_id=? AND id>? ORDER BY id",
                (user.tenant_id, after_id),
            ):
                row = dict(row)
                try:
                    item = self._inbox_item(c, user, section, row)
                except (AccessError, NotFoundError, ConflictError):
                    continue
                if item is not None:
                    result.append({"id": row["id"], **item})
                if len(result) > limit:
                    break
            more = len(result) > limit
            result = result[:limit]
            return {
                "section": section,
                "identity_version": user.identity_version,
                "items": result,
                "next_cursor": result[-1]["id"] if more else None,
                "has_more": more,
                "count_is_total": False,
            }

    def _inbox_item(self, c, user, section, row):
        if section == "employees":
            owner = user.role == "admin" and (row["owner_id"], row["owner_epoch"]) == (
                user.user_id,
                user.identity_version,
            )
            binding_id = json.loads(row["data"]).get("binding_id")
            binding = self._row(c, "enterprise_workforce_bindings", user, binding_id) if binding_id else None
            if (
                owner
                or binding
                and binding["state"] == "confirmed"
                and (binding["account_id"], binding["account_epoch"]) == (user.user_id, user.identity_version)
            ):
                return self._employee_view(c, user, row)
        elif section == "bindings_pending":
            if row["state"] == "pending" and (row["account_id"], row["account_epoch"]) == (
                user.user_id,
                user.identity_version,
            ):
                data = json.loads(row["data"])
                p.identity(c, user.tenant_id, data["proposed_by"], data["proposer_epoch"], role="admin")
                employee = self._row(c, "enterprise_workforce_employees", user, row["employee_id"])
                return {
                    "binding_id": row["id"],
                    "employee": self._public_employee(employee),
                    "version": row["version"],
                    "state": "pending",
                    **{key: data[key] for key in ("start_date", "end_date", "timezone")},
                    "actions": {"confirm": True},
                }
        elif section.startswith("grants_"):
            role = "owner" if section == "grants_sent" else "verifier"
            if (row[role + "_id"], row[role + "_epoch"]) == (user.user_id, user.identity_version):
                data = json.loads(row["data"])
                active = row["state"] == "active" and datetime.fromisoformat(
                    data["starts_at"]
                ) <= datetime.now(UTC) < datetime.fromisoformat(data["expires_at"])
                usable = (
                    active
                    and p.current_claim(
                        self.store,
                        c,
                        {"tenant_id": user.tenant_id, "grant_id": row["id"], "receipt_id": None},
                    )
                    == "usable"
                )
                result = {
                    "grant_id": row["id"],
                    "version": row["version"],
                    "purpose": data["purpose"],
                    "state": row["state"],
                    "expires_at": data["expires_at"],
                    "rule_version": data["rule_version"],
                    "current_evidence": "usable" if usable else "unknown",
                    "actions": {
                        "download": role == "verifier" and usable,
                        "verify": role == "verifier" and usable,
                        "revoke": role == "owner" and row["state"] == "active",
                    },
                }
                if role == "owner":
                    result.update(employee_id=row["employee_id"], binding_id=data["binding_id"])
                return result
        elif section in {"summaries", "approvals"}:
            record = self.store._get(c, "enterprise_records", row["id"], user)
            view = self._summary_view(c, user, row, record)
            if section == "summaries":
                return view
            if view["process_id"]:
                process = p.raw(self.store, c, user.tenant_id, "enterprise_processes", view["process_id"])
                if process["status"] == "waiting_approval" and user.user_id in process["assignee_ids"]:
                    return view
        elif section == "evidence":
            if (
                row["kind"] != "enterprise_records"
                or row["scope"] != "private"
                or row["owner_id"] != user.user_id
            ):
                return None
            record = self.store._get(c, "enterprise_records", row["id"], user)
            if record.get("object_key") == p.KEY:
                return None
            AccessPolicy(self.store).require(c, user, record, "read", full=True)
            materials = []
            for item in c.execute(
                f"SELECT {p.COLUMNS} FROM documents WHERE tenant_id=? AND kind='enterprise_record_materials' AND "
                + self.store._json_field("record_id")
                + "=? ORDER BY id",
                (user.tenant_id, self.store._query_argument(record["id"], True)),
            ):
                try:
                    material = self.store._get(c, "enterprise_record_materials", item["id"], user)
                except (AccessError, NotFoundError):
                    continue
                if (
                    material["scope"] == "private"
                    and material["owner_id"] == user.user_id
                    and material["bytes"] > 0
                ):
                    materials.append(
                        {key: material[key] for key in ("id", "name", "version", "sha256", "bytes")}
                    )
            result = {
                "record_id": record["id"],
                "version": record["version"],
                "title": record["title"],
                "materials": materials,
            }
            if record.get("object_key") == "workforce_private_evidence":
                result.update({key: record["values"][key] for key in ("employee_id", "binding_id")})
            return result
        return None

    def abandon_command(self, user, key):
        """Atomically close only this actor/epoch's still-uncommitted original key.

        No body or business authority is inferred from the key. A committed
        command remains untouched and its receipt still requires normal GET ACL.
        """
        require_user_control()
        if not isinstance(key, str) or not key or len(key) > 160 or any(char.isspace() for char in key):
            raise ValueError("需要原始请求键。")
        with self.store._transaction() as c:
            user = self._admit(c, user, write=True)
            identifier = stable_id(p.PROTOCOL, user.tenant_id, user.user_id, user.identity_version, key)
            lock_key(self.store, c, identifier)
            row = c.execute(
                "SELECT * FROM enterprise_workforce_commands WHERE id=?", (identifier,)
            ).fetchone()
            if row is not None:
                if row["action"] == "request.abandoned":
                    return json.loads(row["receipt_json"])
                return {
                    "state": "known_committed",
                    "identity_version": user.identity_version,
                    "idempotency_key": key,
                }
            result = {
                "state": "known_abandoned",
                "identity_version": user.identity_version,
                "idempotency_key": key,
            }
            body = m.Command(version=0, idempotency_key=key)
            return self._finish(
                c,
                user,
                identifier,
                stable_id("request.abandoned", identifier),
                "request.abandoned",
                "",
                body,
                result,
            )

    def command_status(self, user, key):
        if not key or len(key) > 160 or any(char.isspace() for char in key):
            raise ValueError("需要原始请求键。")
        with self.store._read_snapshot() as c:
            user = self._admit(c, user)
            identifier = stable_id(p.PROTOCOL, user.tenant_id, user.user_id, user.identity_version, key)
            row = c.execute(
                "SELECT * FROM enterprise_workforce_commands WHERE id=?", (identifier,)
            ).fetchone()
            if row is None:
                return {"found": False}
            if row["action"] == "request.abandoned":
                return {"found": True, **json.loads(row["receipt_json"])}
            action, target = row["action"], row["target_id"]
            receipt = json.loads(row["receipt_json"])
            if action.startswith("employee.") or action == "binding.propose":
                if user.role != "admin":
                    raise AccessError("当前没有人员管理命令读取权限。")
                if action == "binding.propose":
                    binding = self._row(c, "enterprise_workforce_bindings", user, target)
                    employee_id = binding["employee_id"]
                else:
                    employee_id = target
                employee = self._row(c, "enterprise_workforce_employees", user, employee_id)
                self._grant_user(c, user, employee, owner=True)
            elif action == "binding.confirm":
                binding = self._row(c, "enterprise_workforce_bindings", user, target)
                if (binding["account_id"], binding["account_epoch"]) != (user.user_id, user.identity_version):
                    raise AccessError("当前没有本人绑定结果读取权限。")
            elif action in {"grant.create", "grant.revoke", "availability.revoke"}:
                table = (
                    "enterprise_workforce_availability_grants"
                    if action == "availability.revoke"
                    else "enterprise_workforce_evidence_grants"
                )
                grant = self._row(c, table, user, receipt.get("grant_id", target))
                self._grant_user(c, user, grant, owner=True)
            elif action == "evidence.verify":
                grant = self._row(c, "enterprise_workforce_evidence_grants", user, receipt["grant_id"])
                data = json.loads(grant["data"])
                if (
                    (grant["verifier_id"], grant["verifier_epoch"]) != (user.user_id, user.identity_version)
                    or grant["state"] != "active"
                    or not datetime.fromisoformat(data["starts_at"])
                    <= datetime.now(UTC)
                    < datetime.fromisoformat(data["expires_at"])
                ):
                    raise AccessError("当前核验用途已无权恢复此私有结果。")
            elif action.startswith("summary."):
                record = self.store._get(
                    c,
                    "enterprise_records",
                    target if action != "summary.publish" else receipt["summary_id"],
                    user,
                )
                AccessPolicy(self.store).require(c, user, record, "read", full=True)
            elif action == "evidence.create":
                record = self.store._get(c, "enterprise_records", receipt["record_id"], user)
                AccessPolicy(self.store).require(c, user, record, "read", full=True)
            return {"found": True, "action": action, "receipt": receipt}

    def submit(self, user, identifier, request):
        return self._process(user, identifier, m.SummarySubmit.model_validate(request), "submit")

    def act(self, user, identifier, request):
        return self._process(user, identifier, m.SummaryAction.model_validate(request), "act")

    def _process(self, user, identifier, body, action):
        require_user_control()
        with self.store._transaction() as c:
            user = self._admit(c, user, write=True)
            command, finger, replay = self._command(c, user, "summary." + action, identifier, body)
            record = self.store._get(c, "enterprise_records", identifier, user)
            reg = p.registry(self.store, c, user.tenant_id, identifier)
            if not reg:
                raise NotFoundError("当前人员资料不可用。")
            if replay is not None:
                return replay
            lock_key(self.store, c, stable_id(user.tenant_id, "workforce-summary", identifier))
            binding = self._row(c, "enterprise_workforce_bindings", user, reg["binding_id"])
            lock_key(self.store, c, stable_id(user.tenant_id, "member-capacity", binding["account_id"]))
            self._cas(reg, body.version)
            if p.current_claim(self.store, c, reg) != "usable":
                raise ConflictError("人员证明当前未知或待复核，不能进行新审批。")
            delegated = ProcessService(TransactionStore(self.store, c), None)
            if action == "submit":
                if (reg["owner_id"], reg["owner_epoch"]) != (user.user_id, user.identity_version):
                    raise AccessError("只有实际发布人可发起摘要审批。")
                definition = self.store._get(c, "enterprise_process_definitions", body.definition_id, user)
                if any(node["type"] not in {"approval", "end"} for node in definition["nodes"]):
                    raise AccessError("本基础仅支持明确人工审批，不派生AI或外部动作。")
                if not any(
                    node["type"] == "approval" and node.get("assignee_ids") for node in definition["nodes"]
                ):
                    raise AccessError("人员摘要必须经过明确主管的实际人工审批。")
                if any(user.user_id in node.get("assignee_ids", []) for node in definition["nodes"]):
                    raise AccessError("摘要申请人不能替代主管办理本人批准。")
                process_key = stable_id("workforce-submit", command)
                process_id = hashlib.sha256(
                    self.store._json(
                        [user.tenant_id, user.user_id, "enterprise-process", process_key]
                    ).encode()
                ).hexdigest()
                with (
                    p.summary_scope(self.store, c, user, identifier, "submit", process_id),
                    user_review_scope(user),
                ):
                    process = delegated.start(
                        user,
                        {
                            "record_id": identifier,
                            "definition_id": body.definition_id,
                            "idempotency_key": process_key,
                        },
                    )
            else:
                if json.loads(reg["approvers_json"]).get(user.user_id) != user.identity_version:
                    raise AccessError("只有明确发布的当前主管可处理摘要审批，申请人不能代批。")
                process_id = record.get("active_process_id")
                if not process_id:
                    raise ConflictError("摘要没有当前待处理流程。")
                process = p.raw(self.store, c, user.tenant_id, "enterprise_processes", process_id)
                if not p.intact(self.store, c, reg, process):
                    raise ConflictError("人员审批来源当前未知或待复核，不能进行新动作。")
                with (
                    p.summary_scope(self.store, c, user, identifier, "act", process_id),
                    user_review_scope(user),
                ):
                    process = delegated.act(
                        user,
                        process_id,
                        {
                            "version": body.process_version,
                            "action": body.action,
                            # The user's original explanation remains in the
                            # private command receipt. Shared process history
                            # receives only this closed action description.
                            "comment": {
                                "approve": "实际主管已核对完整安全摘要并批准。",
                                "reject": "实际主管已核对安全摘要并退回。",
                                "transfer": "实际主管明确转交给已授权的当前主管。",
                            }[body.action],
                            "target_user_id": body.target_user_id,
                        },
                    )
            c.execute(
                "UPDATE enterprise_workforce_summary_registry SET version=version+1,updated_at=? WHERE id=? AND version=?",
                (utc_now(), identifier, body.version),
            )
            result = {
                "summary_id": identifier,
                "version": body.version + 1,
                "process_id": process["id"],
                "process_version": process["version"],
                "approval_status": process["status"],
            }
            return self._finish(
                c, user, command, finger, "summary." + action, identifier, body, result, body.version + 1
            )

    def availability(self, user, employee_id, start_at, end_at, purpose="planning.busy"):
        start, end = m.instant_utc(start_at), m.instant_utc(end_at)
        if start >= end or purpose != "planning.busy":
            raise ValueError("请明确授权忙闲用途与有效区间。")
        with self.store._read_snapshot() as c:
            user = self._admit(c, user)
            return self._availability(c, user, employee_id, start, end)

    def _availability(self, c, user, employee_id, start, end):
        rows = []
        for grant in c.execute(
            "SELECT * FROM enterprise_workforce_availability_grants WHERE tenant_id=?", (user.tenant_id,)
        ):
            audience = json.loads(grant["audience_json"])
            if (
                audience.get(user.user_id) != user.identity_version
                or grant["state"] != "active"
                or datetime.fromisoformat(grant["expires_at"]) <= datetime.now(UTC)
            ):
                continue
            reg = p.registry(self.store, c, user.tenant_id, grant["summary_id"])
            if not reg or reg["employee_id"] != employee_id:
                continue
            try:
                value = json.loads(reg["immutable_json"])["values"]
                if not isinstance(value, dict) or not {"start_at", "end_at"} <= value.keys():
                    continue
            except (TypeError, ValueError, KeyError):
                continue
            if value["end_at"] <= start or value["start_at"] >= end:
                continue
            usable = p.current_claim(self.store, c, reg) == "usable"
            try:
                record = p.raw(self.store, c, user.tenant_id, "enterprise_records", reg["id"])
                usable = usable and p.intact(self.store, c, reg, record)
                p.identity(c, user.tenant_id, grant["owner_id"], grant["owner_epoch"])
                process = p.raw(
                    self.store,
                    c,
                    user.tenant_id,
                    "enterprise_processes",
                    record.get("last_process_id") or record.get("active_process_id"),
                )
                usable = (
                    usable
                    and p.intact(self.store, c, reg, process)
                    and process["status"] == "completed"
                    and record["status"] == "approved"
                )
                approvals = [h for h in process["history"] if h.get("action") == "approve"]
                usable = usable and bool(approvals)
                for approval in approvals:
                    origin = approval.get("execution_origin", {})
                    if (
                        origin.get("channel") != "authenticated_user_review"
                        or origin.get("actor_id") != approval["actor_id"]
                    ):
                        usable = False
                    p.identity(c, user.tenant_id, approval["actor_id"], origin.get("identity_version"))
            except (AccessError, NotFoundError, KeyError, ValueError, TypeError):
                usable = False
            rows.append(
                {
                    "start_at": max(start, value["start_at"]),
                    "end_at": min(end, value["end_at"]),
                    "state": "busy" if usable else "unknown",
                    "version": stable_id(reg["id"], reg["version"], grant["version"], usable),
                }
            )
        return {"intervals": rows, "uncovered_state": "unknown", "purpose": "planning.busy"}

    def availability_guard(self, c, user, account_id, start_at, end_at):
        """Future project integration must call under the existing shared capacity lock.

        This supplies opaque intervals only, never changes base capacity or
        converts days to hours. No authorized fact means unknown, not free.
        """
        lock_key(self.store, c, stable_id(user.tenant_id, "member-capacity", account_id))
        user = active_principal(self.store, c, user)
        start, end = m.instant_utc(start_at), m.instant_utc(end_at)
        if start >= end:
            raise ValueError("忙闲守卫区间无效。")
        rows = []
        for binding in c.execute(
            "SELECT employee_id,account_epoch FROM enterprise_workforce_bindings WHERE tenant_id=? AND account_id=? AND state='confirmed'",
            (user.tenant_id, account_id),
        ):
            try:
                p.identity(c, user.tenant_id, account_id, binding["account_epoch"])
            except AccessError:
                continue
            rows.extend(self._availability(c, user, binding["employee_id"], start, end)["intervals"])
        return {"intervals": rows, "uncovered_state": "unknown", "purpose": "planning.busy"}
