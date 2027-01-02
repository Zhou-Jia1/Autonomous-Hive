"""Server-only factual recovery for already registered enterprise operations.

No business method is dispatched here. Raw reads establish immutable historical
facts after permission loss; only pointer metadata may leave this module. A new
result reference additionally requires the actual current task/tool/resource
read authority. This module is deliberately absent from the model tool registry.
"""
import hashlib
from dataclasses import dataclass

from hive.enterprise.records import HISTORY, RECORDS, lock_key, stable_id
from hive.enterprise.revenue_base import ReadProjection
from hive.enterprise.supplier_governance_base import SupplierGovernanceBase
from hive.enterprise.supplier_governance_contract import APPLY_ACTION, COMMANDS, CREATE_ACTION, FACT_KINDS
from hive.enterprise.tool_adapters import RESULT_REFS, WRITE_TOOLS
from hive.enterprise.tool_delegations import DELEGATIONS, RESOURCE_BINDINGS, EnterpriseDelegationService
from hive.enterprise.tool_delegations import PROTOCOL as DELEGATION_PROTOCOL
from hive.enterprise.tool_intents import INTENTS, PROTOCOL, EnterpriseToolIntents
from hive.enterprise.tool_invocation import input_digest
from hive.enterprise.tool_models import TOOL_INPUTS, DerivedResourceBinding
from hive.enterprise.tool_read_access import (
    MARKER,
    POINTER,
    ROOT_FIELD,
    authority_admission_guard,
    require_task_read,
)
from hive.identity import active_principal
from hive.store import AccessError, ConflictError, NotFoundError

INVOCATION = "enterprise_invocation"
IDENTITY = ("id","tenant_id","owner_id","scope","task_id","name","operation_key","arguments",
            "input_digest","decision_id","grant_version","grant_id","lease_epoch","task_goal_version",
            "policy_version","owner_identity_version","step")


@dataclass(frozen=True)
class OutcomeFacts:
    state: str = "unknown"
    reference: dict | None = None


def _domain_request(name,body,delegation,key):
    if name == "enterprise.supplier.source.create":
        from hive.enterprise.supplier_governance_models import SupplierSourceCreate
        return SupplierSourceCreate.model_validate({**body.request.model_dump(),"scope":delegation["source_scope"],
            "idempotency_key":key,"extra_values":{}}).model_dump()
    if name == "enterprise.supplier.source.apply":
        return {"version":body.source_version,"material_id":body.material_id,"idempotency_key":key}
    if name == "enterprise.review.submit":
        return {"definition_id":delegation["review_binding"]["id"],"record_id":body.source_id,"idempotency_key":key}
    return {"record_id":body.source_id,"version":body.source_version,"name":body.origin.display_name,
            "metadata":{"sha256":body.origin.expected_sha256,"bytes":body.origin.expected_bytes},
            "material_origin":body.origin.model_dump(),"idempotency_key":key}


def _raw(store,c,kind,identifier,tenant):
    row = ReadProjection(c).execute("SELECT * FROM documents WHERE kind=? AND id=? AND tenant_id=?",
                                   (kind,identifier,tenant)).fetchone()
    if row is None:raise AccessError("原操作事实依据不完整。")
    return store._document(row)


def _scope(store,c,operation):
    tenant, owner = operation["tenant_id"], operation["owner_id"]
    task = _raw(store,c,"tasks",operation["task_id"],tenant)
    root_id, delegation_id = task.get(ROOT_FIELD),task.get(POINTER)
    root = _raw(store,c,"tasks",root_id,tenant)
    delegation = _raw(store,c,DELEGATIONS,delegation_id,tenant)
    pending, seen = task, set()
    while True:
        if (pending["id"] in seen or pending["owner_id"] != owner or pending["scope"] != "private"
                or pending.get(ROOT_FIELD) != root_id or pending.get(POINTER) != delegation_id
                or pending.get(MARKER) != "enterprise_task_protection_v1"):
            raise AccessError("原操作任务来源不一致。")
        seen.add(pending["id"])
        if not pending.get("parent_id"):break
        pending = _raw(store,c,"tasks",pending["parent_id"],tenant)
    if (pending["id"] != root_id or root.get("parent_id") or operation["scope"] != "private"
            or any(operation.get(k) != task.get(k) for k in (MARKER,POINTER,ROOT_FIELD))
            or delegation.get("protocol") != DELEGATION_PROTOCOL
            or delegation["owner_id"] != owner or delegation["scope"] != "private"
            or delegation.get("root_task_id") != root_id or delegation["task_id"] != root_id
            or delegation.get("owner_identity_version") != operation.get("owner_identity_version")):
        raise AccessError("原操作本人和委托不一致。")
    return {"root":root,"task":task,"delegation":delegation}


