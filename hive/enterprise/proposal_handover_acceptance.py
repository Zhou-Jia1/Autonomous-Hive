"""Explicit owner acceptance of an approved proposal, never domain application."""
from contextvars import ContextVar
from datetime import datetime
from typing import Literal

from fastapi import Depends
from pydantic import Field

from hive.enterprise.artifact_proofs import read_verified_artifact
from hive.enterprise.proposal_adoption import validate_publication_adoption
from hive.enterprise.proposal_config import ProposalMappingConfig
from hive.enterprise.proposal_tasks import PREPARE_PROTOCOL
from hive.enterprise.records import lock_key, stable_id
from hive.enterprise.revenue_base import ReadProjection
from hive.enterprise.supplier_governance_base import SupplierGovernanceBase
from hive.enterprise.tool_invocation import require_user_control
from hive.enterprise.tool_models import ID, SHA, StrictContract, Text
from hive.enterprise.tool_read_access import (
    EVENT_TAG,
    MARKER,
    POINTER,
    ROOT_FIELD,
    authority_admission_guard,
    authority_mutation_guard,
    require_task_read,
)
from hive.enterprise.tool_review_context import review_origin, user_review_scope
from hive.identity import active_principal
from hive.store import AccessError, ConflictError, utc_now

ACCEPTANCES = "enterprise_proposal_handover_acceptances"
PROTOCOL = "enterprise_proposal_handover_acceptance_v1"
TASK_POINTER = "enterprise_proposal_handover_acceptance_id"
EVENT = "enterprise.proposal.handover.accepted"
PREFIX = "/api/enterprise/proposal-tasks"
_CREATING = ContextVar("proposal_handover_acceptance_creation",default=None)


class HandoverAccept(StrictContract):
    task_version: int = Field(ge=1)
    proposal_version: int = Field(ge=1)
    parent_version: int = Field(ge=1)
    control_epoch: int = Field(ge=0)
    basis_digest: SHA
    acceptance: Literal["approved_proposal_handover"]
    reason: Text
    idempotency_key: ID


def _get(store,c,kind,identifier,user):
    return store._get(ReadProjection(c),kind,identifier,user)


def _id(user,task_id):
    return stable_id(PROTOCOL,user.tenant_id,user.user_id,task_id)


def require_creation_scope(store,c,user,scope,task_id,identifier,fields):
    """Only the actual authenticated acceptance transaction can append a row."""
    require_user_control()
    expected=(id(store),id(c),user.tenant_id,user.user_id,user.identity_version,
        scope,task_id,identifier,stable_id(fields))
    if _CREATING.get()!=expected:
        raise AccessError("交接验收记录只能由当前本人认证控制面在原事务创建。")


def _root(store,c,user,task_id):
    task=_get(store,c,"tasks",task_id,user)
    access=require_task_read(store,ReadProjection(c),user,task_id)
    if (access is None or access["root_task_id"]!=task_id or task.get("parent_id")
            or task["scope"]!="private" or task["owner_id"]!=user.user_id
            or task.get("enterprise_proposal_prepare_protocol")!=PREPARE_PROTOCOL):
        raise AccessError("交接验收仅适用于当前本人的实际私有准备主任务。")
    return task,access


