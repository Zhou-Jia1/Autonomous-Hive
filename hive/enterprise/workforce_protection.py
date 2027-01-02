"""Exact workforce-summary boundary. Never grants access to private evidence parents."""

from __future__ import annotations

import asyncio
import json
import threading
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import UTC, datetime
from types import SimpleNamespace
from zoneinfo import ZoneInfo

from hive.enterprise.records import stable_id
from hive.identity import member_state
from hive.store import AccessError, ConflictError, NotFoundError

KEY = "workforce_leave_summary"
MARKER = "workforce_privacy_origin"
PROTOCOL = "enterprise_workforce_privacy_v1"
REGISTRY = "enterprise_workforce_summary_registry"
PRIVATE_KINDS = {
    "enterprise_workforce_" + name
    for name in (
        "employees",
        "bindings",
        "evidence_grants",
        "verification_receipts",
        "summary_registry",
        "availability_grants",
        "commands",
        "audits",
    )
}
COLUMNS = "kind,id,tenant_id,owner_id,scope,task_id,data,version,created_at,updated_at"
_SEAL = ContextVar("workforce_private_summary_seal", default=None)


def _task():
    try:
        return id(asyncio.current_task())
    except RuntimeError:
        return None


def _connection(c):
    while type(c).__module__ in {"hive.enterprise.revenue_base", "hive.enterprise.read_scope"} and hasattr(
        c, "connection"
    ):
        c = c.connection
    return c


@contextmanager
def summary_scope(store, c, user, entity_id, action, process_id=None):
    from hive.enterprise.tool_invocation import require_user_control

    require_user_control()
    value = (
        id(store),
        id(_connection(c)),
        user.tenant_id,
        user.user_id,
        user.identity_version,
        entity_id,
        action,
        process_id,
        threading.get_ident(),
        _task(),
    )
    if _SEAL.get() is not None:
        raise AccessError("人员摘要操作不能嵌套或替换认证身份。")
    token = _SEAL.set(value)
    try:
        yield
    finally:
        _SEAL.reset(token)


def sealed(store, c, user, entity_id, actions, process_id=None):
    store = getattr(store, "_workforce_origin", store)
    value = _SEAL.get()
    return bool(
        value
        and value[:6]
        == (id(store), id(_connection(c)), user.tenant_id, user.user_id, user.identity_version, entity_id)
        and value[6] in actions
        and (process_id is None or value[7] == process_id)
        and value[8:] == (threading.get_ident(), _task())
    )


def identity(c, tenant, identifier, epoch, *, role=None):
    row = c.execute("SELECT id,role FROM users WHERE tenant_id=? AND id=?", (tenant, identifier)).fetchone()
    if row is None or role is not None and row["role"] != role:
        raise AccessError("当前参与人权限已变化。")
    state = member_state(None, c, tenant, identifier)
    if not state["enabled"] or state["status_version"] != epoch:
        raise AccessError("当前参与人身份代际已变化。")
    return row


def exists(store, c):
    if hasattr(store, "pool"):
        return (
            c.execute(
                "SELECT table_name FROM information_schema.tables WHERE table_schema=current_schema() AND table_name=?",
                (REGISTRY,),
            ).fetchone()
            is not None
        )
    return (
        c.execute("SELECT name FROM sqlite_master WHERE type='table' AND name=?", (REGISTRY,)).fetchone()
        is not None
    )


def registry(store, c, tenant, identifier):
    if not exists(store, c):
        return None
    row = c.execute(
        "SELECT * FROM enterprise_workforce_summary_registry WHERE tenant_id=? AND id=?", (tenant, identifier)
    ).fetchone()
    return dict(row) if row else None


def raw(store, c, tenant, kind, identifier):
    row = c.execute(
        f"SELECT {COLUMNS} FROM documents WHERE kind=? AND id=? AND tenant_id=?", (kind, identifier, tenant)
    ).fetchone()
    if row is None:
        raise NotFoundError("人员来源当前不可核验。")
    return store._document(row)


def related(store, c, document):
    if type(document) is not dict:
        document = dict(document)
        if "data" in document and "kind" in document and "id" in document:
            document = store._document(document)
    kind, tenant = document.get("kind"), document.get("tenant_id")
    if kind == "enterprise_records":
        reg = registry(store, c, tenant, document.get("id"))
        return reg, bool(reg or document.get("object_key") == KEY or MARKER in document)
    if kind in {"enterprise_processes", "enterprise_record_revisions", "enterprise_record_materials"}:
        reg = registry(store, c, tenant, document.get("record_id"))
        return reg, bool(reg or document.get("object_key") == KEY or MARKER in document)
    return None, MARKER in document