def _origin(store,c,operation,scope,origin):
    if not isinstance(origin,dict):raise AccessError("原操作缺少服务器调用来源。")
    expected = {"protocol":"enterprise_invocation_v1","actor_kind":"agent",
        "tenant_id":operation["tenant_id"],"effective_user_id":operation["owner_id"],
        "identity_version":operation["owner_identity_version"],"task_id":operation["task_id"],
        "root_task_id":scope["root"]["id"],"delegation_id":scope["delegation"]["id"],
        "operation_id":operation["id"],"operation_key":operation["operation_key"],
        "tool_name":operation["name"],"input_digest":operation["input_digest"],
        "grant_id":operation["grant_id"],"admitted_grant_version":operation["grant_version"],
        "lease_epoch":operation["lease_epoch"],"task_goal_version":operation["task_goal_version"],
        "task_policy_version":operation["policy_version"],"decision_id":operation["decision_id"]}
    if (any(origin.get(k) != v for k,v in expected.items())
            or input_digest(operation["name"],operation["arguments"]) != operation["input_digest"]
            or type(origin.get("delegation_epoch")) is not int or origin["delegation_epoch"] < 1
            or origin["delegation_epoch"] > scope["delegation"]["authority_epoch"]
            or type(origin.get("root_lease_epoch")) is not int
            or type(origin.get("root_policy_version")) is not int):
        raise AccessError("原操作服务器来源不一致。")
    kind = {"decision":"decisions","contribution":"contributions"}.get(origin.get("decision_kind"))
    if kind is None:raise AccessError("原操作决策类型无效。")
    decision = _raw(store,c,kind,operation["decision_id"],operation["tenant_id"])
    value = decision.get("decision" if kind == "decisions" else "contribution")
    if (decision["owner_id"] != operation["owner_id"] or decision["scope"] != "private"
            or any(decision.get(k) != scope["task"].get(k) for k in (MARKER,POINTER,ROOT_FIELD))
            or decision["task_id"] != operation["task_id"]
            or decision.get("goal_version",1) != operation["task_goal_version"]
            or decision.get("policy_version",1) != operation["policy_version"]
            or type(origin.get("decision_version")) is not int
            or not 1 <= origin["decision_version"] <= decision["version"]
            or not isinstance(value,dict) or value.get("action") != "tool"
            or value.get("tool") != operation["name"] or value.get("arguments") != operation["arguments"]
            or (kind == "decisions" and decision.get("step") != operation.get("step"))
            or (kind == "contributions" and decision.get("agent_id") != origin.get("agent_id"))):
        raise AccessError("原操作与持久决策不一致。")
    if scope["task"]["id"] == scope["root"]["id"] and origin["root_lease_epoch"] != operation["lease_epoch"]:
        raise AccessError("原操作主任务代际不一致。")


def _command(store,c,operation,intent,action):
    tenant = operation["tenant_id"]
    identifier = stable_id(tenant,"supplier-governance-command",action,intent["domain_key"])
    command = _raw(store,c,COMMANDS,identifier,tenant)
    outcome = intent["outcome"]
    fingerprint = intent["request_digest"] if action == CREATE_ACTION else stable_id(intent["anchor_id"],intent["request"])
    if (command.get("action") != action or command.get("command_id") != identifier
            or command.get("fingerprint") != fingerprint or command.get("source_id") != outcome["source_id"]
            or command.get("result_kind") != outcome["result_kind"] or command.get("result_id") != outcome["result_id"]):
        raise AccessError("原意图缺少正式命令回执。")
    return command


