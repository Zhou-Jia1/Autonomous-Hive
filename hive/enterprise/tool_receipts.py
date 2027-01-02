"""Rehydrate protected references under current authority, never archive data."""
import hashlib
import json
from typing import Literal

from pydantic import Field

from hive.enterprise.materials import RecordMaterials
from hive.enterprise.processes import ProcessService
from hive.enterprise.records import stable_id
from hive.enterprise.supplier_governance import SupplierGovernanceService
from hive.enterprise.tool_adapters import RESULT_REFS
from hive.enterprise.tool_delegations import EnterpriseDelegationService
from hive.enterprise.tool_intents import INTENTS, EnterpriseToolIntents
from hive.enterprise.tool_material_text import material_text
from hive.enterprise.tool_models import TOOL_INPUTS, StrictContract
from hive.enterprise.tool_projections import EnterpriseToolProjection
from hive.enterprise.tool_read_access import require_task_read
from hive.identity import active_principal
from hive.store import AccessError, ConflictError, NotFoundError


def _selected(row, names):
    return {name: row[name] for name in names if name in row}


class ReceiptProjectionView(StrictContract):
    id: str
    view: Literal["json", "text", "links", "metadata"] = "json"
    offset: int = Field(default=0, ge=0)
    limit: int = Field(default=2000, ge=1, le=20000)
    terms: list[str] | None = Field(default=None, max_length=10)