def _basis(store,c,user,task,*,historical=False):
    from hive.enterprise.processes import ProcessService
    from hive.enterprise.proposal_worker import _context, _proposal

    user=active_principal(store,c,user)
    task,access=_root(store,c,user,task["id"])
    if task.get("enterprise_proposal_state")!="approved_handover":
        raise ConflictError("当前任务没有已批准的提案交接。")
    if historical:
        proof=read_verified_artifact(store,ReadProjection(c),user,task["id"],task["verified_artifact"])
        adoption=validate_publication_adoption(store,ReadProjection(c),user,task)
        if adoption is None:raise AccessError("交接缺少实际历史采用依据。")
        config=ProposalMappingConfig(store)
        mapping=config._owned(ReadProjection(c),user,task["enterprise_proposal_plan"]["mapping_id"],epoch=True)
        config._integrity(mapping)
        parent=_get(store,c,"enterprise_processes",adoption["process_id"],user)
        context={"user":user,"adoption":adoption,"process":parent,"mapping":mapping,"delegation":access["delegation"]}
    else:
        user,task,context,proof=_context(store,c,user,task)
        adoption,parent=context["adoption"],context["process"]
    row=_proposal(store,c,user,task,context,proof)
    if (row["status"]!="approved_handover" or row.get("pending") is not None
            or [item["phase"]for item in row["history"]]!=["preview","create","attach","submit"]):
        raise ConflictError("交接必须保留四项真实原始工具步骤。")
    base=SupplierGovernanceBase(store)
    source=base.record(ReadProjection(c),user,row["source_id"])
    base.context(ReadProjection(c),user,record_ids=[source["id"]])
    review,actors=base.approved(ReadProjection(c),user,source)
    ProcessService(store,None)._access(ReadProjection(c),review,user)
    binding=access["delegation"].get("review_binding") or {}
    if (not actors or review["id"]!=row["review_process_id"] or source.get("last_process_id")!=review["id"]
            or review.get("execution_origin",{}).get("operation_id")!=row["review_operation_id"]
            or review.get("definition_id")!=binding.get("id")
            or review.get("definition_version")!=binding.get("version")
            or stable_id(review.get("definition_snapshot"))!=binding.get("digest")):
        raise AccessError("交接的原人工审核或固定定义依据不一致。")
    material=base.materials.get_locked(ReadProjection(c),user,row["material_id"])
    base.verify_materials(ReadProjection(c),user,source,selected=material["id"],
        expected={key:material[key]for key in ("id","sha256","bytes","version")})
    artifact=_get(store,c,"artifacts",proof.artifact_id,user)
    return {"task":task,"artifact":artifact,"proof":proof,"proposal":row,"adoption":adoption,
        "parent":parent,"source":source,"review":review,"material":material}


def _pins(basis):
    task,row,proof=basis["task"],basis["proposal"],basis["proof"]
    adoption,source,review,material=basis["adoption"],basis["source"],basis["review"],basis["material"]
    return {"root_task_id":task["id"],"adoption_id":adoption["id"],"parent_process_id":basis["parent"]["id"],
        "node_id":adoption["node_id"],"plan_digest":task["enterprise_proposal_plan_digest"],
        "goal_version":task["goal_version"],"policy_version":task["policy_version"],
        "owner_identity_version":adoption["owner_identity_version"],"delegation_id":adoption["delegation_id"],
        "delegation_epoch":adoption["delegation_epoch"],"mapping_id":adoption["mapping_id"],
        "mapping_digest":adoption["mapping_digest"],"artifact_id":proof.artifact_id,
        "artifact_version":proof.artifact_version,"publication_id":proof.publication_id,
        "publication_digest":proof.publication_digest,"output_digest":proof.output_digest,"schema_digest":proof.schema_digest,
        "proposal_id":row["id"],"history_digest":stable_id(row["history"]),"source_id":source["id"],
        "source_values_digest":stable_id(source["values"]),"source_schema_digest":stable_id(source["schema_snapshot"]),
        "review_process_id":review["id"],"review_digest":stable_id(review),
        "material_id":material["id"],"material_sha256":material["sha256"],"material_bytes":material["bytes"],
        "material_version":material["version"],"acceptance":"approved_proposal_handover","domain_application_proven":False}


def _preview_digest(basis):
    return stable_id({**_pins(basis),"task_version":basis["task"]["version"],
        "proposal_version":basis["proposal"]["version"],"parent_version":basis["parent"]["version"],
        "source_version":basis["source"]["version"],"control_epoch":basis["task"].get("enterprise_proposal_control_epoch",0)})


def _event(row,task):
    return {"acceptance_id":row["id"],"root_task_id":task["id"],"pins_digest":row["pins_digest"],
        "request_digest":row["request_digest"],"basis_digest":row["basis_digest"],"accepted_by":row["accepted_by"],
        "accepted_at":row.get("accepted_at"),"reason_digest":stable_id(row.get("reason")),
        "authenticated_origin":row["authenticated_origin"],"domain_application_proven":False,
        EVENT_TAG:{"root_id":task[ROOT_FIELD],"delegation_id":task[POINTER],"protocol":task[MARKER]}}


