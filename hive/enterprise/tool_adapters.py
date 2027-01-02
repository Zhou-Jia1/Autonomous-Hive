"""Fixed supplier tool dispatch. Return protected references, never raw results."""

from hive.enterprise.materials import RecordMaterials
from hive.enterprise.processes import PROCESSES, ProcessService
from hive.enterprise.records import lock_key, stable_id
from hive.enterprise.revenue_base import ReadProjection
from hive.enterprise.supplier_governance import SupplierGovernanceService
from hive.enterprise.supplier_governance_contract import SOURCE_KEYS
from hive.enterprise.tool_intents import (
    EFFECTS_PROTOCOL,
    EnterpriseToolIntents,
    resources_from_refs,
    source_resources,
)
from hive.enterprise.tool_invocation import current_invocation, input_digest, invocation_scope, require_minted
from hive.enterprise.tool_materials import EnterpriseToolMaterials
from hive.enterprise.tool_models import TOOL_INPUTS
from hive.store import AccessError, ConflictError, NotFoundError, Principal

RESULT_REFS = "enterprise_tool_result_refs"
WRITE_TOOLS = {
    "enterprise.supplier.source.create": "source.create",
    "enterprise.supplier.source.apply": "source.apply",
    "enterprise.materials.attach": "materials.attach",
    "enterprise.review.submit": "review.submit",
}


