"""Actual Process adoption and current execution context, without model dispatch."""
import json

from hive.enterprise.proposal_config import ProposalMappingConfig
from hive.enterprise.proposal_tasks import (
    PROPOSAL_TASK_FIELDS,
    DelegationPlan,
    ProposalTaskService,
    build_proposal_task_request,
    proposal_plan,
    require_prepared_task_read,
)
from hive.enterprise.records import lock_key, stable_id
from hive.enterprise.revenue_base import ReadProjection
from hive.enterprise.tool_invocation import require_user_control
from hive.enterprise.tool_read_access import EVENT_TAG, MARKER, POINTER, ROOT_FIELD, require_task_read
from hive.identity import active_principal
from hive.store import AccessError, ConflictError, utc_now

ADOPTIONS = "enterprise_proposal_adoptions"
PROTOCOL = "enterprise_proposal_adoption_v1"
EVENT = "enterprise.proposal.adopted"
CONTROL_EPOCH = "enterprise_proposal_control_epoch"
FIELDS = ("protocol","process_id","node_id","root_task_id","plan_digest","mapping_id","mapping_digest",
    "definition_digest","record_id","snapshot_version","owner_user_id","owner_identity_version",
    "delegation_id","delegation_epoch","grant_id","provider_id","goal_version","policy_version",
    "adopted_control_epoch","adopted_at")


def _same(a,b):return stable_id(a)==stable_id(b)


def adoption_id(user,task_id):
    return stable_id(user.tenant_id,user.user_id,"enterprise-proposal-adoption",task_id)


def _get(store,c,kind,identifier,user):return store._get(ReadProjection(c),kind,identifier,user)


def _never_executed(c,task,*,initial=True):
    fields = ("step","tokens_used","tokens_reserved","faults","total_steps_used")
    if (task.get("status")!="paused" or any(type(task.get(key,0))is not int or task.get(key,0)!=0 for key in fields)
            or type(task.get("lease_epoch",0))is not int or (initial and task.get("lease_epoch",0)!=0)
            or not _same(task.get("lease_until",0),0)
            or any(type(task.get(k,1))is not int or task.get(k,1)!=1 for k in ("goal_version","policy_version"))
            or type(task.get(CONTROL_EPOCH,0))is not int or task.get(CONTROL_EPOCH,0)<0):
        raise ConflictError("仅可采用暂停且从未执行的准备任务。")
    for kind in ("decisions","operations","reservations","contributions","artifacts"):
        if c.execute("SELECT id FROM documents WHERE kind=? AND tenant_id=? AND task_id=? LIMIT 1",
                     (kind,task["tenant_id"],task["id"])).fetchone():
            raise ConflictError("准备任务已有实际执行记录，不能重新采用。")


def _event_payload(binding):
    result={"protocol":PROTOCOL,"adoption_id":binding["id"],"adoption_digest":stable_id({k:binding[k]for k in FIELDS})}
    result[EVENT_TAG]={"root_id":binding[ROOT_FIELD],"delegation_id":binding[POINTER],"protocol":binding[MARKER]}
    return result


