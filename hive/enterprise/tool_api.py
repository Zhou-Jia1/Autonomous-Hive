"""Authenticated owner controls for scoped enterprise task execution."""
import time
from typing import Literal

from fastapi import Depends
from pydantic import Field

from hive.enterprise.records import RECORDS, stable_id
from hive.enterprise.supplier_governance import SupplierGovernanceService
from hive.enterprise.supplier_governance_contract import OPERATION_SOURCE
from hive.enterprise.tool_definitions import SUMMARIES, TITLES
from hive.enterprise.tool_delegations import EnterpriseDelegationService
from hive.enterprise.tool_invocation import require_user_control
from hive.enterprise.tool_models import TOOL_NAMES, DelegationCreate, DelegationNarrow, StrictContract, Text
from hive.enterprise.tool_read_access import (
    POINTER,
    control_metadata,
    delegation_control_scope,
    require_task_read,
)
from hive.identity import active_principal
from hive.mcp_client import tool_allowed
from hive.models import TaskCreate
from hive.store import AccessError, ConflictError, NotFoundError

PREFIX = "/api/enterprise/tool-bridge"


class DelegationRevoke(StrictContract):
    version: int = Field(ge=1)
    reason: Text


class BusinessTaskCreate(StrictContract):
    title: str = Field(min_length=1, max_length=200)
    goal: str = Field(min_length=1, max_length=30000)
    mode: str = "hybrid"
    grant_id: Text
    provider_id: Text
    idempotency_key: Text


class BusinessTaskControl(StrictContract):
    action: Literal["pause", "resume", "cancel"]
    version: int = Field(ge=1)


def pick(row, names):
    return {name: row[name] for name in names if name in row}