def _domain(store,c,operation,intent,scope):
    tenant = operation["tenant_id"]
    outcome,origin,request = intent["outcome"],intent["origin"],intent["request"]
    source = _raw(store,c,RECORDS,outcome["source_id"],tenant)
    actual = _raw(store,c,outcome["result_kind"],outcome["result_id"],tenant)
    if source["owner_id"] != operation["owner_id"] or source["scope"] != scope["delegation"]["source_scope"]:
        raise AccessError("原意图来源本人不一致。")
    if intent["action"] == "source.create":
        command = _command(store,c,operation,intent,CREATE_ACTION)
        if (outcome["result_kind"] != RECORDS or outcome["result_id"] != source["id"] or not command.get("generated")
                or source.get("execution_origin") != origin or source["values"].get("request_digest") != intent["request_digest"]):
            raise AccessError("原创建意图缺少一致的正式来源。")
        payload = SupplierGovernanceBase(store).payload(source["object_key"],source["values"]["supplier_data"])
        histories = [store._document(r) for r in ReadProjection(c).execute("SELECT * FROM documents WHERE kind=? AND tenant_id=? AND "
            +store._json_text_field("record_id")+"=?",(HISTORY,tenant,source["id"]))]
        first = [r for r in histories if r.get("record_version") == 1]
        marker = {"protocol":"enterprise_tool_source_v1","origin_digest":stable_id(origin)}
        if (len(first) != 1 or first[0].get("execution_origin") != origin
                or first[0].get("bridge_origin_required") != marker or source.get("bridge_origin_required") != marker
                or payload["data"]["request"] != request or first[0]["values"].get("request_digest") != intent["request_digest"]
                or command.get("source_revision_id") != first[0]["id"]
                or command.get("source_values_digest") != stable_id(first[0]["values"])):
            raise AccessError("原创建来源缺少首次正式记录。")
        binding_id = stable_id(tenant,scope["root"]["id"],scope["delegation"]["id"],"supplier_source",source["id"])
        raw = _raw(store,c,RESOURCE_BINDINGS,binding_id,tenant)
        binding = DerivedResourceBinding.model_validate({k:raw[k] for k in DerivedResourceBinding.model_fields})
        if (binding.intent_id != intent["id"] or binding.origin_operation_id != origin["operation_id"]
                or binding.request_digest != intent["request_digest"] or binding.resource_id != source["id"]
                or binding.owner_user_id != operation["owner_id"] or binding.owner_identity_version != operation["owner_identity_version"]
                or binding.tenant_id != tenant or binding.root_task_id != scope["root"]["id"]
                or binding.delegation_id != scope["delegation"]["id"] or binding.source_scope != source["scope"]
                or binding.supplier_operation != intent["supplier_operation"]):
            raise AccessError("原创建结果的不可变绑定不一致。")
    elif intent["action"] == "source.apply":
        _command(store,c,operation,intent,APPLY_ACTION)
        if (outcome["result_kind"] not in FACT_KINDS or actual.get("source_id") != source["id"]
                or not actual.get("actual_approval_actor_ids") or not source.get("domain_locks",{}).get("supplier_governance")):
            raise AccessError("原应用结果缺少实际正式生效依据。")
    elif intent["action"] == "materials.attach":
        from hive.enterprise.materials import MATERIALS, RecordMaterials
        if (outcome["result_kind"] != MATERIALS or actual.get("execution_origin") != origin
                or actual.get("record_id") != source["id"] or actual["owner_id"] != operation["owner_id"]
                or actual["id"] != RecordMaterials.identifier(tenant,source["id"],intent["domain_key"])
                or any(actual.get(k) != v for k,v in request["metadata"].items()) or actual.get("name") != request["name"]
                or actual.get("upload_fingerprint") != stable_id(source["id"],request["version"],request["name"],request["metadata"])):
            raise AccessError("原材料结果缺少实际上传依据。")
    elif intent["action"] == "review.submit":
        from hive.enterprise.processes import PROCESSES, ProcessStart
        canonical = ProcessStart.model_validate(request).model_dump()
        identifier = hashlib.sha256(store._json([tenant,operation["owner_id"],"enterprise-process",intent["domain_key"]]).encode()).hexdigest()
        if (outcome["result_kind"] != PROCESSES or actual["id"] != identifier or actual.get("execution_origin") != origin
                or actual.get("record_id") != source["id"] or actual.get("definition_id") != request["definition_id"]
                or actual.get("snapshot_version") != intent["dto"]["source_version"]
                or actual.get("request_fingerprint") != hashlib.sha256(store._json(canonical).encode()).hexdigest()
                or stable_id(actual.get("definition_snapshot")) != scope["delegation"]["review_binding"]["digest"]):
            raise AccessError("原审核结果缺少实际固定人工流程。")