def _binding_unchecked(store,c,user,task,process=None):
    from hive.enterprise.processes import PROCESSES, ProcessService
    identifier=adoption_id(user,task["id"])
    row=ReadProjection(c).execute("SELECT id FROM documents WHERE kind=? AND tenant_id=? AND id=?",
        (ADOPTIONS,user.tenant_id,identifier)).fetchone()
    if row is None:
        if task.get("enterprise_proposal_adoption_id") or task.get("enterprise_process_id"):
            raise AccessError("准备任务缺少真实流程采用记录。")
        return None
    binding=_get(store,c,ADOPTIONS,identifier,user)
    process=process or _get(store,c,PROCESSES,binding["process_id"],user)
    ProcessService(store,None)._access(ReadProjection(c),process,user)
    plan=task["enterprise_proposal_plan"]
    expected={"protocol":PROTOCOL,"root_task_id":task["id"],"plan_digest":task["enterprise_proposal_plan_digest"],
        "node_id":plan["source_node_id"],
        "mapping_id":plan["mapping_id"],"mapping_digest":plan["mapping_digest"],"definition_digest":plan["definition_digest"],
        "record_id":plan["record_id"],"snapshot_version":plan["record_version"],"owner_user_id":user.user_id,
        "owner_identity_version":user.identity_version,"delegation_id":task[POINTER],"grant_id":task.get("grant_id"),
        "provider_id":task.get("provider_id"),"goal_version":task.get("goal_version",1),"policy_version":task.get("policy_version",1)}
    if (binding["scope"]!="private" or binding["task_id"]!=task["id"] or binding["owner_id"]!=user.user_id
            or process["owner_id"]!=user.user_id or process["scope"]!="private"
            or any(not _same(binding.get(k),v)for k,v in expected.items())
            or binding["process_id"]!=process["id"] or task.get("enterprise_proposal_adoption_id")!=identifier
            or task.get("enterprise_process_id")!=process["id"] or task.get("enterprise_process_node_id")!=binding["node_id"]
            or process.get("prepared_ai_tasks",{}).get(binding["node_id"])!=task["id"]
            or process.get("proposal_adoption_ids",{}).get(binding["node_id"])!=identifier
            or process.get("record_id")!=plan["record_id"] or process.get("snapshot_version")!=plan["record_version"]
            or not _same(process.get("snapshot"),plan["record_snapshot"].get("values",{}))
            or not _same(process.get("schema_snapshot"),plan["record_snapshot"].get("schema_snapshot",[]))
            or process.get("definition_id")!=plan["definition_id"] or process.get("definition_version")!=plan["definition_version"]
            or stable_id(process.get("definition_snapshot"))!=plan["definition_digest"]
            or any(type(binding.get(k))is not int or binding[k]<0 for k in
                ("owner_identity_version","delegation_epoch","adopted_control_epoch","goal_version","policy_version"))):
        raise AccessError("真实流程、任务及冻结输入的双向采用依据不一致。")
    events=list(ReadProjection(c).execute("SELECT * FROM events WHERE tenant_id=? AND source_kind=? AND source_id=? AND event_type=?",
        (user.tenant_id,ADOPTIONS,identifier,EVENT)))
    if (len(events)!=1 or events[0]["task_id"]!=task["id"] or events[0]["owner_id"]!=user.user_id
            or events[0]["scope"]!="private" or not _same(json.loads(events[0]["payload"]),_event_payload(binding))):
        raise AccessError("流程采用缺少实际同事务事件。")
    return {"adoption":binding,"process":process}


def _binding(store,c,user,task,process=None):
    try:return _binding_unchecked(store,c,user,task,process)
    except (KeyError,TypeError,ValueError) as error:
        if isinstance(error,(AccessError,ConflictError)):raise
        raise AccessError("真实流程采用依据当前不完整。") from None


def prepare_adoptions(store,c,user,body,record,definition):
    """Validate all selections before creating the process or changing a task."""
    require_user_control()
    user=active_principal(store,c,user)
    if record["owner_id"]!=user.user_id or record["scope"]!="private":
        raise AccessError("业务提案采用只接受本人私有输入。")
    if len(set(body.prepared_ai_tasks.values()))!=len(body.prepared_ai_tasks):
        raise ConflictError("一个准备任务不能被多个流程节点采用。")
    graph={node["id"]:node for node in definition["nodes"]}
    result=[]
    for node_id,identifier in sorted(body.prepared_ai_tasks.items()):
        if node_id not in graph or graph[node_id]["type"]!="ai":raise ValueError("准备任务须绑定实际AI节点。")
        task=store._get(c,"tasks",identifier,user,write=True)
        _never_executed(c,task)
        snapshot=require_task_read(store,c,user,identifier)
        if snapshot is None or snapshot["root_task_id"]!=identifier:raise AccessError("准备任务没有正式私有根委托。")
        if task.get("enterprise_proposal_state")!="prepared" or _binding(store,c,user,task) is not None:
            raise ConflictError("此准备任务已经被实际流程采用。")
        plan=require_prepared_task_read(store,c,user,task,snapshot["delegation"])
        if plan is None:raise AccessError("流程任务缺少真实准备输入。")
        mapping=ProposalMappingConfig(store)._validate_for_new_execution_in_connection(c,user,plan["mapping_id"])
        if (mapping["definition_id"]!=definition["id"] or mapping["source_node_id"]!=node_id
                or mapping["definition_digest"]!=stable_id(definition)
                or not _same(plan,proposal_plan(mapping,record,user))
                or task.get("grant_id")!=body.grant_id or task.get("provider_id")!=body.provider_id):
            raise ConflictError("所选准备任务不匹配当前节点、业务版本或明确授权。")
        request=build_proposal_task_request(mapping,record,grant_id=body.grant_id,provider_id=body.provider_id)
        if any(not _same(task.get(k),v)for k,v in request.model_dump(exclude={"scope","start_paused"}).items()):
            raise ConflictError("准备任务的实际强目标或Schema与冻结输入不一致。")
        delegation=snapshot["delegation"]
        plan_dto=DelegationPlan.model_validate({**{key:delegation[key]for key in DelegationPlan.model_fields if key in delegation},
            "review_definition_id":(delegation.get("review_binding")or{}).get("id")})
        ProposalTaskService(store)._check_plan_resources(c,user,mapping,plan_dto)
        if graph[node_id].get("mode","hybrid")!="colony" and not delegation.get("allow_descendants"):
            raise AccessError("实际独立核验需要当前子任务权限。")
        result.append((node_id,task,delegation))
    return result