class EnterpriseToolControl:
    def __init__(self, store, runtime=None):
        self.store = store
        self.runtime = runtime
        self.delegations = EnterpriseDelegationService(store)
        self.supplier = SupplierGovernanceService(store)

    def create_task(self, user, body):
        require_user_control()
        if body.mode not in {"hybrid", "hive", "orchestrated", "colony"}:
            raise ValueError("请选择有效的执行模式。")
        if self.runtime is None:
            raise ConflictError("执行服务尚未就绪。")
        grant = self.store.get("grants", body.grant_id, user)
        provider = self.store.get("providers", body.provider_id, user)
        if grant.get("revoked") or (grant.get("expires_at") is not None and grant["expires_at"] <= time.time()):
            raise AccessError("请选择当前有效授权；旧授权保持撤销。")
        if not provider.get("enabled", True):
            raise AccessError("请选择已启用的模型连接。")
        request = TaskCreate.model_validate({**body.model_dump(exclude={"idempotency_key"}),
            "scope": "private", "start_paused": True})
        digest = stable_id(request.model_dump())
        task = self.runtime.create_task(user, request,
            trigger_key="enterprise-private-task:" + body.idempotency_key,
            enterprise_task_request_digest=digest)
        if task.get("enterprise_task_request_digest") != digest:
            raise ConflictError("原创建请求已用于其他目标，请先核对原任务。")
        return {"task_id": task["id"], "status": task["status"], "scope": task["scope"]}

    def control_task(self, user, task_id, body):
        require_user_control()
        if self.runtime is None:
            raise ConflictError("执行服务尚未就绪。")
        current = self.status(user, task_id)
        if body.action == "resume" and not current.get("delegation"):
            raise AccessError("请先为此任务绑定明确的业务委托。")
        self.runtime.control(user, task_id, body.action, expected_version=body.version)
        return self.status(user, task_id)

    def tasks(self, user):
        require_user_control()
        result = []
        with self.store._read_snapshot() as c:
            user = active_principal(self.store, c, user)
            rows = c.execute("SELECT * FROM documents WHERE kind='tasks' AND tenant_id=? AND owner_id=? "
                             "AND scope='private' ORDER BY created_at DESC,id", (user.tenant_id, user.user_id))
            for row in rows:
                task = self.store._document(row)
                if task.get("parent_id"):
                    continue
                shown = control_metadata(self.store, c, user, task["id"])
                try:
                    readable = self.store._get(c, "tasks", task["id"], user)
                except (AccessError, NotFoundError, ConflictError):
                    shown.update(can_read=False, can_bind=False, title="受保护业务任务")
                else:
                    shown.update(can_read=True, can_bind=not readable.get(POINTER)
                        and readable["status"] in {"paused", "queued"},
                        title=readable.get("title") or "私有任务")
                result.append(shown)
        return {"tasks": result, "visibility": "current_owner_private_roots"}

    def status(self, user, task_id):
        require_user_control()
        with self.store._read_snapshot() as c:
            user = active_principal(self.store, c, user)
            result = control_metadata(self.store, c, user, task_id)
            if result.get("parent_id"):
                raise AccessError("请从主任务管理业务委托。")
        result["can_read"] = False
        prepared = bool(result.get("enterprise_proposal_prepare_protocol"))
        if prepared:
            result["can_resume"] = False
        try:
            self.store.get("tasks", task_id, user)
        except (AccessError, ConflictError, NotFoundError):
            pass
        else:
            result["can_read"] = True
        identifier = result.get(POINTER)
        if identifier:
            with delegation_control_scope(self.store, user, delegation_id=identifier, root_task_id=task_id):
                value = self.delegations.get(user, identifier)
            result["delegation"] = pick(value, ("id", "version", "authority_epoch", "revoked", "expires_at",
                "tool_names", "supplier_operations", "source_scope", "allow_descendants"))
            if result["can_read"]:
                result["delegation"].update(pick(value, ("resource_bindings", "review_binding")))
        if result["can_read"]:
            try:
                with self.store._read_snapshot() as c:
                    from hive.enterprise.tool_read_access import authority_admission_guard

                    authority_admission_guard(self.store, c, user.tenant_id)
                    latest = self.store._get(c, "tasks", task_id, user)
                    meta = require_task_read(self.store, c, user, task_id)
                    if latest.get(POINTER) != identifier or (identifier and (
                            meta is None or meta["delegation"]["version"] != result["delegation"]["version"]
                            or meta["delegation"]["authority_epoch"] != result["delegation"]["authority_epoch"])):
                        raise AccessError("读取期间业务委托已变化。")
                    if prepared and latest["status"] in {"paused", "blocked"}:
                        from hive.enterprise.proposal_handoff import admit_resume

                        try:
                            admit_resume(self.store, c, user, latest)
                        except (AccessError, ConflictError, NotFoundError):
                            pass
                        else:
                            result["can_resume"] = True
            except (AccessError, ConflictError, NotFoundError):
                result["can_read"] = False
                if prepared:
                    result["can_resume"] = False
                if "delegation" in result:
                    result["delegation"].pop("resource_bindings", None)
                    result["delegation"].pop("review_binding", None)
        return result

    def options(self, user, task_id):
        require_user_control()
        status = self.status(user, task_id)
        with delegation_control_scope(self.store, user, root_task_id=task_id):
            task = self.store.get("tasks", task_id, user)
        if task["scope"] != "private" or task.get("parent_id"):
            raise AccessError("业务委托仅适用于本人私有主任务。")
        if not task.get("grant_id"):
            raise AccessError("请先为此任务选择有效的执行授权。")
        grant = self.store.get("grants", task["grant_id"], user)
        active = not grant.get("revoked") and (grant.get("expires_at") is None or grant["expires_at"] > time.time())
        allowed = [name for name in TOOL_NAMES if active and tool_allowed(name, grant.get("tools", []))]
        if not active:
            return {"task": status, "grant_active": False, "tools": [], "operations": [], "resources": {},
                    "review_definitions": [], "message": "此授权已失效，未恢复或扩大任何权限。"}
        previous = None
        if task.get(POINTER):
            with delegation_control_scope(self.store, user, delegation_id=task[POINTER]):
                previous = self.delegations.get(user, task[POINTER])
            if previous.get("revoked"):
                return {"task": status, "grant_active": True, "tools": [], "operations": [], "resources": {},
                        "review_definitions": [], "message": "此业务委托已撤销；既有历史保持保护，请为新工作新建私有任务。"}
            allowed = [name for name in allowed if name in previous["tool_names"]]
        options = self.supplier.options(user)
        resources = {
            "suppliers": [pick(row, ("id", "title", "version")) for row in options["suppliers"]],
            "purchases": [pick(row, ("id", "title", "version")) for row in options.get("purchases", [])],
            "units": [pick(row, ("id", "name", "code")) for row in options["organizations"]],
            "scopes": [pick(row, ("id", "scope_key", "region", "current")) for row in options["policies"]
                       if row.get("current")],
            "sources": [],
        }
        with self.store._read_snapshot() as c:
            from hive.enterprise.supplier_governance_contract import SOURCE_KEYS

            for source in self.supplier.base.rows(c, user, RECORDS):
                if source.get("object_key") not in SOURCE_KEYS:
                    continue
                try:
                    self.supplier.base.record(c, user, source["id"])
                    self.supplier.base.require_record_refs(c, user, source)
                except (AccessError, ConflictError, NotFoundError):
                    continue
                resources["sources"].append(pick(source, ("id", "title", "version", "status", "object_key")))
        if previous:
            for collection, field in (("suppliers", "supplier_ids"), ("purchases", "purchase_ids"),
                                      ("units", "unit_ids"), ("sources", "source_ids")):
                resources[collection] = [row for row in resources[collection]
                                         if row["id"] in previous["resource_bindings"][field]]
            resources["scopes"] = [row for row in resources["scopes"]
                                    if row["scope_key"] in previous["resource_bindings"]["scope_keys"]]
        definitions = []
        from hive.enterprise.processes import ProcessService

        for definition in ProcessService(self.store, None).definitions(user):
            with self.store._read_snapshot() as c:
                try:
                    reviewed = self.delegations._review(c, user, definition["id"], "team")
                except (AccessError, ConflictError, NotFoundError):
                    continue
            definitions.append({**pick(definition, ("id", "name", "version", "object_key")),
                                "reviewer_user_ids": reviewed["reviewer_user_ids"]})
        final_status = self.status(user, task_id)
        final_grant = self.store.get("grants", task["grant_id"], user)
        final_active = not final_grant.get("revoked") and (final_grant.get("expires_at") is None
                        or final_grant["expires_at"] > time.time())
        previous_signature = (previous["id"], previous["version"]) if previous else None
        final_delegation = final_status.get("delegation")
        final_signature = (final_delegation["id"], final_delegation["version"]) if final_delegation else None
        if not final_active or not final_status["can_read"] or previous_signature != final_signature:
            return {"task": final_status, "grant_active": final_active, "tools": [], "operations": [],
                    "resources": {}, "review_definitions": [], "message": "权限或委托已变化，请核对后重新选择。"}
        return {"task": final_status, "grant_active": True,
                "tools": [{"name": name, "title": TITLES[name], "summary": SUMMARIES[name]} for name in allowed],
                "operations": previous["supplier_operations"] if previous else list(OPERATION_SOURCE), "resources": resources,
                "review_definitions": definitions}

    def create(self, user, body):
        require_user_control()
        with delegation_control_scope(self.store, user, root_task_id=body.root_task_id):
            saved = self.delegations.create(user, body)
        return self.status(user, saved["root_task_id"])

    def narrow(self, user, identifier, body):
        require_user_control()
        with delegation_control_scope(self.store, user, delegation_id=identifier):
            saved = self.delegations.narrow(user, identifier, body)
        return self.status(user, saved["root_task_id"])

    def revoke(self, user, identifier, body):
        require_user_control()
        with delegation_control_scope(self.store, user, delegation_id=identifier):
            saved = self.delegations.revoke(user, identifier, body.version, body.reason)
        return self.status(user, saved["root_task_id"])