def immutable(document):
    return {
        key: document.get(key)
        for key in ("object_key", "title", "values", "schema_snapshot", "schema_revision", MARKER)
    }


def intact(store, c, reg, document):
    """Pure registry integrity, without extending the caller's read audience."""
    try:
        parent = (
            document
            if document.get("kind") == "enterprise_records"
            else raw(store, c, reg["tenant_id"], "enterprise_records", reg["id"])
        )
        marker = parent.get(MARKER)
        if (
            parent["id"] != reg["id"]
            or parent["tenant_id"] != reg["tenant_id"]
            or parent["scope"] != "private"
            or parent["owner_id"] != reg["owner_id"]
            or parent.get("task_id")
            or immutable(parent) != json.loads(reg["immutable_json"])
            or stable_id(immutable(parent)) != reg["immutable_sha256"]
            or marker
            != {
                "protocol": PROTOCOL,
                "record_id": reg["id"],
                "tenant_id": reg["tenant_id"],
                "owner_id": reg["owner_id"],
                "owner_epoch": reg["owner_epoch"],
                "input_version": 1,
                "token": reg["token"],
            }
        ):
            return False
        if document.get("kind") == "enterprise_records":
            return True
        if (
            document.get("tenant_id") != reg["tenant_id"]
            or document.get("record_id") != reg["id"]
            or document.get("scope") != "private"
            or document.get("task_id")
            or document.get(MARKER) != marker
        ):
            return False
        if document.get("kind") == "enterprise_processes":
            return (
                document.get("owner_id") == reg["owner_id"]
                and document.get("object_key") == KEY
                and document.get("snapshot") == parent["values"]
                and document.get("schema_snapshot") == parent["schema_snapshot"]
            )
        return (
            document.get("kind") == "enterprise_record_revisions"
            and document.get("values") == parent["values"]
        )
    except (AccessError, NotFoundError, KeyError, ValueError, TypeError):
        return False


def readable(store, c, user, document):
    if type(document) is not dict:
        document = dict(document)
        if "data" in document and "kind" in document and "id" in document:
            document = store._document(document)
    reg, protected = related(store, c, document)
    if not protected:
        return None
    try:
        if reg is None or reg["tenant_id"] != user.tenant_id:
            return False
        identity(c, user.tenant_id, user.user_id, user.identity_version)
        audience = json.loads(reg["audience_json"])
        if audience.get(user.user_id) != user.identity_version:
            return False
        if (user.user_id != reg["owner_id"] or user.identity_version != reg["owner_epoch"]) and (
            reg["state"] != "active" or datetime.fromisoformat(reg["expires_at"]) <= datetime.now(UTC)
        ):
            return False
        parent = (
            document
            if document.get("kind") == "enterprise_records"
            else raw(store, c, user.tenant_id, "enterprise_records", reg["id"])
        )
        if not intact(store, c, reg, document):
            return False
        # This is the one private-record read exception. It must still intersect
        # current object and full-field policy; use its pure context/matcher to
        # avoid recursive AccessPolicy.access -> readable -> access calls.
        from hive.enterprise.permissions import AccessPolicy

        policy_service = AccessPolicy(store)
        actor, policy, units, positions = policy_service._context(c, user, parent)
        if policy and policy.get("enabled", True):
            if not policy_service._matches(
                policy.get("actions", {}).get("read"), actor, parent, units, positions
            ):
                return False
            for field in {f["key"] for f in parent["schema_snapshot"]} | set(parent["values"]):
                if not policy_service._matches(
                    policy.get("fields", {}).get(field, {}).get("read"), actor, parent, units, positions
                ):
                    return False
        return True
    except (AccessError, ConflictError, NotFoundError, KeyError, ValueError, TypeError):
        return False


def evaluate_source_owner_current_authority(store, c, grant, record, material):
    """Evaluate source owner current authority, never execute as the owner.

    This context only evaluates existing permission predicates. It must never
    enter owner UserControl/review scope or call any record, material, download,
    mutation or tool service. The authenticated checker remains the caller;
    explicit single-material grant and SHA checks still govern the actual bytes.
    """
    from hive.enterprise.permissions import AccessPolicy
    from hive.enterprise.tool_read_access import document_readable
    from hive.identity import active_principal

    subject = active_principal(
        store,
        c,
        SimpleNamespace(
            user_id=grant["owner_id"],
            tenant_id=grant["tenant_id"],
            identity_version=grant["owner_epoch"],
        ),
    )
    for document in (record, material):
        if not store._parent_readable(c, document, subject) or not document_readable(
            store, c, subject, document
        ):
            return False
    AccessPolicy(store).require(c, subject, record, "read", full=True)
    return True