def commit_adoptions(store,c,user,process,selections):
    require_user_control()
    identifiers={}
    for node_id,task,delegation in selections:
        identifier=adoption_id(user,task["id"])
        lock_key(store,c,identifier)
        if ReadProjection(c).execute("SELECT id FROM documents WHERE kind=? AND id=?",(ADOPTIONS,identifier)).fetchone():
            raise ConflictError("此准备任务已经被实际流程采用。")
        plan=task["enterprise_proposal_plan"]
        values={"protocol":PROTOCOL,"process_id":process["id"],"node_id":node_id,"root_task_id":task["id"],
            "plan_digest":task["enterprise_proposal_plan_digest"],"mapping_id":plan["mapping_id"],
            "mapping_digest":plan["mapping_digest"],"definition_digest":plan["definition_digest"],
            "record_id":plan["record_id"],"snapshot_version":plan["record_version"],"owner_user_id":user.user_id,
            "owner_identity_version":user.identity_version,"delegation_id":delegation["id"],
            "delegation_epoch":delegation["authority_epoch"],"grant_id":task["grant_id"],"provider_id":task["provider_id"],
            "goal_version":task.get("goal_version",1),"policy_version":task.get("policy_version",1),
            "adopted_control_epoch":task.get(CONTROL_EPOCH,0),"adopted_at":utc_now()}
        binding=store._create(c,ADOPTIONS,values,user,"private",task["id"],identifier)
        store._update(c,task,user,{"enterprise_proposal_adoption_id":identifier,"enterprise_process_id":process["id"],
            "enterprise_process_node_id":node_id,"enterprise_proposal_state":"adopted"},task["version"])
        store._event(c,user,task["id"],EVENT,{key:value for key,value in _event_payload(binding).items()if key!=EVENT_TAG},
            scope="private",owner_id=user.user_id,source_kind=ADOPTIONS,source_id=identifier)
        identifiers[node_id]=identifier
    return store._update(c,process,user,{"proposal_adoption_ids":identifiers},process["version"])


def _authority(store,c,user,root,bound):
    from hive.enterprise.processes import ProcessService
    process,adoption=bound["process"],bound["adoption"]
    snapshot=require_task_read(store,c,user,root["id"])
    if (snapshot is None or not _same(snapshot["delegation"].get("authority_epoch"),adoption["delegation_epoch"])
            or not _same(snapshot["delegation"].get("owner_identity_version"),user.identity_version)):
        raise AccessError("流程采用时的实际委托代际已经变化。")
    mapping=ProposalMappingConfig(store)._owned(c,user,root["enterprise_proposal_plan"]["mapping_id"],epoch=True)
    spec=ProposalMappingConfig(store)._integrity(mapping)
    if mapping["revoked"]:raise AccessError("已撤销映射不能继续执行。")
    ProposalMappingConfig(store)._fixed_references(c,user,spec)
    if (process.get("grant_id")!=root.get("grant_id") or process.get("provider_id")!=root.get("provider_id")):
        raise AccessError("流程和准备任务的实际执行授权不一致。")
    service=ProcessService(store,None)
    service._bound_record(ReadProjection(c),process)
    service._authority(ReadProjection(c),process,user)
    provider=_get(store,c,"providers",root["provider_id"],user)
    if not provider.get("enabled",True):raise AccessError("采用的实际模型连接已停用。")
    return {**bound,"root":root,"user":user,"mapping":mapping,"delegation":snapshot["delegation"]}


def _actual_chain(store,c,user,task):
    current=_get(store,c,"tasks",task["id"],user)
    root=current;seen=set();chain=[current]
    while root.get("parent_id"):
        if root["id"]in seen:raise AccessError("任务实际父链包含循环。")
        seen.add(root["id"])
        parent=_get(store,c,"tasks",root["parent_id"],user)
        chain.append(parent)
        root=parent
    return current,root,chain