def install_tool_bridge_routes(app, store, principal, runtime=None):
    service = EnterpriseToolControl(store, runtime)

    @app.get(PREFIX + "/tasks")
    def tasks(user=Depends(principal)):
        return service.tasks(user)

    @app.post(PREFIX + "/tasks")
    def create_task(body: BusinessTaskCreate, user=Depends(principal)):
        return service.create_task(user, body)

    @app.get(PREFIX + "/tasks/{task_id}/control")
    def status(task_id: str, user=Depends(principal)):
        return service.status(user, task_id)

    @app.post(PREFIX + "/tasks/{task_id}/actions")
    def control_task(task_id: str, body: BusinessTaskControl, user=Depends(principal)):
        return service.control_task(user, task_id, body)

    @app.get(PREFIX + "/tasks/{task_id}/options")
    def options(task_id: str, user=Depends(principal)):
        return service.options(user, task_id)

    @app.post(PREFIX + "/delegations")
    def create(body: DelegationCreate, user=Depends(principal)):
        return service.create(user, body)

    @app.patch(PREFIX + "/delegations/{identifier}")
    def narrow(identifier: str, body: DelegationNarrow, user=Depends(principal)):
        return service.narrow(user, identifier, body)

    @app.post(PREFIX + "/delegations/{identifier}/revoke")
    def revoke(identifier: str, body: DelegationRevoke, user=Depends(principal)):
        return service.revoke(user, identifier, body)

    return service