class EnterpriseToolAdapters:
    def __init__(
        self,
        store,
        *,
        supplier=None,
        record_materials=None,
        processes=None,
        task_materials=None,
        workspace_resolver=None,
        spool_root=None,
    ):
        self.store = store
        self.supplier = supplier or SupplierGovernanceService(store)
        self.record_materials = record_materials or RecordMaterials(store)
        self.processes = processes or ProcessService(store, None)
        self.intents = EnterpriseToolIntents(store)
        self.materials = EnterpriseToolMaterials(
            store, task_materials=task_materials, workspace_resolver=workspace_resolver, spool_root=spool_root
        )

    def _admit(self, c, invocation, *, operation=None, **resources):
        return self.intents.delegations.admit(
            c, invocation, tool_name=invocation.tool_name, operation=operation, **resources
        )

    def _source(self, c, admitted, identifier):
        invocation = admitted["invocation"]
        source = self.supplier.base.record(c, admitted["user"], identifier)
        if source["object_key"] not in SOURCE_KEYS:
            raise AccessError("请选择已绑定的供应商治理来源。")
        operation = self.supplier.base.payload(source["object_key"], source["values"]["supplier_data"])[
            "data"
        ]["request"]["data"]["operation"]
        resources = source_resources(self.supplier.base, c, admitted["user"], source)
        resources["source_ids"] = [identifier]
        checked = self._admit(c, invocation, operation=operation, **resources)
        return source, operation, resources, checked

    def _prepared(self, c, invocation, body, admitted, key="bridge-preview-validation"):
        delegation = admitted["delegation"]
        request = {
            **body.request.model_dump(),
            "scope": delegation["source_scope"],
            "idempotency_key": key,
            "extra_values": {},
        }
        from hive.enterprise.supplier_governance_models import SupplierSourceCreate

        canonical = SupplierSourceCreate.model_validate(request)
        ready = self.supplier._prepare(c, admitted["user"], canonical)
        units = (
            [canonical.data.organization_unit_id]
            if canonical.data.operation in {"category_define", "scope_policy"}
            else []
        )
        resources = resources_from_refs(
            self.supplier.base, c, admitted["user"], ready["record_ids"], ready["fact_refs"], unit_ids=units
        )
        # All collision participants come from the formal identity handler.
        resources["supplier_ids"] = sorted(set(resources["supplier_ids"]) | ready["supplier_ids"])
        if canonical.anchor_id:
            anchor = self.supplier.base.record(c, admitted["user"], canonical.anchor_id)
            if anchor["object_key"] in SOURCE_KEYS:
                resources["source_ids"] = [anchor["id"]]
        self._admit(c, invocation, operation=canonical.data.operation, **resources)
        review = delegation.get("review_binding")
        if review is None:
            raise AccessError("治理提案需要本人预先固定的人工审批定义。")
        requested = getattr(canonical.data, "reviewer_user_ids", None)
        if requested is not None and set(requested) != set(review["reviewer_user_ids"]):
            raise AccessError("提案审核人必须与已委托的固定人工定义一致。")
        if (
            hasattr(canonical.data, "responsible_user_id")
            and canonical.data.responsible_user_id not in review["reviewer_user_ids"]
        ):
            raise AccessError("负责人员不在固定人工审核范围。")
        return canonical, resources

    def _reference(
        self, invocation, selector, *, resources=None, operation=None, status="available", intent=None
    ):
        """Protected store only; ordinary receipts hold this non-sensitive pointer."""
        identifier = stable_id(
            invocation.tenant_id,
            invocation.root_task_id,
            invocation.delegation_id,
            invocation.operation_id,
            "enterprise-result-ref-v1",
        )
        with self.store._transaction() as c:
            admitted = self._admit(c, invocation, operation=operation, **(resources or {}))
            user = admitted["user"]
            if intent and intent["action"] == "review.submit" and intent["committed"]:
                lock_key(self.store, c, intent["id"])
                current = self.intents.get(c, user, intent["id"])
                actual = self.store._get(ReadProjection(c), PROCESSES, current["outcome"]["result_id"], user)
                if (
                    actual["record_id"] != current["outcome"]["source_id"]
                    or actual.get("execution_origin") != current["origin"]
                ):
                    raise ConflictError("人工流程与原提交意图不一致。")
                status = {
                    "rejected": "rejected",
                    "cancelled": "needs_revision",
                    "completed": "committed",
                }.get(actual["status"], "waiting_review")
                if current["status"] != status:
                    self.store._update(c, current, user, {"status": status}, current["version"])
            value = {
                "protocol": "enterprise_tool_result_ref_v1",
                "tool_name": invocation.tool_name,
                "root_task_id": invocation.root_task_id,
                "delegation_id": invocation.delegation_id,
                "owner_identity_version": invocation.identity_version,
                "selector": selector,
                "resources": resources or {},
                "supplier_operation": operation,
                "intent_id": intent["id"] if intent else None,
                "status": status,
                "origin": invocation.provenance(),
            }
            old = (
                ReadProjection(c)
                .execute(
                    "SELECT id FROM documents WHERE kind=? AND id=? AND tenant_id=?",
                    (RESULT_REFS, identifier, user.tenant_id),
                )
                .fetchone()
            )
            if old:
                row = self.store._get(ReadProjection(c), RESULT_REFS, identifier, user)
                if stable_id(row["selector"]) != stable_id(selector):
                    raise ConflictError("同一工具操作已有不同结果引用。")
            else:
                self.store._create(
                    c, RESULT_REFS, value, user, "private", invocation.root_task_id, identifier
                )
        return {
            "protocol": "enterprise_receipt_v1",
            "adapter": "supplier_governance_v1",
            "reference_id": identifier,
            "status": status,
            "protected": True,
        }

    def execute(self, invocation, arguments):
        require_minted(invocation, self.store)
        if (
            invocation.tool_name not in TOOL_INPUTS
            or input_digest(invocation.tool_name, arguments) != invocation.input_digest
        ):
            raise AccessError("工具参数与真实决策的原输入不一致。")
        body = TOOL_INPUTS[invocation.tool_name].model_validate(arguments)
        user = Principal(
            invocation.effective_user_id,
            invocation.tenant_id,
            "",
            "",
            identity_version=invocation.identity_version,
        )
        with self.store.actor_scope(user), invocation_scope(invocation):
            if invocation.tool_name in WRITE_TOOLS:
                return self._write(invocation, body)
            return self._read(invocation, body)

    def _read(self, invocation, body):
        name = invocation.tool_name
        resources = {}
        operation = None
        selector = body.model_dump()
        intent = None
        canonical = None
        with self.store._transaction() as c:
            admitted = self._admit(c, invocation)
            admitted["invocation"] = invocation
            user = admitted["user"]
            if name in {"enterprise.supplier.options", "enterprise.supplier.summary"}:
                if body.supplier_id:
                    resources = {"supplier_ids": [body.supplier_id]}
                self._admit(c, invocation, **resources)
            elif name == "enterprise.supplier.eligibility":
                resources = {"supplier_ids": [body.supplier_id], "purchase_ids": [body.purchase_id]}
                self._admit(c, invocation, **resources)
            elif name == "enterprise.supplier.source.read":
                _, operation, resources, _ = self._source(c, admitted, body.source_id)
            elif name == "enterprise.supplier.source.preview":
                canonical, resources = self._prepared(c, invocation, body, admitted)
                operation = canonical.data.operation
            elif name in {
                "enterprise.supplier.command.status",
                "enterprise.materials.status",
                "enterprise.review.status",
            }:
                if name == "enterprise.supplier.command.status" and body.action not in {"create", "apply"}:
                    raise ValueError("供应商命令状态只接受create/apply；材料与审批使用各自状态工具。")
                action = (
                    {
                        "create": "source.create",
                        "apply": "source.apply",
                        "attach": "materials.attach",
                        "submit": "review.submit",
                    }[body.action]
                    if name == "enterprise.supplier.command.status"
                    else ("materials.attach" if name == "enterprise.materials.status" else "review.submit")
                )
                intent = self.intents.find(c, user, invocation, action, body.intent_id)
                if (
                    intent is not None
                    and name == "enterprise.materials.status"
                    and body.source_id != intent["anchor_id"]
                ):
                    raise AccessError("原材料意图不属于所选来源。")
                if intent is not None:
                    operation = intent["supplier_operation"]
                    resources = intent["resources"]
                    self._admit(c, invocation, operation=operation, **resources)
            elif name == "enterprise.materials.list":
                _, operation, resources, _ = self._source(c, admitted, body.record_id)
            elif name == "enterprise.materials.read":
                material = self.record_materials.get_locked(c, user, body.material_id)
                _, operation, resources, _ = self._source(c, admitted, material["record_id"])
                # Verify original bytes but never copy them into task workspace.
                selector = {**selector, "source_id": material["record_id"]}
            elif name == "enterprise.review.read":
                process = self.store._get(ReadProjection(c), PROCESSES, body.process_id, user)
                _, operation, resources, _ = self._source(c, admitted, process["record_id"])
            else:
                raise AccessError("此工具未接入正式适配器。")
        # Public domain methods own their transactions. Never nest one write
        # transaction inside another connection (SQLite BEGIN IMMEDIATE).
        if name == "enterprise.supplier.options":
            self.supplier.options(user, body.supplier_id)
        elif name == "enterprise.supplier.summary":
            self.supplier.summary(user, body.supplier_id)
        elif name == "enterprise.supplier.eligibility":
            self.supplier.eligibility_service.eligibility(
                user, body.supplier_id, [body.purchase_id], body.operation
            )
        elif name == "enterprise.supplier.source.read":
            self.supplier.source(user, body.source_id)
        elif name == "enterprise.supplier.source.preview":
            self.supplier.preview(user, canonical)
        elif name == "enterprise.materials.list":
            self.record_materials.list(user, body.record_id)
        elif name == "enterprise.materials.read":
            self.record_materials.verify(user, body.material_id)
        elif name == "enterprise.review.read":
            self.processes.get(user, body.process_id)
        else:
            recovered = self._recover(user, intent) if intent else None
            return self._reference(
                invocation,
                selector,
                resources=resources,
                operation=operation,
                status=self._status(intent, recovered) if intent else "not_dispatched",
                intent=intent,
            )
        return self._reference(invocation, selector, resources=resources, operation=operation)

    @staticmethod
    def _status(intent, recovered):
        if not recovered:
            return "unknown" if intent["status"] == "unknown" else "not_dispatched"
        if intent["action"] == "review.submit":
            return {"rejected": "rejected", "cancelled": "needs_revision", "completed": "committed"}.get(
                recovered.get("status"), "waiting_review"
            )
        return "committed"

    def _recover(self, user, intent):
        with self.intents.effect_scope(current_invocation(), intent, read_only=True):
            return self._recover_active(user, intent)

    def _recover_active(self, user, intent):
        action = intent["action"]
        if action in {"source.create", "source.apply"}:
            value = self.supplier.command_status(
                user, intent["anchor_id"], intent["domain_action"], intent["domain_key"]
            )
            if not value.get("found", True):
                return None
            if not intent.get("committed") or not intent.get("outcome"):
                raise ConflictError("正式命令缺少同事务桥接结果，请保留原意图。")
            if (
                value["record"]["id"] != intent["outcome"]["source_id"]
                or value["result"]["id"] != intent["outcome"]["result_id"]
            ):
                raise ConflictError("正式命令与原意图结果不一致。")
            if action == "source.create":
                with self.store._transaction() as c:
                    resources = {
                        **intent["resources"],
                        "source_ids": sorted(
                            {*intent["resources"].get("source_ids", []), value["record"]["id"]}
                        ),
                    }
                    self._admit(c, current_invocation(), operation=intent["supplier_operation"], **resources)
            return value
        if action == "materials.attach":
            value = self.record_materials.upload_status(user, intent["anchor_id"], intent["domain_key"])
            if not value["found"]:
                return None
            if not intent.get("committed") or value["material"]["id"] != intent["outcome"]["result_id"]:
                raise ConflictError("正式材料缺少同事务原意图。")
            return value
        if not intent.get("committed"):
            return None
        return self.processes.get(user, intent["outcome"]["result_id"])

    def _write(self, invocation, body):
        action = WRITE_TOOLS[invocation.tool_name]
        service = {
            "source.create": self.supplier,
            "source.apply": self.supplier,
            "materials.attach": self.record_materials,
            "review.submit": self.processes,
        }[action]
        if getattr(service, "bridge_effects_protocol", None) != EFFECTS_PROTOCOL:
            raise AccessError("实际领域事务尚未接通企业工具桥，已拒绝副作用。")
        dto = body.model_dump(exclude={"intent_id"})
        with self.store._transaction() as c:
            admitted = self._admit(c, invocation)
            admitted["invocation"] = invocation
            user = admitted["user"]
            old = self.intents.find(c, user, invocation, action, body.intent_id)
            if old:
                self.intents._check_owner(old, invocation)
                if old["dto_digest"] != stable_id(dto):
                    raise ConflictError("原意图已用于不同内容、材料或业务版本。")
                self._admit(c, invocation, operation=old["supplier_operation"], **old["resources"])
        if old:
            recovered = self._recover(user, old)
            if recovered:
                return self._reference(
                    invocation,
                    {"intent_id": old["id"]},
                    resources=old["resources"],
                    operation=old["supplier_operation"],
                    status=self._status(old, recovered),
                    intent=old,
                )
            if old["committed"]:
                raise ConflictError("原已提交意图缺少正式领域回执。")
            # Preserve the original request and let domain replay run before
            # today's business validation, with the very same domain key.
            operation = old["supplier_operation"]
            resources = old["resources"]
            request = old["request"]
            anchor = old["anchor_id"]
        else:
            with self.store._transaction() as c:
                admitted = self._admit(c, invocation)
                admitted["invocation"] = invocation
                user = admitted["user"]
                if action == "source.create":
                    canonical, resources = self._prepared(c, invocation, body, admitted)
                    operation = canonical.data.operation
                    request = canonical.model_dump(exclude={"idempotency_key"})
                    anchor = canonical.anchor_id
                else:
                    source, operation, resources, admitted = self._source(c, admitted, body.source_id)
                    if source["scope"] != admitted["delegation"]["source_scope"]:
                        raise AccessError("实际来源范围与固定委托不一致。")
                    anchor = source["id"]
                    if action == "source.apply":
                        request = {"version": body.source_version, "material_id": body.material_id}
                    elif action == "review.submit":
                        review = admitted["delegation"].get("review_binding")
                        if review is None:
                            raise AccessError("提交需要固定纯人工审批定义。")
                        if source["version"] != body.source_version:
                            raise ConflictError("来源版本已变化，须保留原意图。")
                        if not self.record_materials.list(user, source["id"]):
                            raise ConflictError("请先关联实际非空原件。")
                        request = {"definition_id": review["id"], "record_id": source["id"]}
                    else:
                        request = {
                            "record_id": source["id"],
                            "version": body.source_version,
                            "name": body.origin.display_name,
                            "metadata": {
                                "sha256": body.origin.expected_sha256,
                                "bytes": body.origin.expected_bytes,
                            },
                            "material_origin": body.origin.model_dump(),
                        }
        intent = old or self.intents.prepare(
            invocation,
            action,
            body.intent_id,
            dto,
            request,
            operation=operation,
            resources=resources,
            anchor=anchor,
        )
        try:
            with self.intents.effect_scope(invocation, intent) as effect:
                if action == "source.create":
                    self.supplier.create(user, intent["request"])
                elif action == "source.apply":
                    self.supplier.apply(user, body.source_id, intent["request"])
                elif action == "review.submit":
                    self.processes.start(user, intent["request"])
                else:
                    with (
                        self.materials.spool(
                            user, admitted["task"], invocation.root_task_id, body.origin
                        ) as spool,
                        spool.path.open("rb") as stream,
                    ):
                        self.record_materials.upload(
                            user,
                            body.source_id,
                            body.source_version,
                            intent["domain_key"],
                            spool.name,
                            stream,
                        )
                if not effect.committed:
                    raise ConflictError("领域服务未完成同事务意图确认，不能宣称成功。")
            with self.store._transaction() as c:
                current = self.intents.get(c, user, intent["id"])
            recovered = self._recover(user, current)
            return self._reference(
                invocation,
                {"intent_id": intent["id"]},
                resources=resources,
                operation=operation,
                status=self._status(current, recovered),
                intent=current,
            )
        except BaseException as error:
            # Do not serialize domain exception text into ordinary task artifacts.
            state = (
                "needs_revision"
                if isinstance(error, ConflictError)
                else "not_dispatched"
                if isinstance(error, (AccessError, ValueError))
                else "unknown"
            )
            try:
                with self.store._transaction() as c:
                    self._admit(c, invocation, operation=operation, **resources)
                    current = self.intents.get(c, user, intent["id"])
                    if not current["committed"]:
                        self.store._update(c, current, user, {"status": state}, current["version"])
            except (AccessError, ConflictError, NotFoundError):
                pass
            raise
