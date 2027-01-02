"""Owner-published immutable mapping versions; configuration is no execution right."""
import json
from typing import get_args

from pydantic import Field, model_validator

from hive.enterprise.permissions import AccessPolicy
from hive.enterprise.processes import DEFINITIONS, ProcessService
from hive.enterprise.proposal_mapping import schema_digest, validate_mapping
from hive.enterprise.proposal_models import OPERATION_MODELS, MappingCreate, pointer_tokens
from hive.enterprise.records import lock_key, stable_id
from hive.enterprise.revenue_base import ReadProjection
from hive.enterprise.supplier_governance_base import SupplierGovernanceBase
from hive.enterprise.tool_invocation import require_user_control
from hive.enterprise.tool_models import ID, SourceRequest, StrictContract, Text
from hive.enterprise.tool_read_access import authority_admission_guard, authority_mutation_guard
from hive.identity import active_principal
from hive.store import AccessError, ConflictError, NotFoundError, Principal, utc_now

MAPPINGS = "enterprise_proposal_mappings"
PROTOCOL = "enterprise_proposal_mapping_v1"
IMMUTABLE = ("protocol","family_id","previous_id","revision","request_fingerprint","owner_identity_version",
             "definition_id","definition_version","definition_digest","definition_snapshot","source_node_id",
             "node_digest","node_snapshot","output_schema_digest","output_schema_snapshot","spec","reason")


class MappingPublish(StrictContract):
    definition_id: ID
    definition_version: int = Field(ge=1)
    previous_id: ID | None = None
    previous_version: int | None = Field(default=None,ge=1)
    revision: int = Field(ge=1)
    idempotency_key: ID
    reason: Text
    spec: MappingCreate

    @model_validator(mode="after")
    def lineage(self):
        if (self.previous_id is None) != (self.previous_version is None):
            raise ValueError("修订须同时提供实际前版及其版本。")
        if (self.previous_id is None and self.revision != 1) or (self.previous_id is not None and self.revision < 2):
            raise ValueError("初次发布须为第一版，修订须沿明确前版。")
        return self


class MappingRevoke(StrictContract):
    version: int = Field(ge=1)
    reason: Text


