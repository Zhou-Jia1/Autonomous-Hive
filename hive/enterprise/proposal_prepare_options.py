"""Current owner-only preparation choices. A read is never an execution ticket.

Only required references and explicitly selected IDs are projected. This module
does not enumerate the business catalogue, mint authority, or call a provider.
All domain readers share one connection under the existing admission lock order.
"""
import re
import time
from typing import Literal

from fastapi import Depends, HTTPException, Request
from pydantic import Field, ValidationError, model_validator

from hive.enterprise.processes import DEFINITIONS
from hive.enterprise.proposal_config import ProposalMappingConfig
from hive.enterprise.proposal_models import pointer_tokens
from hive.enterprise.proposal_tasks import PREPARE_PROTOCOL, REQUIRED_PROPOSAL_TOOLS, ProposalTaskService
from hive.enterprise.records import stable_id
from hive.enterprise.revenue_base import ReadProjection
from hive.enterprise.supplier_governance_contract import POLICIES
from hive.enterprise.tool_definitions import SUMMARIES, TITLES
from hive.enterprise.tool_delegations import EnterpriseDelegationService
from hive.enterprise.tool_intents import resources_from_refs
from hive.enterprise.tool_invocation import require_user_control
from hive.enterprise.tool_models import ID, TOOL_NAMES, UNIT_OPERATIONS, ResourceBindings, StrictContract
from hive.enterprise.tool_read_access import TAG_FIELDS, authority_admission_guard, control_metadata
from hive.identity import active_principal
from hive.mcp_client import tool_allowed
from hive.store import AccessError, ConflictError, NotFoundError, Principal

PREFIX = "/api/enterprise/proposal-tasks/options"
RESOURCE_KEYS = ("supplier_ids","purchase_ids","source_ids","scope_keys","unit_ids")
SELECTORS = {"supplier_id":"supplier_ids","purchase_id":"purchase_ids","source_id":"source_ids",
             "scope_key":"scope_keys","unit_id":"unit_ids"}
# These are the actual reference fields recognized by the configuration and
# domain DTOs. Ordinary dynamic text/date fields do not create resource gaps.
REFERENCE_FIELDS = frozenset({"supplier_id","purchase_id","organization_unit_id","policy_id","policy_ids",
    "previous_policy_id","category_id","previous_category_id","candidate_id","entity_id","qualification_id",
    "qualification_ids","previous_qualification_id","previous_admission_id","previous_capability_id",
    "performance_id","previous_review_id","previous_risk_id","previous_mapping_id","previous_contact_id",
    "exit_id","buyer_id","issue_id"})


class ResourceSelectors(StrictContract):
    supplier_ids: list[ID] = Field(default_factory=list,max_length=20)
    purchase_ids: list[ID] = Field(default_factory=list,max_length=20)
    source_ids: list[ID] = Field(default_factory=list,max_length=20)
    scope_keys: list[ID] = Field(default_factory=list,max_length=20)
    unit_ids: list[ID] = Field(default_factory=list,max_length=20)

    @model_validator(mode="after")
    def exact_ids(self):
        for key in RESOURCE_KEYS:
            values = getattr(self,key)
            if "*" in values or len(values) != len(set(values)):
                raise ValueError("候选须为明确且不重复的实际标识。")
        return self


class PrepareOptionsQuery(StrictContract):
    mapping_id: ID
    record_id: ID
    record_version: int = Field(ge=1)
    grant_id: ID
    provider_id: ID
    source_scope: Literal["private"] = "private"
    selectors: ResourceSelectors = Field(default_factory=ResourceSelectors)
    after_review_id: ID | None = None
    review_limit: int = Field(default=20,ge=1,le=30)


class RequiredBindings(StrictContract):
    """Partial requirements, deliberately not a valid Delegation resource DTO."""
    supplier_ids: list[ID] = Field(default_factory=list,max_length=200)
    purchase_ids: list[ID] = Field(default_factory=list,max_length=200)
    source_ids: list[ID] = Field(default_factory=list,max_length=200)
    scope_keys: list[ID] = Field(default_factory=list,max_length=200)
    unit_ids: list[ID] = Field(default_factory=list,max_length=200)
    unit_root_operations: list[ID] = Field(default_factory=list,max_length=2)


class PreparedTasksQuery(StrictContract):
    record_id: ID
    record_version: int = Field(ge=1)
    definition_id: ID
    node_id: ID | None = None
    grant_id: ID | None = None
    provider_id: ID | None = None
    after_id: ID | None = None
    limit: int = Field(default=20,ge=1,le=30)