def current_claim(store, c, reg):
    """Current integrity axis, separate from immutable historical verification."""
    from hive.enterprise.materials import RecordMaterials

    try:
        tenant = reg["tenant_id"]
        grant = c.execute(
            "SELECT * FROM enterprise_workforce_evidence_grants WHERE tenant_id=? AND id=?",
            (tenant, reg["grant_id"]),
        ).fetchone()
        receipt = c.execute(
            "SELECT * FROM enterprise_workforce_verification_receipts WHERE tenant_id=? AND id=?",
            (tenant, reg["receipt_id"]),
        ).fetchone()
        if not grant or (reg.get("receipt_id") is not None and not receipt) or grant["state"] != "active":
            return "unknown"
        data = json.loads(grant["data"])
        now = datetime.now(UTC)
        if reg.get("expires_at") and (
            reg.get("state") != "active" or datetime.fromisoformat(reg["expires_at"]) <= now
        ):
            return "unknown"
        if not datetime.fromisoformat(data["starts_at"]) <= now < datetime.fromisoformat(data["expires_at"]):
            return "unknown"
        identity(c, tenant, grant["owner_id"], grant["owner_epoch"], role=data["owner_role"])
        identity(c, tenant, grant["verifier_id"], grant["verifier_epoch"], role=data["verifier_role"])
        employee = c.execute(
            "SELECT * FROM enterprise_workforce_employees WHERE tenant_id=? AND id=?",
            (tenant, grant["employee_id"]),
        ).fetchone()
        binding = c.execute(
            "SELECT * FROM enterprise_workforce_bindings WHERE tenant_id=? AND id=?",
            (tenant, data["binding_id"]),
        ).fetchone()
        if (
            not employee
            or not binding
            or binding["state"] != "confirmed"
            or binding["version"] != data["binding_version"]
        ):
            return "unknown"
        person, dates = json.loads(employee["data"]), json.loads(binding["data"])
        identity(c, tenant, employee["owner_id"], employee["owner_epoch"], role="admin")
        identity(c, tenant, binding["account_id"], binding["account_epoch"])
        today = now.astimezone(ZoneInfo(dates["timezone"])).date().isoformat()
        if (
            person.get("binding_id") != binding["id"]
            or dates["start_date"] > today
            or dates.get("end_date")
            and today > dates["end_date"]
        ):
            return "unknown"
        unit = raw(store, c, tenant, "enterprise_units", person["unit_id"])
        if (
            not unit.get("active", True)
            or unit["version"] != data["unit_version"]
            or unit["id"] != data["unit_id"]
        ):
            return "unknown"
        record = raw(store, c, tenant, "enterprise_records", grant["record_id"])
        material = raw(store, c, tenant, "enterprise_record_materials", grant["material_id"])
        if (
            record["scope"] != "private"
            or record["owner_id"] != grant["owner_id"]
            or record["version"] != data["source_version"]
            or material["scope"] != "private"
            or material["owner_id"] != grant["owner_id"]
            or material["record_id"] != record["id"]
            or material["version"] != data["material_version"]
            or material["sha256"] != data["sha256"]
            or material["bytes"] != data["bytes"]
            or material["bytes"] <= 0
        ):
            return "unknown"
        if not evaluate_source_owner_current_authority(store, c, grant, record, material):
            return "unknown"
        policy_id = stable_id(tenant, "enterprise-policy", record["object_key"])
        policy = c.execute(
            "SELECT version FROM documents WHERE tenant_id=? AND kind='enterprise_access_policies' AND id=?",
            (tenant, policy_id),
        ).fetchone()
        if (policy["version"] if policy else 0) != data["policy_version"]:
            return "unknown"
        policy_event = c.execute(
            "SELECT COALESCE(MAX(id),0) AS n FROM events WHERE tenant_id=? AND source_kind='enterprise_access_policies' AND source_id=?",
            (tenant, policy_id),
        ).fetchone()["n"]
        if policy_event != data["policy_event"]:
            return "unknown"
        if receipt:
            facts = json.loads(receipt["data"])
            latest = c.execute(
                "SELECT MAX(sequence) AS n FROM enterprise_workforce_verification_receipts WHERE tenant_id=? AND grant_id=?",
                (tenant, grant["id"]),
            ).fetchone()["n"]
            if (
                facts["result"] != "checked"
                or facts["grant_version"] != grant["version"]
                or receipt["sequence"] != latest
            ):
                return "unknown"
        materials = RecordMaterials(store)
        materials._verify_bytes(material, materials._path(material))
        return "usable"
    except (AccessError, ConflictError, NotFoundError, KeyError, ValueError, TypeError, OSError):
        return "unknown"