class EnterpriseReceiptResolver:
    def __init__(self, store):
        self.store = store
        self.materials = RecordMaterials(store)
        self.supplier = SupplierGovernanceService(store, self.materials)
        self.processes = ProcessService(store, None)
        self.intents = EnterpriseToolIntents(store)
        self.projections = EnterpriseToolProjection(store, self.supplier)

    def _authorized(self, user, task, reference_id):
        with self.store._read_snapshot() as c:
            user = active_principal(self.store, c, user)
            snapshot = require_task_read(self.store, c, user, task["id"])
            if snapshot is None:
                raise AccessError("此任务没有受保护的企业业务绑定。")
            reference = self.store._get(c, RESULT_REFS, reference_id, user)
            delegation = snapshot["delegation"]
            if (reference.get("protocol") != "enterprise_tool_result_ref_v1"
                    or reference["owner_id"] != user.user_id or reference["scope"] != "private"
                    or reference.get("root_task_id") != snapshot["root_task_id"]
                    or reference["task_id"] != snapshot["root_task_id"]
                    or reference.get("delegation_id") != snapshot["delegation_id"]
                    or reference.get("owner_identity_version") != user.identity_version
                    or reference.get("tool_name") not in TOOL_INPUTS
                    or reference["tool_name"] not in delegation["tool_names"]):
                raise AccessError("此业务回执当前不可读取。")
            service = EnterpriseDelegationService(self.store,
                derived_source_validator=self.intents.validate_derived_source)
            service._grant(c, user, snapshot["root"], [reference["tool_name"]])
            operation = reference.get("supplier_operation")
            if operation is not None and operation not in delegation["supplier_operations"]:
                raise AccessError("此治理操作已经不在当前委托中。")
            resources = reference.get("resources", {})
            if set(resources) - {"supplier_ids", "purchase_ids", "scope_keys", "source_ids", "unit_ids"}:
                raise AccessError("业务回执的资源契约不完整。")
            for field in ("supplier_ids", "purchase_ids", "scope_keys", "unit_ids"):
                if set(resources.get(field, [])) - set(delegation["resource_bindings"][field]):
                    raise AccessError("回执资料已超出当前委托。")
            for source_id in resources.get("source_ids", []):
                if source_id not in delegation["resource_bindings"]["source_ids"]:
                    service._derived_source(c, user, delegation, source_id)
            if resources.get("unit_ids") and operation not in delegation["resource_bindings"]["unit_root_operations"]:
                raise AccessError("单位根操作已经不在当前委托中。")
            return user, snapshot, reference


    @staticmethod
    def _review(value):
        return _selected(value, ("id", "version", "status", "record_id", "record_version",
                                 "snapshot_version", "current_node", "assignee_ids", "error"))



    def _material(self, user, selector):
        material, path = self.materials.download(user, selector["material_id"])
        result = _selected(material, ("id", "record_id", "name", "bytes", "sha256", "content_type"))
        if selector.get("view", "metadata") == "metadata":
            return result
        # Hash and read the same opened bytes; no ordinary task-file copy.
        with path.open("rb") as stream:
            raw = stream.read(min(material["bytes"], 100_000_000) + 1)
        if len(raw) != material["bytes"] or hashlib.sha256(raw).hexdigest() != material["sha256"]:
            raise ConflictError("实际原件已变化，请重新核验。")
        extracted = material_text(self.store, material, raw)
        text = extracted.pop("text")
        if extracted.get("requires_ocr"):
            return {**result, **extracted, "text_available": False}
        offset, limit = selector.get("offset", 0), selector.get("limit", 2000)
        page = text[offset:offset + limit]
        return {**result, **extracted, "text_available": True, "content": page, "offset": offset,
                "next_offset": min(offset + len(page), len(text)), "total_characters": len(text)}

    def _intent(self, user, reference, snapshot):
        with self.store._read_snapshot() as c:
            intent = self.store._get(c, INTENTS, reference["intent_id"], user)
            if (intent["delegation_id"] != reference["delegation_id"]
                    or intent["root_task_id"] != reference["root_task_id"]
                    or intent["owner_identity_version"] != user.identity_version):
                raise AccessError("原意图不属于此回执。")
        if intent["action"] in {"source.create", "source.apply"}:
            recovered = self.supplier.command_status(user, intent["anchor_id"], intent["domain_action"], intent["domain_key"])
            if not recovered.get("found", True):
                return {"found": False, "status": "unknown" if intent["status"] == "unknown" else "not_dispatched"}
            outcome = intent.get("outcome")
            if (not intent.get("committed") or not outcome
                    or recovered["record"]["id"] != outcome["source_id"]
                    or recovered["result"]["id"] != outcome["result_id"]):
                raise ConflictError("原意图与正式结果不一致。")
            return {"found": True, "status": "committed",
                    "source": self.projections.source(user, recovered["record"]["id"], snapshot),
                    "result_kind": recovered["result_kind"], "result_id": recovered["result"]["id"]}
        if intent["action"] == "materials.attach":
            recovered = self.materials.upload_status(user, intent["anchor_id"], intent["domain_key"])
            if recovered.get("found") and (not intent.get("committed")
                    or recovered["material"]["id"] != intent["outcome"]["result_id"]):
                raise ConflictError("原材料意图与实际原件不一致。")
            return {**recovered, "status": "committed" if recovered.get("found")
                    else "unknown" if intent["status"] == "unknown" else "not_dispatched"}
        if intent["action"] == "review.submit":
            if not intent.get("committed") or not intent.get("outcome"):
                return {"found": False, "status": "unknown" if intent["status"] == "unknown" else "not_dispatched"}
            process = self.processes.get(user, intent["outcome"]["result_id"])
            if (process.get("record_id") != intent["anchor_id"]
                    or process.get("snapshot_version") != intent["dto"]["source_version"]
                    or process.get("definition_id") != intent["request"]["definition_id"]
                    or process.get("execution_origin") != intent["origin"]):
                raise ConflictError("原审批意图与实际固定流程不一致。")
            status = {"completed": "committed", "rejected": "rejected", "cancelled": "needs_revision"}.get(
                process["status"], "waiting_review")
            return {**self._review(process), "found": True, "process_status": process["status"], "status": status}
        raise AccessError("此回执没有正式读取适配器。")

    def _project(self, user, reference, snapshot):
        name, selector = reference["tool_name"], reference["selector"]
        if reference.get("intent_id"):
            return self._intent(user, reference, snapshot)
        if name in {"enterprise.supplier.command.status", "enterprise.materials.status", "enterprise.review.status"}:
            return {"found": False, "status": "not_dispatched"}
        if name == "enterprise.supplier.options":
            return self.projections.options(user, selector, snapshot)
        if name == "enterprise.supplier.summary":
            return self.projections.summary(user, selector["supplier_id"], snapshot)
        if name == "enterprise.supplier.eligibility":
            return self.projections.eligibility(user, selector, snapshot)
        if name == "enterprise.supplier.source.read":
            return self.projections.source(user, selector["source_id"], snapshot)
        if name == "enterprise.supplier.source.preview":
            request = {**selector["request"], "scope": snapshot["delegation"]["source_scope"],
                       "idempotency_key": "enterprise-readonly-preview", "extra_values": {}}
            value = self.supplier.preview(user, request)
            return {"preview_valid": True, "operation": value["operation"],
                    "data": value["request"]["data"], "reason": value["request"]["reason"]}
        if name == "enterprise.materials.list":
            return {"materials": self.materials.list(user, selector["record_id"])}
        if name == "enterprise.materials.read":
            return self._material(user, selector)
        if name == "enterprise.review.read":
            return self._review(self.processes.get(user, selector["process_id"]))
        raise AccessError("此回执没有正式读取适配器。")

    def resolve(self, user, task, reference):
        if (not isinstance(reference, dict) or reference.get("protocol") != "enterprise_receipt_v1"
                or reference.get("protected") is not True or reference.get("adapter") != "supplier_governance_v1"
                or not isinstance(reference.get("reference_id"), str)):
            raise AccessError("企业回执协议不可用。")
        user, before, stored = self._authorized(user, task, reference["reference_id"])
        with self.store.actor_scope(user):
            projection = self._project(user, stored, before)
        if reference.get("projection_view") is not None:
            from hive.evidence import project, text_page

            view = ReceiptProjectionView.model_validate(reference["projection_view"])
            content, matches = project(projection, view.view, view.terms)
            projection = text_page(content, view.offset, view.limit, id=view.id, source_id=view.id,
                view=view.view, matches=matches[:8], matching_lines=len(matches))
        _, after, current = self._authorized(user, task, reference["reference_id"])
        if (before["delegation"]["authority_epoch"] != after["delegation"]["authority_epoch"]
                or stable_id(stored) != stable_id(current)):
            raise AccessError("读取期间企业委托已经变化。")
        return projection

    def safe_receipt(self, user, task, receipt):
        try:
            projection = self.resolve(user, task, receipt["enterprise_reference"])
        except (AccessError, NotFoundError, ConflictError):
            return {**receipt, "summary": "此业务资料当前不可读取，请核对当前权限；原执行结果保持。",
                    "protected_access": "unavailable"}
        except Exception:  # noqa: BLE001 - a parser failure cannot change the committed outcome
            # Extraction failure cannot rewrite an already committed business
            # outcome or expose parser errors containing original contents.
            return {**receipt, "summary": "正式执行结果已保留，当前读取暂不可用，请核对原意图状态。",
                    "protected_access": "projection_error"}
        return {**receipt, "summary": json.dumps(projection, ensure_ascii=False, default=str),
                "protected_access": "current_authorized_projection"}