class ResourceChoice(StrictContract):
    id: str
    label: str
    version: int
    status: str | None = None


class ResourceChoices(StrictContract):
    supplier_ids: list[ResourceChoice] = Field(default_factory=list)
    purchase_ids: list[ResourceChoice] = Field(default_factory=list)
    source_ids: list[ResourceChoice] = Field(default_factory=list)
    scope_keys: list[ResourceChoice] = Field(default_factory=list)
    unit_ids: list[ResourceChoice] = Field(default_factory=list)


def _metadata(row,*keys):
    return {key:row[key] for key in keys}


class ProposalPrepareOptions:
    def __init__(self,store):
        self.store = store
        self.config = ProposalMappingConfig(store)
        self.base = self.config.base
        self.delegations = EnterpriseDelegationService(store)

    def _mapping(self,c,user,identifier):
        mapping = self.config._owned(c,user,identifier,epoch=True)
        spec = self.config._integrity(mapping)
        if mapping["revoked"]:raise AccessError("映射已经撤销。")
        if self.config._head(c,user,mapping["family_id"])["id"] != mapping["id"]:
            raise ConflictError("请选择当前映射发布头。")
        definition,node,digest = self.config._template(c,user,mapping["definition_id"],mapping["source_node_id"])
        if (stable_id(definition) != mapping["definition_digest"] or stable_id(node) != mapping["node_digest"]
                or digest != mapping["output_schema_digest"]):
            raise ConflictError("映射与当前模板发布版不匹配。")
        return mapping,spec

    def _current(self,c,user,query):
        user = active_principal(self.store,c,user)
        mapping,spec = self._mapping(c,user,query.mapping_id)
        record = self.base.record(c,user,query.record_id)
        if record["scope"] != "private" or record["owner_id"] != user.user_id:
            raise AccessError("准备选项只接受本人的私有输入。")
        if record["version"] != query.record_version:raise ConflictError("业务输入版本已经变化。")
        self.base.context(c,user,record_ids=[record["id"]])
        if mapping["definition_snapshot"].get("object_key") not in {None,record["object_key"]}:
            raise ConflictError("当前模板不适用于所选业务输入。")
        grant = self.store._get(c,"grants",query.grant_id,user)
        if grant.get("revoked") or (grant.get("expires_at") is not None and grant["expires_at"]<=time.time()):
            raise AccessError("所选授权已经失效。")
        provider = self.store._get(c,"providers",query.provider_id,user)
        if not provider.get("enabled",True):raise AccessError("所选模型连接已经停用。")
        for row in (grant,provider):
            active_principal(self.store,c,Principal(row["owner_id"],user.tenant_id,"",""))
        refs = self.config._fixed_references(c,user,spec)
        required = resources_from_refs(self.base,c,user,refs["record_ids"],refs["fact_refs"],unit_ids=refs["unit_ids"])
        required["source_ids"] = refs["source_ids"]
        required["unit_root_operations"] = [spec.target_operation] if spec.target_operation in UNIT_OPERATIONS else []
        try:required = RequiredBindings.model_validate(required)
        except ValidationError:raise ConflictError("固定引用闭包超过当前显式委托容量。") from None
        selected = {key:sorted(set(getattr(required,key)) | set(getattr(query.selectors,key))) for key in RESOURCE_KEYS}
        if any(len(values)>200 for values in selected.values()):
            raise ConflictError("所选引用超过当前显式委托容量。")
        self.delegations._bindings(c,user,ResourceBindings.model_validate(selected))
        return user,mapping,spec,record,grant,provider,required,selected

    def _resources(self,c,user,selected):
        choices = ResourceChoices()
        for key in RESOURCE_KEYS:
            for identifier in selected[key]:
                if key == "unit_ids":
                    row = self.store._get(c,"enterprise_units",identifier,user)
                    choice = ResourceChoice(id=identifier,label=row["name"],version=row["version"])
                elif key == "scope_keys":
                    rows = self.base.rows(c,user,POLICIES,"scope_key",identifier)
                    # _bindings has checked every real current/first scope row.
                    if not rows:raise AccessError("范围候选当前不可用。")
                    choice = ResourceChoice(id=identifier,label=self._scope_label(c,user,identifier,rows),
                                            version=max(row["version"] for row in rows))
                else:
                    row = self.base.record(c,user,identifier)
                    choice = ResourceChoice(id=identifier,label=row["title"],version=row["version"],status=row["status"])
                getattr(choices,key).append(choice)
        return choices.model_dump()

    def _scope_label(self,c,user,identifier,rows):
        """Name this original scope, never today's unrelated policy or category.

        Required domain closure has already passed. Extra label dependencies
        can only reduce the label to generic history, never add a resource or
        borrow hidden values from a convenient current head.
        """
        try:
            policy = self.delegations.state.policy(c,user,rows[0]["id"])
            if policy["scope_key"] != identifier or self.delegations.state.scope_key(policy) != identifier:
                raise AccessError("原范围命名依据不一致。")
            category = self.delegations.state.category(c,user,policy["category_id"])
            if (category["category_key"] != policy["category_key"]
                    or category["organization_unit_id"] != policy["organization_unit_id"]):
                raise AccessError("原品类命名依据不一致。")
            unit = self.store._get(c,"enterprise_units",policy["organization_unit_id"],user)
            names = [unit["name"],category["label"],policy["region"]]
            if policy.get("buyer_id"):
                from hive.enterprise.procurement_finance_contract import BUYERS
                self.base.context(c,user,fact_refs=[(BUYERS,policy["buyer_id"])])
                buyer = self.base.raw(c,user,BUYERS,policy["buyer_id"])
                names.append(buyer["legal_name"])
            if any(type(name) is not str or not name.strip() for name in names):
                raise AccessError("原范围缺少可读业务名称。")
            return " · ".join(names)
        except (AccessError,ConflictError,NotFoundError,KeyError,TypeError,ValueError):
            return "历史业务范围（标签依据受限）"

    def _review_candidate(self,c,user,identifier):
        row = self.store._get(c,DEFINITIONS,identifier,user)
        if row.get("task_id") is not None or any(key in row for key in TAG_FIELDS) or not row.get("published_at"):
            raise AccessError("只可选择正式已发布的人工审核模板。")
        return row

    def _reviews(self,c,user,query,spec):
        if query.after_review_id:
            self._review_candidate(c,user,query.after_review_id)
        conditions = ["kind=?","tenant_id=?","task_id IS NULL","(scope='team' OR owner_id=?)",
            self.store._json_text_field("published_at")+" IS NOT NULL"]
        args = [DEFINITIONS,user.tenant_id,user.user_id]
        for field in sorted(TAG_FIELDS):conditions.append(self.store._json_text_field(field)+" IS NULL")
        if query.after_review_id:
            conditions.append("id>?")
            args.append(query.after_review_id)
        # Bounded scan and keyset, not a capped full-catalogue claim. Cursor is
        # only an actually readable, published definition ID, never a denied ID.
        scan_limit = 100
        rows = list(c.execute("SELECT id FROM documents WHERE "+" AND ".join(conditions)+" ORDER BY id LIMIT ?",
                              (*args,scan_limit)))
        choices,last_readable,has_more = [],None,False
        for index,item in enumerate(rows):
            try:definition = self._review_candidate(c,user,item["id"])
            except (AccessError,ConflictError,NotFoundError):continue
            last_readable = definition["id"]
            try:review = self.delegations._review(c,user,definition["id"],query.source_scope)
            except (AccessError,ConflictError,NotFoundError,KeyError,TypeError):continue
            responsible = spec.fixed_fields.get("/data/responsible_user_id")
            if responsible is not None and responsible not in review["reviewer_user_ids"]:continue
            choices.append({**_metadata(definition,"id","name","version"),"digest":review["digest"],
                            "reviewer_user_ids":review["reviewer_user_ids"]})
            if len(choices) == query.review_limit:
                has_more = index<len(rows)-1 or len(rows)==scan_limit
                break
        else:has_more = len(rows)==scan_limit
        return choices,last_readable if has_more else None

    def _read(self,user,query):
        with self.store._read_snapshot() as raw:
            authority_admission_guard(self.store,raw,user.tenant_id)
            c = ReadProjection(raw)
            user,mapping,spec,record,grant,provider,required,selected = self._current(c,user,query)
            allowed = [name for name in TOOL_NAMES if tool_allowed(name,grant.get("tools",[]))]
            missing = sorted(REQUIRED_PROPOSAL_TOOLS-set(allowed))
            dynamic = []
            for field in spec.field_map:
                tokens = pointer_tokens(field.target_dto_field)
                if tokens == ["anchor_id"] or (len(tokens)>=2 and tokens[0]=="data" and tokens[1] in REFERENCE_FIELDS):
                    dynamic.append(field.target_dto_field)
            reviews,cursor = self._reviews(c,user,query,spec)
            gaps = []
            if missing:gaps.append("grant_missing_required_tools")
            if not any(selected.values()):gaps.append("explicit_business_resource_required")
            if required.unit_root_operations and not selected["unit_ids"]:gaps.append("explicit_unit_binding_required")
            if dynamic:gaps.append("dynamic_business_references_require_runtime_validation")
            if not reviews and cursor is None:gaps.append("no_eligible_manual_review_on_this_page")
            material = spec.material_output_binding
            material_gap = {"kind":None,"code":"missing_material_binding"}
            if material:
                code = ("fixed_material_outside_new_task" if material.fixed_fields.get("/material_id")
                    else "task_input_upload_after_prepare") if material.kind=="task_input" else "generated_material_requires_verified_output"
                material_gap = {"kind":material.kind,"code":code}
            gaps.append(material_gap["code"])
            return {"configuration_only":True,"authority_ticket":False,"source_scope":"private",
                "mapping":_metadata(mapping,"id","version","revision","source_node_id","definition_id","definition_version",
                    "definition_digest","node_digest","output_schema_digest","mapping_digest"),
                "input_record":_metadata(record,"id","version","object_key"),
                "grant":{"id":grant["id"],"version":grant["version"],"label":grant["name"]},
                "provider":{"id":provider["id"],"version":provider["version"],"label":provider["name"]},
                "target_operation":spec.target_operation,
                "requires_descendants":mapping["node_snapshot"].get("mode","hybrid")!="colony",
                "tools":[{"name":name,"title":TITLES[name],"summary":SUMMARIES[name],
                          "required":name in REQUIRED_PROPOSAL_TOOLS} for name in allowed],
                "required_tools":sorted(REQUIRED_PROPOSAL_TOOLS),"missing_tools":missing,
                "required_bindings":required.model_dump(),"resources":self._resources(c,user,selected),
                "requirements_complete":not (dynamic or not any(selected.values())
                    or (required.unit_root_operations and not selected["unit_ids"])),
                "dynamic_resource_fields":sorted(set(dynamic)),
                "review_definitions":reviews,"next_review_cursor":cursor,"gaps":gaps,"material_gap":material_gap}

    def get(self,user,request):
        require_user_control()
        query = PrepareOptionsQuery.model_validate(request.model_dump() if isinstance(request,PrepareOptionsQuery) else request)
        try:
            # Discard the first projection; a queued response is built from a
            # fresh transaction, not from fields cached before a revocation.
            self._read(user,query)
            return self._read(user,query)
        except (NotFoundError,KeyError,TypeError):
            raise AccessError("当前准备输入或候选不可完整读取。") from None

    def _prepared_read(self,user,query):
        with self.store._read_snapshot() as raw:
            authority_admission_guard(self.store,raw,user.tenant_id)
            c = ReadProjection(raw)
            user = active_principal(self.store,c,user)
            record = self.base.record(c,user,query.record_id)
            if record["owner_id"] != user.user_id or record["scope"] != "private":
                raise AccessError("准备列表只属于本人的实际私有输入。")
            if record["version"] != query.record_version:raise ConflictError("业务输入版本已经变化。")
            self.base.context(c,user,record_ids=[record["id"]])
            definition = self.store._get(c,DEFINITIONS,query.definition_id,user)
            if query.node_id and not any(node.get("id")==query.node_id and node.get("type")=="ai"
                    for node in definition.get("nodes",[])):
                raise ConflictError("当前模板中没有所选AI节点。")
            for kind,identifier in (("grants",query.grant_id),("providers",query.provider_id)):
                if identifier:self.store._get(c,kind,identifier,user)
            clauses = ["kind='tasks'","tenant_id=?","owner_id=?","scope='private'","task_id IS NULL",
                self.store._json_text_field("enterprise_record_id")+"=?",
                self.store._json_text_field("enterprise_proposal_prepare_protocol")+"=?"]
            args = [user.tenant_id,user.user_id,query.record_id,PREPARE_PROTOCOL]
            if query.after_id:
                # Owner control metadata permits this ID even if its old
                # business bytes can no longer be read. It grants no item read.
                control_metadata(self.store,c,user,query.after_id)
                exists = c.execute("SELECT id FROM documents WHERE "+" AND ".join(clauses)+" AND id=?",
                                   (*args,query.after_id)).fetchone()
                if exists is None:raise AccessError("准备列表游标当前不可用。")
                clauses.append("id>?")
                args.append(query.after_id)
            rows = list(c.execute("SELECT id FROM documents WHERE "+" AND ".join(clauses)+" ORDER BY id LIMIT ?",
                                  (*args,101)))
            service,items,last = ProposalTaskService(self.store),[],None
            has_more = False
            for index,candidate in enumerate(rows[:100]):
                identifier = candidate["id"]
                control_metadata(self.store,c,user,identifier)
                last = identifier
                try:result = service._result(c,user,identifier)
                except (AccessError,ConflictError,NotFoundError,KeyError,TypeError,ValueError):continue
                plan,task = result["plan"],result["task"]
                if (plan["record_id"] != query.record_id or plan["record_version"] != query.record_version
                        or plan["definition_id"] != query.definition_id
                        or (query.node_id and plan["source_node_id"] != query.node_id)
                        or (query.grant_id and task["grant_id"] != query.grant_id)
                        or (query.provider_id and task["provider_id"] != query.provider_id)):
                    continue
                items.append({**_metadata(task,"id","title","version","status","grant_id","provider_id"),
                    "source_node_id":plan["source_node_id"],"mapping_id":plan["mapping_id"],
                    "mapping_revision":plan["mapping_revision"],"adopted":result["adopted"],
                    "runnable":result["runnable"],"proposal_state":task.get("enterprise_proposal_state")})
                if len(items)==query.limit:
                    has_more = index<len(rows)-1
                    break
            else:has_more = len(rows)>100
            return {"configuration_only":True,"authority_ticket":False,"items":items,
                    "next_cursor":last if has_more else None,"has_more":has_more}

    def list_prepared(self,user,request):
        require_user_control()
        query = PreparedTasksQuery.model_validate(request.model_dump() if isinstance(request,PreparedTasksQuery) else request)
        try:
            self._prepared_read(user,query)
            return self._prepared_read(user,query)
        except (NotFoundError,KeyError,TypeError):
            raise AccessError("当前准备列表输入不可完整读取。") from None