def check_create(store, c, kind, fields, user, scope, task_id, identifier):
    if kind in PRIVATE_KINDS:
        raise AccessError("人员私有账本不能作为通用文档伪造。")
    reserved_schema = kind in {"enterprise_schemas", "enterprise_schema_versions"} and (
        fields.get("key") == KEY or fields.get("schema_key") == KEY
    )
    if reserved_schema:
        if not sealed(store, c, user, stable_id(user.tenant_id, "schema", KEY), {"schema"}):
            raise AccessError("人员摘要定义只能由封闭服务创建。")
        return
    document = {
        **fields,
        "kind": kind,
        "id": identifier,
        "tenant_id": user.tenant_id,
        "owner_id": user.user_id,
        "scope": scope,
        "task_id": task_id,
    }
    reg, protected = related(store, c, document)
    if not protected:
        return
    if reg is None or scope != "private" or task_id is not None:
        raise AccessError("人员摘要缺少不可复制的服务器登记。")
    if kind == "enterprise_records":
        allowed = (
            sealed(store, c, user, reg["id"], {"summary"})
            and immutable(document) == json.loads(reg["immutable_json"])
            and user.user_id == reg["owner_id"]
        )
    elif kind == "enterprise_processes":
        allowed = (
            sealed(store, c, user, reg["id"], {"submit"}, identifier)
            and fields.get("snapshot") == json.loads(reg["immutable_json"])["values"]
        )
    elif kind == "enterprise_record_revisions":
        allowed = (
            sealed(store, c, user, reg["id"], {"summary", "submit", "act"})
            and fields.get("values") == json.loads(reg["immutable_json"])["values"]
        )
    else:
        allowed = False
    if not allowed:
        raise AccessError("不能伪造或复制人员安全摘要及其派生事实。")
    if kind != "enterprise_records":
        fields[MARKER] = json.loads(reg["immutable_json"])[MARKER]


def check_update(store, c, document, changes, scope, user):
    if document["kind"] in PRIVATE_KINDS:
        raise AccessError("人员私有账本不能作为通用文档改写。")
    if document["kind"] in {"enterprise_schemas", "enterprise_schema_versions"} and (
        document.get("key") == KEY or document.get("schema_key") == KEY
    ):
        raise AccessError("人员摘要固定定义不可修改。")
    reg, protected = related(store, c, document)
    proposed = {**document, **changes, "scope": scope}
    _, new_protected = related(store, c, proposed)
    if not protected and not new_protected:
        return
    if not reg or scope != "private":
        raise AccessError("人员摘要保护不能移除或迁移。")
    if document["kind"] == "enterprise_records":
        allowed = (
            sealed(store, c, user, reg["id"], {"submit", "act"})
            and set(changes) <= {"status", "active_process_id", "last_process_id"}
            and immutable(proposed) == json.loads(reg["immutable_json"])
        )
    elif document["kind"] == "enterprise_processes":
        allowed = sealed(store, c, user, reg["id"], {"submit", "act"}, document["id"])
        allowed = (
            allowed
            and intact(store, c, reg, document)
            and all(
                proposed.get(key) == document.get(key)
                for key in ("record_id", "object_key", "snapshot", "schema_snapshot", "definition_snapshot")
            )
        )
    else:
        allowed = False
    if not allowed or current_claim(store, c, reg) != "usable":
        raise AccessError("人员摘要仅能按当前有效来源通过原人工流程变更。")


def check_delete(store, c, user, document):
    _, protected = related(store, c, document)
    if (
        protected
        or document["kind"] in {"enterprise_schemas", "enterprise_schema_versions"}
        and (document.get("key") == KEY or document.get("schema_key") == KEY)
    ):
        raise AccessError("人员摘要及核验历史不可通过通用删除接口移除。")


def private_assignment_allowed(store, c, user, record, participants):
    reg, protected = related(store, c, record)
    if not protected or not reg or not sealed(store, c, user, reg["id"], {"submit", "act"}):
        return False
    try:
        audience = json.loads(reg["approvers_json"])
        value = _SEAL.get()
        if value[6] == "submit":
            audience[reg["owner_id"]] = reg["owner_epoch"]
        for identifier in participants:
            identity(c, user.tenant_id, identifier, audience[identifier])
        return readable(store, c, user, record) is True and current_claim(store, c, reg) == "usable"
    except (AccessError, KeyError):
        return False


def event_readable(store, c, user, event):
    if event["source_kind"] not in {
        "enterprise_records",
        "enterprise_processes",
        "enterprise_record_revisions",
        "enterprise_record_materials",
    }:
        return None
    try:
        document = raw(store, c, user.tenant_id, event["source_kind"], event["source_id"])
        return readable(store, c, user, document)
    except NotFoundError:
        return False if registry(store, c, user.tenant_id, event["source_id"]) else None