def accepted_handover_basis(store,c,user,task):
    """Historical accepted fact with current ACL; never an execution ticket."""
    user=active_principal(store,c,user)
    task,_=_root(store,c,user,task["id"])
    identifier=_id(user,task["id"])
    found=ReadProjection(c).execute("SELECT id FROM documents WHERE kind=? AND id=? AND tenant_id=?",
        (ACCEPTANCES,identifier,user.tenant_id)).fetchone()
    if not found:
        if task.get(TASK_POINTER):raise AccessError("交接验收指针缺少实际记录。")
        return None
    basis=_basis(store,c,user,task,historical=True)
    row=_get(store,c,ACCEPTANCES,identifier,user)
    origin=row.get("authenticated_origin") or {}
    pins=_pins(basis)
    if (task.get(TASK_POINTER)!=identifier or task["status"]!="completed" or task.get("memory_pending") is not False
            or row.get("protocol")!=PROTOCOL or row["version"]!=1 or row["scope"]!="private"
            or row["owner_id"]!=user.user_id or row["task_id"]!=task["id"]
            or row.get("accepted_by")!=user.user_id or row.get("pins_digest")!=stable_id(pins)
            or any(stable_id(row.get(key))!=stable_id(value)for key,value in pins.items())
            or origin!={"channel":"authenticated_user_review","actor_id":user.user_id,"identity_version":user.identity_version}):
        raise AccessError("交接验收的实际任务、身份或冻结依据不一致。")
    try:
        if datetime.fromisoformat(row["accepted_at"]).tzinfo is None:raise ValueError("missing timezone")
    except (KeyError,TypeError,ValueError):raise AccessError("交接验收时间证明不完整。") from None
    import json
    events=list(ReadProjection(c).execute("SELECT * FROM events WHERE tenant_id=? AND source_kind=? AND source_id=? AND event_type=?",
        (user.tenant_id,ACCEPTANCES,identifier,EVENT)))
    if (len(events)!=1 or events[0]["owner_id"]!=user.user_id or events[0]["scope"]!="private"
            or events[0]["task_id"]!=task["id"] or stable_id(json.loads(events[0]["payload"]))!=stable_id(_event(row,task))):
        raise AccessError("交接验收缺少实际同事务认证事件。")
    return {**basis,"acceptance":row}