def _inspect(store,c,expected):
    operation = _raw(store,c,"operations",expected["id"],expected["tenant_id"])
    if any(operation.get(k) != expected.get(k) for k in IDENTITY):raise AccessError("原操作身份已经变化。")
    if operation.get("name") not in TOOL_INPUTS:raise AccessError("不是正式企业工具操作。")
    body = TOOL_INPUTS[operation["name"]].model_validate(operation["arguments"])
    if input_digest(operation["name"],operation["arguments"]) != operation.get("input_digest"):
        raise AccessError("原操作输入摘要不一致。")
    scope = _scope(store,c,operation)
    ref_id = stable_id(operation["tenant_id"],scope["root"]["id"],scope["delegation"]["id"],operation["id"],"enterprise-result-ref-v1")
    try:reference = _raw(store,c,RESULT_REFS,ref_id,operation["tenant_id"])
    except AccessError:reference = None
    intent = None
    if operation["name"] in WRITE_TOOLS:
        action = WRITE_TOOLS[operation["name"]]
        intent_id = stable_id(operation["tenant_id"],scope["root"]["id"],scope["delegation"]["id"],action,body.intent_id)
        intent = _raw(store,c,INTENTS,intent_id,operation["tenant_id"])
        if (intent.get("protocol") != PROTOCOL or intent.get("action") != action or intent.get("tool_name") != operation["name"]
                or intent["owner_id"] != operation["owner_id"] or intent["scope"] != "private"
                or intent["task_id"] != scope["root"]["id"] or intent.get("root_task_id") != scope["root"]["id"]
                or any(intent.get(k) != scope["root"].get(k) for k in (MARKER,POINTER,ROOT_FIELD))
                or intent.get("delegation_id") != scope["delegation"]["id"]
                or intent.get("owner_identity_version") != operation["owner_identity_version"]
                or intent.get("intent_shortname") != body.intent_id or intent.get("dto") != body.model_dump(exclude={"intent_id"})
                or intent.get("dto_digest") != stable_id(intent["dto"])
                or intent.get("request_digest") != stable_id(intent["request"])
                or intent.get("domain_key") != stable_id("enterprise-tool-domain-key-v1",intent_id)
                or intent["request"].get("idempotency_key") != intent["domain_key"]
                or intent["request"] != _domain_request(operation["name"],body,scope["delegation"],intent["domain_key"])):
            raise AccessError("原操作与规范领域意图不一致。")
        origin = intent["origin"]
        original = _raw(store,c,"operations",origin["operation_id"],operation["tenant_id"])
        original_scope = _scope(store,c,original)
        _origin(store,c,original,original_scope,origin)
        original_body = TOOL_INPUTS[operation["name"]].model_validate(original["arguments"])
        if (original["name"] != operation["name"] or original_body.intent_id != body.intent_id
                or original_body.model_dump(exclude={"intent_id"}) != intent["dto"]
                or origin.get("intent_id") != intent_id or origin.get("intent_action") != action
                or original_scope["root"]["id"] != scope["root"]["id"]
                or original_scope["delegation"]["id"] != scope["delegation"]["id"]):
            raise AccessError("原意图首次执行链不一致。")
        invocation = operation.get(INVOCATION) or (origin if original["id"] == operation["id"] else None)
        _origin(store,c,operation,scope,invocation)
        if intent.get("committed") is not True or not isinstance(intent.get("outcome"),dict):
            return OutcomeFacts(),operation,scope,intent,None
        _domain(store,c,operation,intent,scope)
    else:
        invocation = operation.get(INVOCATION) or (reference or {}).get("origin")
        _origin(store,c,operation,scope,invocation)
    if reference:
        if (reference.get("protocol") != "enterprise_tool_result_ref_v1" or reference["owner_id"] != operation["owner_id"]
                or reference["scope"] != "private" or reference["task_id"] != scope["root"]["id"]
                or reference.get("root_task_id") != scope["root"]["id"] or reference.get("delegation_id") != scope["delegation"]["id"]
                or reference.get("owner_identity_version") != operation["owner_identity_version"]
                or reference.get("tool_name") != operation["name"]):
            raise AccessError("实际结果引用不属于原操作。")
        _origin(store,c,operation,scope,reference.get("origin"))
        if intent and (reference.get("intent_id") != intent["id"] or reference.get("selector") != {"intent_id":intent["id"]}
                       or reference.get("resources") != intent["resources"] or reference.get("supplier_operation") != intent["supplier_operation"]):
            raise AccessError("实际结果引用与原意图不一致。")
        pointer = {"protocol":"enterprise_receipt_v1","adapter":"supplier_governance_v1","reference_id":ref_id,
                   "status":reference["status"],"protected":True}
        return OutcomeFacts("committed" if intent else "read_result",pointer),operation,scope,intent,invocation
    return OutcomeFacts("committed" if intent else "unknown"),operation,scope,intent,invocation