def install_proposal_prepare_options_routes(app,store,principal):
    service = ProposalPrepareOptions(store)

    @app.get(PREFIX)
    def options(request:Request,user=Depends(principal)):
        values = request.query_params
        scalar = {"mapping_id","record_id","record_version","grant_id","provider_id","source_scope",
                  "after_review_id","review_limit"}
        if set(values)-scalar-set(SELECTORS) or any(len(values.getlist(key))>1 for key in scalar):
            raise HTTPException(422,"准备选项查询包含未知或重复参数。")
        body = {key:values[key] for key in scalar if key in values}
        for key in ("record_version","review_limit"):
            if key in body:
                if not re.fullmatch(r"[1-9][0-9]{0,8}",body[key]):raise HTTPException(422,"版本或分页参数须为正整数。")
                body[key] = int(body[key])
        body["selectors"] = {field:values.getlist(key) for key,field in SELECTORS.items()}
        try:query = PrepareOptionsQuery.model_validate(body)
        except ValidationError:raise HTTPException(422,"准备选项查询参数无效。") from None
        return service.get(user,query)

    @app.get("/api/enterprise/proposal-tasks")
    def prepared_tasks(request:Request,user=Depends(principal)):
        values = request.query_params
        allowed = set(PreparedTasksQuery.model_fields)
        if set(values)-allowed or any(len(values.getlist(key))>1 for key in allowed):
            raise HTTPException(422,"准备列表包含未知或重复参数。")
        body = dict(values)
        for key in ("record_version","limit"):
            if key in body:
                if not re.fullmatch(r"[1-9][0-9]{0,8}",body[key]):raise HTTPException(422,"版本或分页参数须为正整数。")
                body[key] = int(body[key])
        try:query = PreparedTasksQuery.model_validate(body)
        except ValidationError:raise HTTPException(422,"准备列表参数无效。") from None
        return service.list_prepared(user,query)

    @app.get("/api/enterprise/proposal-tasks/{identifier}")
    def prepared_task(identifier:str,user=Depends(principal)):
        return ProposalTaskService(store).get(user,identifier)

    return service