class ProposalMappingConfig:
    def __init__(self,store):
        self.store = store
        self.base = SupplierGovernanceBase(store)
        self.policy = AccessPolicy(store)

    def _owned(self,c,user,identifier,*,epoch=False,lock=False):
        row = self.store._get(c if lock else ReadProjection(c),MAPPINGS,identifier,user)
        if row["owner_id"] != user.user_id or row["scope"] != "private" or row["task_id"] is not None:
            raise AccessError("此映射不属于当前本人的私有配置。")
        if epoch and row.get("owner_identity_version") != user.identity_version:
            raise AccessError("此映射的发布身份代际已经变化。")
        return row

    @staticmethod
    def _metadata(row):
        result = {key:row[key] for key in ("id","version","family_id","previous_id","revision","revoked","revoked_at")}
        return {**result,"can_read":False,"configuration_only":True}

    @staticmethod
    def _summary(row):
        if not row.get("can_read"):
            return row
        keys = ("id","version","scope","owner_id","family_id","previous_id","revision","definition_id",
                "definition_version","definition_digest","source_node_id","node_digest","output_schema_digest",
                "mapping_digest","revoked","revoked_at","can_read","current_template_matches","configuration_only")
        return {**{key:row[key] for key in keys},"target_adapter":row["spec"]["target_adapter"],
                "target_operation":row["spec"]["target_operation"]}

    @staticmethod
    def _integrity(row):
        if (type(row.get("revoked")) is not bool
                or (row["revoked"] and (not row.get("revoked_at") or not row.get("revoked_reason")))
                or (not row["revoked"] and (row.get("revoked_at") is not None or row.get("revoked_reason") is not None))):
            raise AccessError("映射撤销状态不完整。")
        if row.get("protocol") != PROTOCOL or row.get("mapping_digest") != stable_id({key:row[key] for key in IMMUTABLE}):
            raise AccessError("发布映射的不可变摘要不一致。")
        spec = MappingCreate.model_validate(row["spec"])
        if (row["definition_digest"] != stable_id(row["definition_snapshot"])
                or row["node_digest"] != stable_id(row["node_snapshot"])
                or row["output_schema_digest"] != schema_digest(row["output_schema_snapshot"])
                or row["node_snapshot"].get("id") != row["source_node_id"]
                or spec.source_node_id != row["source_node_id"]
                or row["node_snapshot"].get("output_schema") != row["output_schema_snapshot"]
                or row["definition_snapshot"].get("id") != row["definition_id"]
                or row["definition_snapshot"].get("version") != row["definition_version"]):
            raise AccessError("映射冻结模板或Schema依据不完整。")
        nodes = [node for node in row["definition_snapshot"]["nodes"] if node["id"] == row["source_node_id"]]
        if len(nodes) != 1 or nodes[0] != row["node_snapshot"] or nodes[0].get("type") != "ai":
            raise AccessError("映射冻结来源不是实际AI节点。")
        return validate_mapping(spec,row["output_schema_snapshot"])

    def _template(self,c,user,definition_id,node_id,*,lock=False):
        definition = self.store._get(c if lock else ReadProjection(c),DEFINITIONS,definition_id,user)
        nodes = [node for node in definition.get("nodes",[]) if node.get("id") == node_id]
        if len(nodes) != 1 or nodes[0].get("type") != "ai":
            raise ConflictError("请选择当前真实模板中的唯一AI来源节点。")
        node = nodes[0]
        digest = schema_digest(node.get("output_schema"))
        return definition,node,digest

    def _head(self,c,user,family_id):
        revision = self.store._json_number("revision")
        rows = list(ReadProjection(c).execute("SELECT id,"+revision+" AS published_revision FROM documents "
            "WHERE kind=? AND tenant_id=? AND owner_id=? AND scope='private' AND "
            +self.store._json_text_field("family_id")+"=? ORDER BY "+revision+" DESC,id LIMIT 2",
            (MAPPINGS,user.tenant_id,user.user_id,family_id)))
        if not rows or (len(rows)>1 and rows[0]["published_revision"] == rows[1]["published_revision"]):
            raise AccessError("映射发布头不完整或存在重复修订。")
        return {"id":rows[0]["id"],"revision":int(rows[0]["published_revision"])}

    def template(self,user,definition_id,node_id):
        require_user_control()
        with self.store._transaction() as c:
            authority_admission_guard(self.store,c,user.tenant_id)
            user = active_principal(self.store,c,user)
            definition,node,digest = self._template(c,user,definition_id,node_id,lock=True)
            return {"definition_id":definition["id"],"definition_version":definition["version"],
                "definition_digest":stable_id(definition),"source_node_id":node["id"],"node_digest":stable_id(node),
                "output_schema_digest":digest,"output_schema":node["output_schema"],"configuration_only":True}

    def _fixed_references(self,c,user,spec):
        """Validate explicitly fixed references, never guess dynamic output IDs."""
        from hive.enterprise.organisation import UNITS
        from hive.enterprise.procurement_allocation_effects import ORDER_ISSUES
        from hive.enterprise.procurement_finance_contract import BUYERS
        from hive.enterprise.procurement_sourcing import ISSUES
        from hive.enterprise.supplier_governance_contract import (
            ADMISSIONS,
            CAPABILITIES,
            CATEGORIES,
            CONTACTS,
            ENTITIES,
            EXITS,
            IDENTITY_CANDIDATES,
            ORIGIN_SCOPES,
            PERFORMANCE_REVIEWS,
            PERFORMANCES,
            POLICIES,
            QUALIFICATIONS,
            RISKS,
            SOURCE_KEYS,
        )
        facts = {"policy_id":POLICIES,"policy_ids":POLICIES,"previous_policy_id":POLICIES,
            "category_id":CATEGORIES,"previous_category_id":CATEGORIES,"candidate_id":IDENTITY_CANDIDATES,
            "entity_id":ENTITIES,"qualification_id":QUALIFICATIONS,"qualification_ids":QUALIFICATIONS,
            "previous_qualification_id":QUALIFICATIONS,"previous_admission_id":ADMISSIONS,
            "previous_capability_id":CAPABILITIES,
            "performance_id":PERFORMANCES,"previous_review_id":PERFORMANCE_REVIEWS,"previous_risk_id":RISKS,
            "previous_mapping_id":ORIGIN_SCOPES,"previous_contact_id":CONTACTS,"exit_id":EXITS,"buyer_id":BUYERS}
        records,refs,members,units,sources = set(),set(),set(),set(),set()
        def identifiers(value):
            values = value if type(value) is list else [value]
            if any(type(item) is not str or not item or item == "*" for item in values):
                raise ValueError("固定业务引用须为明确实际标识。")
            return values
        try:
            for path,value in spec.fixed_fields.items():
                tokens = pointer_tokens(path)
                field = tokens[1] if len(tokens)>1 and tokens[0] == "data" else tokens[0]
                # Only the actual selected business DTO can declare an absent
                # optional reference. Required references never inherit this
                # exception merely because a client supplied JSON null.
                actual = (OPERATION_MODELS[spec.target_operation].model_fields.get(field)
                    if len(tokens) == 2 and tokens[0] == "data" else SourceRequest.model_fields.get(field)
                    if len(tokens) == 1 else None)
                if value is None and actual and type(None) in get_args(actual.annotation):
                    continue
                if field in {"responsible_user_id","handling_owner_id"}:
                    for identifier in identifiers(value):
                        member = active_principal(self.store,ReadProjection(c),Principal(identifier,user.tenant_id,"",""))
                        members.add(member)
                elif field in {"supplier_id","purchase_id","anchor_id"}:
                    for identifier in identifiers(value):
                        record = self.base.record(c,user,identifier)
                        if field == "supplier_id" and record["object_key"] != "supplier":raise AccessError("引用类型不一致。")
                        if field == "purchase_id" and record["object_key"] != "purchase_request":raise AccessError("引用类型不一致。")
                        records.add(identifier)
                        if field == "anchor_id" and record["object_key"] in SOURCE_KEYS:sources.add(identifier)
                elif field == "organization_unit_id":
                    for identifier in identifiers(value):
                        unit = self.store._get(ReadProjection(c),UNITS,identifier,user)
                        if not unit.get("active",True):raise AccessError("组织引用当前不可用。")
                        units.add(identifier)
                elif field in facts:
                    refs.update((facts[field],identifier) for identifier in identifiers(value))
                elif field == "issue_id":
                    kind = spec.fixed_fields.get("/data/order_kind")
                    candidates = [ISSUES] if kind == "legacy" else [ORDER_ISSUES] if kind == "allocated" else [ISSUES,ORDER_ISSUES]
                    for identifier in identifiers(value):
                        found = []
                        for candidate in candidates:
                            try:self.base.context(c,user,fact_refs=[(candidate,identifier)])
                            except (AccessError,ConflictError,NotFoundError):continue
                            found.append((candidate,identifier))
                        if len(found) != 1:raise AccessError("发行引用不可用。")
                        refs.update(found)
            closure = self.base.context(c,user,records,refs) if records or refs else set()
            for member in members:
                for identifier in closure:
                    record = self.base.record(c,user,identifier)
                    historical = self.base.revision_record(c,user,record,self.base.first(c,user,record))
                    self.policy.require(ReadProjection(c),member,record,"read",full=True)
                    self.policy.require(ReadProjection(c),member,historical,"read",full=True)
            material = spec.material_output_binding
            if material and material.kind == "task_input" and material.fixed_fields.get("/material_id"):
                identifier = material.fixed_fields["/material_id"]
                if type(identifier) is not str:raise ValueError("材料标识无效。")
                original = self.store._get(ReadProjection(c),"materials",identifier,user)
                if original["owner_id"] != user.user_id or original["scope"] != "private":
                    raise AccessError("映射材料须为本人实际私有原件。")
                for path,key in (("/expected_sha256","sha256"),("/expected_bytes","bytes")):
                    if path in material.fixed_fields and material.fixed_fields[path] != original[key]:
                        raise ConflictError("映射材料与实际不可变原件不一致。")
        except (AccessError,ConflictError,NotFoundError,KeyError,TypeError):
            raise AccessError("映射包含当前不可用的成员或完整业务引用。") from None
        return {"record_ids":sorted(records),"fact_refs":sorted(refs),"unit_ids":sorted(units),"source_ids":sorted(sources)}

    def _present(self,c,user,row):
        metadata = self._metadata(row)
        try:
            if row["owner_identity_version"] != user.identity_version:raise AccessError("身份代际已变化。")
            spec = self._integrity(row)
            definition,node,digest = self._template(c,user,row["definition_id"],row["source_node_id"])
            self._fixed_references(c,user,spec)
        except (AccessError,ConflictError,NotFoundError,KeyError,TypeError,ValueError):
            return metadata
        matches = (stable_id(definition) == row["definition_digest"] and stable_id(node) == row["node_digest"]
                   and digest == row["output_schema_digest"])
        return {**row,"can_read":True,"current_template_matches":matches,"configuration_only":True}

    def get(self,user,identifier):
        require_user_control()
        # The second fresh snapshot prevents a queued control read from using an
        # earlier member/field/template permission result as current authority.
        with self.store._read_snapshot() as c:
            user = active_principal(self.store,c,user)
            before = self._owned(c,user,identifier)
            self._present(c,user,before)
        with self.store._transaction() as c:
            authority_admission_guard(self.store,c,user.tenant_id)
            user = active_principal(self.store,c,user)
            current = self._owned(c,user,identifier)
            if current["mapping_digest"] != before["mapping_digest"]:raise AccessError("映射内容已经变化。")
            return self._present(c,user,current)

    def control(self,user,identifier):
        require_user_control()
        with self.store._transaction() as c:
            authority_admission_guard(self.store,c,user.tenant_id)
            user = active_principal(self.store,c,user)
            return self._metadata(self._owned(c,user,identifier))

    def list(self,user,*,after_id=None,limit=100,family_id=None):
        require_user_control()
        if type(limit) is not int or not 1<=limit<=500:raise ValueError("配置分页参数无效。")
        with self.store._read_snapshot() as c:
            user = active_principal(self.store,c,user)
            sql = "SELECT id FROM documents WHERE kind=? AND tenant_id=? AND owner_id=? AND scope='private' AND id>?"
            values = [MAPPINGS,user.tenant_id,user.user_id,after_id or ""]
            if family_id:
                sql += " AND "+self.store._json_text_field("family_id")+"=?";values.append(family_id)
            rows = list(c.execute(sql+" ORDER BY id LIMIT ?",(*values,limit+1)))
        with self.store._transaction() as c:
            authority_admission_guard(self.store,c,user.tenant_id)
            user = active_principal(self.store,c,user)
            items = [self._summary(self._present(c,user,self._owned(c,user,row["id"]))) for row in rows[:limit]]
        return {"items":items,"next_cursor":rows[limit-1]["id"] if len(rows)>limit else None}

    def publish(self,user,request):
        require_user_control()
        body = MappingPublish.model_validate(request.model_dump() if isinstance(request,MappingPublish) else request)
        identifier = stable_id(user.tenant_id,user.user_id,"enterprise-proposal-mapping",body.idempotency_key)
        fingerprint = stable_id(body.model_dump())
        with self.store._transaction() as c:
            authority_mutation_guard(self.store,c,user)
            user = active_principal(self.store,c,user,lock=True)
            lock_key(self.store,c,identifier)
            existing = ReadProjection(c).execute("SELECT id FROM documents WHERE kind=? AND id=? AND tenant_id=?",
                                                 (MAPPINGS,identifier,user.tenant_id)).fetchone()
            if existing:
                old = self._owned(c,user,identifier)
                if old["request_fingerprint"] != fingerprint:raise ConflictError("原发布键已用于不同配置。")
            else:
                family_id = identifier
                if body.previous_id:
                    previous = self._owned(c,user,body.previous_id,epoch=True,lock=True)
                    self._integrity(previous)
                    family_id = previous["family_id"]
                    lock_key(self.store,c,family_id)
                    if previous["version"] != body.previous_version:raise ConflictError("前版配置控制版本已经变化。")
                    if previous["revoked"]:raise AccessError("已撤销的配置不能通过修订自动恢复。")
                    head = self._head(c,user,family_id)
                    if head["id"] != previous["id"] or body.revision != previous["revision"]+1:
                        raise ConflictError("前版已不再是当前发布头，请核对后修订。")
                definition,node,digest = self._template(c,user,body.definition_id,body.spec.source_node_id,lock=True)
                if definition["version"] != body.definition_version:raise ConflictError("模板版本已经变化。")
                try:spec = validate_mapping(body.spec,node["output_schema"])
                except ValueError:raise ConflictError("映射与当前实际AI节点Schema不匹配。") from None
                self._fixed_references(c,user,spec)
                values = {"protocol":PROTOCOL,"family_id":family_id,"previous_id":body.previous_id,"revision":body.revision,
                    "request_fingerprint":fingerprint,"owner_identity_version":user.identity_version,
                    "definition_id":definition["id"],"definition_version":definition["version"],
                    "definition_digest":stable_id(definition),"definition_snapshot":definition,"source_node_id":node["id"],
                    "node_digest":stable_id(node),"node_snapshot":node,"output_schema_digest":digest,
                    "output_schema_snapshot":node["output_schema"],"spec":spec.model_dump(),"reason":body.reason}
                values["mapping_digest"] = stable_id(values)
                self.store._create(c,MAPPINGS,{**values,"revoked":False,"revoked_at":None,"revoked_reason":None},
                                   user,"private",None,identifier)
        return self.get(user,identifier)

    def revoke(self,user,identifier,request):
        require_user_control()
        body = MappingRevoke.model_validate(request.model_dump() if isinstance(request,MappingRevoke) else request)
        with self.store._transaction() as c:
            authority_mutation_guard(self.store,c,user)
            user = active_principal(self.store,c,user,lock=True)
            lock_key(self.store,c,identifier)
            row = self._owned(c,user,identifier,lock=True)
            if row["version"] != body.version:raise ConflictError("映射控制版本已经变化。")
            if not row["revoked"]:
                row = self.store._update(c,row,user,{"revoked":True,"revoked_at":utc_now(),"revoked_reason":body.reason},body.version)
            result = self._metadata(row)
        with self.store._read_snapshot() as c:active_principal(self.store,c,user)
        return result

    def validate_for_new_execution(self,user,identifier):
        """Internal config validation only; caller still admits task/grant/tools."""
        with self.store._transaction() as c:
            return self._validate_for_new_execution_in_connection(c,user,identifier)

    def _validate_for_new_execution_in_connection(self,c,user,identifier):
        """Same current checks without opening a second Store transaction."""
        authority_admission_guard(self.store,c,user.tenant_id)
        user = active_principal(self.store,c,user)
        row = self._owned(c,user,identifier,epoch=True)
        spec = self._integrity(row)
        if row["revoked"]:raise AccessError("映射已撤销。")
        if self._head(c,user,row["family_id"])["id"] != row["id"]:
            raise ConflictError("新准备须选用当前映射发布头；既有流程仍使用其固定版本。")
        definition,node,digest = self._template(c,user,row["definition_id"],row["source_node_id"],lock=True)
        if (stable_id(definition) != row["definition_digest"] or stable_id(node) != row["node_digest"]
                or digest != row["output_schema_digest"]):raise ConflictError("新执行必须使用当前完全匹配的模板发布版。")
        self._fixed_references(c,user,spec)
        return json.loads(self.store._json(row))

    def check_pinned_instance(self,user,identifier,process_id,*,for_execution=False):
        """Read actual instance snapshot, never adopt a mapping or execute a task."""
        with self.store._transaction() as c:
            authority_admission_guard(self.store,c,user.tenant_id)
            user = active_principal(self.store,c,user)
            row = self._owned(c,user,identifier,epoch=True)
            spec = self._integrity(row)
            process = self.store._get(ReadProjection(c),"enterprise_processes",process_id,user)
            ProcessService(self.store,None)._access(ReadProjection(c),process,user)
            if (process["owner_id"] != user.user_id or process.get("definition_id") != row["definition_id"]
                    or stable_id(process.get("definition_snapshot")) != row["definition_digest"]):
                raise AccessError("当前流程没有匹配的本人冻结模板快照。")
            self._fixed_references(c,user,spec)
            if for_execution and row["revoked"]:
                raise AccessError("映射已撤销，不能据其准备新业务执行。")
            return json.loads(self.store._json(row))