class HandoverAcceptanceService:
    def __init__(self,store):self.store=store

    def _view(self,c,user,identifier):
        task,_=_root(self.store,c,user,identifier)
        accepted=accepted_handover_basis(self.store,c,user,task)
        result={"task_id":identifier,"task_version":task["version"],"task_status":task["status"],
            "proposal_state":task.get("enterprise_proposal_state"),"control_epoch":task.get("enterprise_proposal_control_epoch",0),
            "available":False,"accepted":False,"status":"not_available","domain_application_proven":False,"reason_codes":[]}
        if accepted:
            basis=accepted
            result.update(accepted=True,status="accepted_handover",acceptance_id=basis["acceptance"]["id"],
                basis_digest=basis["acceptance"]["basis_digest"])
        elif task.get("enterprise_proposal_state")!="approved_handover":
            result["reason_codes"]=["not_approved_handover"]
            return result
        elif task["status"]!="waiting_proposal" or task.get("lease_until",0)>0:
            result["status"]="approved_handover"
            result["reason_codes"]=["task_not_waiting_for_handover"]
            return result
        else:
            basis=_basis(self.store,c,user,task)
            result.update(available=True,status="approved_handover",basis_digest=_preview_digest(basis))
        result.update(proposal_id=basis["proposal"]["id"],proposal_version=basis["proposal"]["version"],
            parent_process_id=basis["parent"]["id"],parent_version=basis["parent"]["version"],node_id=basis["adoption"]["node_id"],
            source_id=basis["source"]["id"],source_version=basis["source"]["version"],
            review_process_id=basis["review"]["id"],review_version=basis["review"]["version"],publication_id=basis["proof"].publication_id,
            material={key:basis["material"][key]for key in ("id","name","sha256","bytes","version")})
        return result

    def _read(self,user,task_id):
        with self.store._read_snapshot() as c:
            authority_admission_guard(self.store,c,user.tenant_id)
            return self._view(c,active_principal(self.store,c,user),task_id)

    def get(self,user,task_id):
        require_user_control()
        self._read(user,task_id)
        return self._read(user,task_id)

    def accept(self,user,task_id,request):
        require_user_control()
        body=HandoverAccept.model_validate(request.model_dump()if isinstance(request,HandoverAccept)else request)
        with self.store._transaction() as c:
            authority_mutation_guard(self.store,c,user)
            user=active_principal(self.store,c,user,lock=True)
            origin=review_origin(user)
            if origin.get("channel")!="authenticated_user_review":
                raise AccessError("交接须由当前本人认证控制面明确验收。")
            task,_=_root(self.store,c,user,task_id)
            identifier=_id(user,task_id)
            lock_key(self.store,c,identifier)
            found=ReadProjection(c).execute("SELECT id FROM documents WHERE kind=? AND id=? AND tenant_id=?",
                (ACCEPTANCES,identifier,user.tenant_id)).fetchone()
            request_digest=stable_id(body.model_dump())
            if found:
                basis=accepted_handover_basis(self.store,c,user,task)
                if basis["acceptance"]["request_digest"]!=request_digest:
                    raise ConflictError("此交接已有不同的原验收请求，请按原正文与原键核对。")
            else:
                basis=_basis(self.store,c,user,task)
                # Preserve the existing Process record -> process -> task order
                # under the entry exclusive authority fence before writes.
                self.store._get(c,"enterprise_records",basis["parent"]["record_id"],user)
                self.store._get(c,"enterprise_processes",basis["parent"]["id"],user)
                task=self.store._get(c,"tasks",task_id,user,write=True)
                self.store._get(c,"enterprise_tool_proposals",basis["proposal"]["id"],user)
                self.store._get(c,"enterprise_records",basis["source"]["id"],user)
                basis=_basis(self.store,c,user,task)
                if (task["status"]!="waiting_proposal" or task.get("lease_until",0)>0
                        or task["version"]!=body.task_version or basis["proposal"]["version"]!=body.proposal_version
                        or basis["parent"]["version"]!=body.parent_version
                        or task.get("enterprise_proposal_control_epoch",0)!=body.control_epoch
                        or _preview_digest(basis)!=body.basis_digest):
                    raise ConflictError("交接依据、版本或停止代际已变化，请重新核对。")
                pins=_pins(basis)
                data={"protocol":PROTOCOL,**pins,"pins_digest":stable_id(pins),"basis_digest":body.basis_digest,
                    "request_digest":request_digest,"accepted_by":user.user_id,"accepted_at":utc_now(),
                    "authenticated_origin":origin,"reason":body.reason}
                token=_CREATING.set((id(self.store),id(c),user.tenant_id,user.user_id,user.identity_version,
                    "private",task_id,identifier,stable_id(data)))
                try:row=self.store._create(c,ACCEPTANCES,data,user,"private",task_id,identifier,trusted=True)
                finally:_CREATING.reset(token)
                task=self.store._update(c,task,user,{TASK_POINTER:identifier,"status":"completed","memory_pending":False,
                    "lease_until":0,"error":None,"blocked_reason":None},task["version"])
                payload=_event(row,task)
                payload.pop(EVENT_TAG)  # Store alone derives the event's protected task label.
                self.store._event(c,user,task_id,EVENT,payload,scope="private",owner_id=user.user_id,
                    source_kind=ACCEPTANCES,source_id=identifier)
                accepted_handover_basis(self.store,c,user,task)
        return self.get(user,task_id)


def install_handover_acceptance_routes(app,store,principal):
    service=HandoverAcceptanceService(store)
    @app.get(PREFIX+"/{task_id}/handover")
    def preview(task_id:str,user=Depends(principal)):
        return service.get(user,task_id)
    @app.post(PREFIX+"/{task_id}/handover/accept")
    def accept(task_id:str,body:HandoverAccept,user=Depends(principal)):
        with user_review_scope(user):
            return service.accept(user,task_id,body)
    return service