def proposal_execution_context(store,c,user,task,*,require_model_phase=False):
    """Current facts on the caller's fenced transaction, never an effect ticket."""
    user=active_principal(store,c,user)
    current,root,chain=_actual_chain(store,c,user,task)
    if not any(key in root for key in PROPOSAL_TASK_FIELDS):return None
    if any(not _same(current.get(k,0),task.get(k,0))for k in ("lease_epoch","goal_version","policy_version")):
        raise AccessError("原任务执行代际已经变化。")
    for index,node in enumerate(chain):
        if (node["owner_id"]!=user.user_id or node["scope"]!="private"
                or node.get("grant_id")!=root.get("grant_id") or node.get("provider_id")!=root.get("provider_id")
                or any(type(node.get(k,1))is not int or node.get(k,1)<1 for k in ("goal_version","policy_version"))
                or (index+1<len(chain) and (node.get("root_id")!=root["id"]
                    or not _same(node.get("parent_goal_version"),chain[index+1].get("goal_version",1))))):
            raise AccessError("准备任务的实际私有子树或执行授权不一致。")
    bound=_binding(store,c,user,root)
    if bound is None:raise AccessError("准备任务尚未被真实流程采用。")
    process,adoption=bound["process"],bound["adoption"]
    if (process.get("current_node")!=adoption["node_id"] or process.get("ai_task_id")!=root["id"]
            or process.get("status")not in {"waiting_ai","waiting_proposal","blocked"}):
        raise AccessError("此准备任务不是实际流程当前AI节点。")
    context=_authority(store,c,user,root,bound)
    if require_model_phase and (root.get("enterprise_proposal_state")!="modeling"
            or process["status"]!="waiting_ai" or current["status"]in {"completed","failed","cancelled"}
            or root["status"]in {"completed","failed","cancelled"}
            or any(parent["status"]in {"paused","blocked","completed","failed","cancelled","waiting_proposal"}for parent in chain[1:])):
        raise AccessError("当前流程阶段不能执行生成模型。")
    return {**context,"task":current}


def validate_publication_adoption(store,c,user,task):
    """Historical adoption proof, without current-node or execution permission.

    Uses the unchanged private task history ACL, frozen plan, actual process
    pointers and exact adoption event. It grants no new model or business work.
    """
    user=active_principal(store,c,user)
    _,root,_=_actual_chain(store,c,user,task)
    if not any(key in root for key in PROPOSAL_TASK_FIELDS):return None
    snapshot=require_task_read(store,c,user,root["id"])
    if snapshot is None:raise AccessError("历史准备产物缺少真实任务保护依据。")
    require_prepared_task_read(store,c,user,root,snapshot["delegation"])
    bound=_binding(store,c,user,root)
    if bound is None:raise AccessError("历史准备产物没有实际流程采用记录。")
    return bound["adoption"]


def activate_prepared(store,c,user,process):
    identifier=process.get("prepared_ai_tasks",{}).get(process["current_node"])
    if not identifier:return None
    task=store._get(c,"tasks",identifier,user,write=True)
    bound=_binding(store,c,user,task,process)
    if bound is None:raise AccessError("当前节点没有真实采用依据。")
    _authority(store,c,user,task,bound)
    _never_executed(c,task,initial=False)
    stopped=task.get(CONTROL_EPOCH,0)!=bound["adoption"]["adopted_control_epoch"]
    task=store._update(c,task,user,{"enterprise_proposal_state":"modeling"},task["version"])
    return task,not stopped


def adoption_projection(store,c,user,task):
    if not any(key in task for key in PROPOSAL_TASK_FIELDS):return {"adopted":False,"runnable":False}
    bound=_binding(store,c,user,task)
    if bound is None:return {"adopted":False,"runnable":False}
    try:
        proposal_execution_context(store,c,user,task,require_model_phase=True)
        runnable=task["status"]in {"queued","running","waiting_children","waiting_dependencies"}
    except (AccessError,ConflictError):runnable=False
    return {"adopted":True,"runnable":runnable,"adoption_id":bound["adoption"]["id"],"process_id":bound["process"]["id"]}


def validate_process_adoptions(store,c,user,process):
    for identifier in process.get("prepared_ai_tasks",{}).values():
        task=_get(store,c,"tasks",identifier,user)
        if _binding(store,c,user,task,process)is None:raise AccessError("实际流程的准备任务没有完整采用记录。")