def inspect_outcome(store,operation,*,connection=None):
    """Trusted internal metadata only; absence/corruption is never proof of failure."""
    try:
        if connection is not None:return _inspect(store,connection,operation)[0]
        with store._read_snapshot() as c:return _inspect(store,c,operation)[0]
    except (AccessError,ConflictError,NotFoundError,KeyError,TypeError,ValueError):
        return OutcomeFacts()


def restore_reference(store,operation,user):
    """Publish metadata for a proved prior effect, after actual current read admission."""
    with store._transaction() as c:
        authority_admission_guard(store,c,user.tenant_id)
        user = active_principal(store,c,user)
        facts,actual,_scope_value,intent,invocation = _inspect(store,c,operation)
        if facts.reference or facts.state != "committed":return facts
        if user.user_id != actual["owner_id"]:raise AccessError("仅原操作本人可恢复当前回执。")
        snapshot = require_task_read(store,c,user,actual["task_id"])
        delegation = snapshot["delegation"]
        service = EnterpriseDelegationService(store,derived_source_validator=EnterpriseToolIntents(store).validate_derived_source)
        if actual["name"] not in delegation["tool_names"]:raise AccessError("原工具已不在当前委托。")
        service._grant(c,user,snapshot["root"],[actual["name"]])
        resources,op = intent["resources"],intent["supplier_operation"]
        if op not in delegation["supplier_operations"]:raise AccessError("原操作已不在当前委托。")
        for key in ("supplier_ids","purchase_ids","scope_keys","unit_ids"):
            if set(resources.get(key,[]))-set(delegation["resource_bindings"][key]):raise AccessError("原结果已不在当前资源范围。")
        for identifier in resources.get("source_ids",[]):
            if identifier not in delegation["resource_bindings"]["source_ids"]:service._derived_source(c,user,delegation,identifier)
        if resources.get("unit_ids") and op not in delegation["resource_bindings"]["unit_root_operations"]:
            raise AccessError("原单位操作已不在当前委托。")
        identifier = stable_id(user.tenant_id,snapshot["root_task_id"],delegation["id"],actual["id"],"enterprise-result-ref-v1")
        lock_key(store,c,identifier)
        existing = ReadProjection(c).execute("SELECT id FROM documents WHERE kind=? AND id=? AND tenant_id=?",
                                             (RESULT_REFS,identifier,user.tenant_id)).fetchone()
        if not existing:
            store._create(c,RESULT_REFS,{"protocol":"enterprise_tool_result_ref_v1","tool_name":actual["name"],
                "root_task_id":snapshot["root_task_id"],"delegation_id":delegation["id"],
                "owner_identity_version":actual["owner_identity_version"],"selector":{"intent_id":intent["id"]},
                "resources":resources,"supplier_operation":op,"intent_id":intent["id"],
                "status":"waiting_review" if intent["action"] == "review.submit" else "committed",
                "origin":{k:v for k,v in invocation.items() if k not in {"intent_id","intent_action","material_origin"}}},
                user,"private",snapshot["root_task_id"],identifier,trusted=True)
        return _inspect(store,c,actual)[0]
