"""Real private draft inputs, authenticated adoption and durable queueing."""
import hashlib
import uuid
from concurrent.futures import ThreadPoolExecutor

import pytest
from test_enterprise_proposal_config import config_case as config_fixture
from test_enterprise_proposal_tasks import (  # noqa: F401
    decimal_case,
    decimal_pg_url,
    forbidden_model,
    preparation,
    prepared,
    supplier_context,
)
from test_enterprise_proposal_tasks import prepare_case as prepare_fixture

from hive.enterprise.processes import PROCESSES, ProcessStart
from hive.enterprise.records import stable_id
from hive.store import AccessError

config_case = config_fixture
prepare_case = prepare_fixture
ADOPTIONS = "enterprise_proposal_adoptions"
PREFIX = "/api/enterprise/processes"


@pytest.fixture
def adoption_case(prepare_case):
    c = prepare_case
    c.input = c.records.create(c.user,{"object_key":"purchase_request","title":"全新私有草稿输入",
        "scope":"private","values":{"items":"原始采购资料","quantity":1,"unit":"台","budget":"100",
            "currency":"CNY","delivery_date":c.until,"reason":"本人明确使用AI整理提案"},
        "idempotency_key":uuid.uuid4().hex})
    request = preparation(c)
    request.update(record_id=c.input["id"],record_version=c.input["version"])
    c.prepared = prepared(c,request)
    c.processes = c.app.state.enterprise_processes
    yield c


def start_body(c,*,key=None):
    return {"definition_id":c.definition["id"],"record_id":c.input["id"],"grant_id":c.prep_grant["id"],
        "provider_id":c.prep_provider["id"],"idempotency_key":key or uuid.uuid4().hex,
        "prepared_ai_tasks":{"draft":c.prepared["task"]["id"]}}


def started(c,request=None):
    result = c.client.post(PREFIX,json=request or start_body(c))
    assert result.status_code == 200,result.text
    return result.json()


def count(c,kind):
    with c.store._read_snapshot() as connection:
        return connection.execute("SELECT COUNT(*) AS n FROM documents WHERE tenant_id=? AND kind=?",
            (c.user.tenant_id,kind)).fetchone()["n"]


def test_authenticated_start_adopts_actual_task_and_worker_tick_queues_it_without_new_task_or_model(adoption_case,monkeypatch):
    c = adoption_case
    request = start_body(c)
    process = started(c,request)
    assert process["prepared_ai_tasks"] == request["prepared_ai_tasks"] and process["status"] == "dispatching_ai"
    task = c.store.get("tasks",c.prepared["task"]["id"],c.user)
    assert task["enterprise_proposal_state"] == "adopted" and task["status"] == "paused"
    assert task["enterprise_process_id"] == process["id"] and task["enterprise_process_node_id"] == "draft"
    binding = c.store.get(ADOPTIONS,task["enterprise_proposal_adoption_id"],c.user)
    assert binding["scope"] == "private" and binding["task_id"] == task["id"]
    assert binding["process_id"] == process["id"] and binding["plan_digest"] == task["enterprise_proposal_plan_digest"]
    assert c.prepares.get(c.user,task["id"])["adopted"] is True
    assert c.prepares.get(c.user,task["id"])["runnable"] is False
    assert started(c,request)["id"] == process["id"] and count(c,ADOPTIONS) == 1
    def forbidden(*args,**kwargs):raise AssertionError("Prepared node dispatched a second task")
    monkeypatch.setattr(c.processes.runtime,"create_task",forbidden)
    c.processes.tick()
    actual = c.processes.get(c.user,process["id"])
    task = c.store.get("tasks",task["id"],c.user)
    assert actual["status"] == "waiting_ai" and actual["ai_task_id"] == task["id"]
    assert task["status"] == "queued" and task["enterprise_proposal_state"] == "modeling"
    assert c.prepares.get(c.user,task["id"])["runnable"] is True
    assert count(c,"tasks") == count(c,ADOPTIONS) == 1
    c.processes.tick()
    assert count(c,"tasks") == 1


def test_legacy_empty_start_payload_and_hash_remain_exactly_compatible(prepare_case):
    c = prepare_case
    record = c.records.create(c.user,{"object_key":"purchase_request","title":"旧接口兼容草稿","scope":"private",
        "values":{"items":"资料","quantity":1,"unit":"台","budget":"100","currency":"CNY",
                  "delivery_date":c.until,"reason":"仅实际人工审批"},"idempotency_key":uuid.uuid4().hex})
    body = {"definition_id":c.prep_review["id"],"record_id":record["id"],"grant_id":None,"provider_id":None,
        "idempotency_key":uuid.uuid4().hex}
    expected = hashlib.sha256(c.store._json(body).encode()).hexdigest()
    assert ProcessStart.model_validate({**body,"prepared_ai_tasks":{}}).model_dump() == body
    result = c.client.post(PREFIX,json=body)
    assert result.status_code == 200,result.text
    raw = c.store.get(PROCESSES,result.json()["id"],c.user)
    assert raw["request_fingerprint"] == expected
    assert c.client.post(PREFIX,json={**body,"prepared_ai_tasks":{}}).status_code == 200


@pytest.mark.parametrize("mutation",["queued","step","tokens","lease","decision","operation","reservation"])
def test_already_used_or_changed_task_cannot_be_adopted_and_start_has_no_partial_effect(adoption_case,mutation):
    c = adoption_case
    task_id = c.prepared["task"]["id"]
    before = count(c,PROCESSES)
    if mutation in {"queued","step","tokens","lease"}:
        values = {"queued":{"status":"queued"},"step":{"step":1},"tokens":{"tokens_used":1},"lease":{"lease_epoch":1}}
        c.store.update("tasks",task_id,c.user,values[mutation])
    else:
        kind = {"decision":"decisions","operation":"operations","reservation":"reservations"}[mutation]
        c.store.create(kind,{"status":"recorded","purpose":"actual persisted prior execution evidence"},c.user,task_id=task_id)
    result = c.client.post(PREFIX,json=start_body(c))
    assert result.status_code in {403,409},result.text
    assert count(c,ADOPTIONS) == 0 and count(c,PROCESSES) == before
    assert c.records.get(c.user,c.input["id"])["status"] == "draft"
    assert c.store.get("tasks",task_id,c.user)["enterprise_proposal_plan_digest"] == stable_id(c.prepared["plan"])


@pytest.mark.parametrize("mapping",[{"bad:key":"task"},{"draft":123},{f"n{i}":"task" for i in range(101)}])
def test_prepared_node_selection_is_strict_and_bounded_before_start(adoption_case,mapping):
    c = adoption_case
    body = start_body(c)
    body["prepared_ai_tasks"] = mapping
    assert c.client.post(PREFIX,json=body).status_code == 422
    assert count(c,ADOPTIONS) == 0 and c.records.get(c.user,c.input["id"])["status"] == "draft"


def test_competing_processes_cannot_both_claim_one_prepared_task(adoption_case):
    c = adoption_case
    before = count(c,PROCESSES)
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda request:c.client.post(PREFIX,json=request),[start_body(c),start_body(c)]))
    assert sorted(result.status_code for result in results) == [200,409]
    assert count(c,ADOPTIONS) == 1 and count(c,PROCESSES) == before+1


def context(c,task_id=None,*,model=True):
    from hive.enterprise.proposal_adoption import proposal_execution_context
    task=c.store.get("tasks",task_id or c.prepared["task"]["id"],c.user)
    with c.store._read_snapshot() as connection:
        return proposal_execution_context(c.store,connection,c.user,task,require_model_phase=model)


def test_unadopted_prepared_task_and_copied_markers_never_form_model_authority(adoption_case):
    c=adoption_case
    with pytest.raises(AccessError):context(c)
    task=c.prepared["task"]
    c.store.update("tasks",task["id"],c.user,{"enterprise_proposal_state":"modeling",
        "enterprise_process_id":"not-an-actual-process","enterprise_proposal_adoption_id":"fake-adoption",
        "enterprise_process_node_id":"draft"})
    with pytest.raises(AccessError):context(c)
    with pytest.raises(AccessError):c.prepares.get(c.user,task["id"])


def test_real_parent_chain_admits_independent_children_but_never_a_root_id_shortcut(adoption_case):
    c=adoption_case
    from hive.models import TaskCreate
    process=started(c)
    c.processes.tick()
    root=c.store.get("tasks",c.prepared["task"]["id"],c.user)
    child=c.app.state.runtime.create_task(c.user,TaskCreate(title="独立核验子任务",goal="核验当前准备目标",
        grant_id=root["grant_id"],provider_id=root["provider_id"],start_paused=True),
        parent_id=root["id"],root_id=root["id"],parent_goal_version=root["goal_version"],is_verifier=True)
    assert context(c,child["id"])["process"]["id"]==process["id"]
    with pytest.raises(AccessError):
        c.app.state.runtime.create_task(c.user,TaskCreate(title="伪造Root关联",goal="不能凭root_id取得采用权限",
            grant_id=root["grant_id"],provider_id=root["provider_id"],start_paused=True),root_id=root["id"])
    ordinary=c.app.state.runtime.create_task(c.user,TaskCreate(title="普通独立任务",goal="无准备plan的正常历史任务",
        grant_id=root["grant_id"],provider_id=root["provider_id"],start_paused=True))
    assert context(c,ordinary["id"]) is None


def test_adopted_definition_snapshot_survives_new_template_revision_but_revoked_mapping_stops_execution(adoption_case):
    c=adoption_case
    from hive.enterprise.processes import DEFINITIONS
    process=started(c)
    c.processes.tick()
    frozen=c.processes.get(c.user,process["id"])["definition_snapshot"]
    c.store.update(DEFINITIONS,c.definition["id"],c.user,{"nodes":[
        {**c.definition["nodes"][0],"goal":"下一发布版完全不同目标","output_schema":{"type":"object"}},
        *c.definition["nodes"][1:]]})
    assert context(c)["process"]["definition_snapshot"]==frozen
    c.config.revoke(c.user,c.mapping["id"],{"version":c.mapping["version"],"reason":"本人停止后续采用执行"})
    with pytest.raises(AccessError):context(c)
    assert c.prepares.get(c.user,c.prepared["task"]["id"])["adopted"] is True
    assert c.prepares.get(c.user,c.prepared["task"]["id"])["runnable"] is False


@pytest.mark.parametrize("corruption",["task_pointer","process_pointer","binding_event","binding_epoch","malformed_event"])
def test_server_markers_alone_cannot_replace_actual_bidirectional_binding_and_event(adoption_case,corruption):
    c=adoption_case
    process=started(c)
    c.processes.tick()
    task=c.store.get("tasks",c.prepared["task"]["id"],c.user)
    if corruption=="task_pointer":c.store.update("tasks",task["id"],c.user,{"enterprise_process_id":"foreign"})
    elif corruption=="process_pointer":c.store.update(PROCESSES,process["id"],c.user,{"prepared_ai_tasks":{}})
    elif corruption=="binding_epoch":c.store.update(ADOPTIONS,task["enterprise_proposal_adoption_id"],c.user,{"delegation_epoch":99})
    elif corruption=="binding_event":
        with c.store._transaction() as connection:
            connection.execute("DELETE FROM events WHERE source_kind=? AND source_id=? AND event_type=?",
                (ADOPTIONS,task["enterprise_proposal_adoption_id"],"enterprise.proposal.adopted"))
    else:
        with c.store._transaction() as connection:
            connection.execute("UPDATE events SET payload=? WHERE source_kind=? AND source_id=? AND event_type=?",
                ("{invalid-private-content",ADOPTIONS,task["enterprise_proposal_adoption_id"],"enterprise.proposal.adopted"))
    with pytest.raises(AccessError):context(c)


def test_binding_failure_rolls_back_process_record_submission_and_task_adoption(adoption_case,monkeypatch):
    c=adoption_case
    before=count(c,PROCESSES)
    original=c.processes.store._event
    def fail(connection,user,task_id,event,*args,**kwargs):
        if event=="enterprise.proposal.adopted":raise ValueError("Injected actual adoption event failure")
        return original(connection,user,task_id,event,*args,**kwargs)
    monkeypatch.setattr(c.processes.store,"_event",fail)
    assert c.client.post(PREFIX,json=start_body(c)).status_code==422
    assert count(c,PROCESSES)==before and count(c,ADOPTIONS)==0
    assert c.records.get(c.user,c.input["id"])["status"]=="draft"
    assert c.store.get("tasks",c.prepared["task"]["id"],c.user)["enterprise_proposal_state"]=="prepared"


@pytest.mark.parametrize("scope",["private","team"])
def test_nonprepared_actual_subtrees_preserve_legacy_none_context(adoption_case,scope):
    c=adoption_case
    from hive.models import TaskCreate
    root=c.app.state.runtime.create_task(c.user,TaskCreate(title="旧普通主任务",goal="保留既有子树模式",scope=scope,
        grant_id=c.prep_grant["id"],provider_id=c.prep_provider["id"],start_paused=True))
    child=c.app.state.runtime.create_task(c.user,TaskCreate(title="旧普通子任务",goal="没有prepared语义",scope=scope,
        grant_id=c.prep_grant["id"],provider_id=c.prep_provider["id"],start_paused=True),
        parent_id=root["id"],root_id=root["id"],parent_goal_version=root["goal_version"])
    assert context(c,root["id"])is None
    assert context(c,child["id"])is None


def test_explicit_stop_while_already_paused_prevents_automatic_dispatch_resume(adoption_case):
    c=adoption_case
    process=started(c)
    task_id=c.prepared["task"]["id"]
    c.app.state.runtime.control(c.user,task_id,"pause")
    stopped=c.store.get("tasks",task_id,c.user)
    assert stopped["enterprise_proposal_control_epoch"]==1
    c.processes.tick()
    process=c.processes.get(c.user,process["id"])
    assert process["status"]=="waiting_ai" and process["ai_task_id"]==task_id and not process["resume_requested"]
    task=c.store.get("tasks",task_id,c.user)
    assert task["status"]=="paused" and task["enterprise_proposal_state"]=="modeling"
    c.app.state.runtime.control(c.user,task_id,"resume")
    assert c.store.get("tasks",task_id,c.user)["status"]=="queued"
    assert context(c)["process"]["id"]==process["id"]


def test_late_owner_pause_wins_resume_cas_without_becoming_a_system_failure(adoption_case,monkeypatch):
    c=adoption_case
    process=started(c)
    original=c.processes.runtime.control
    stopped=[]
    def pause_before_resume(user,task_id,action,**kwargs):
        if action=="resume" and not stopped:
            stopped.append(True)
            original(user,task_id,"pause")
        return original(user,task_id,action,**kwargs)
    monkeypatch.setattr(c.processes.runtime,"control",pause_before_resume)
    c.processes.tick()
    current=c.processes.get(c.user,process["id"])
    task=c.store.get("tasks",c.prepared["task"]["id"],c.user)
    assert stopped and current["status"]=="waiting_ai" and not current["resume_requested"] and not current.get("error")
    assert task["status"]=="paused" and task["enterprise_proposal_control_epoch"]==1
    c.processes.tick()
    assert c.store.get("tasks",task["id"],c.user)["status"]=="paused"
    original(c.user,task["id"],"resume")
    assert c.store.get("tasks",task["id"],c.user)["status"]=="queued"


def test_process_cancel_fences_model_phase_and_preserves_historical_adoption(adoption_case):
    c=adoption_case
    process=started(c)
    c.processes.tick()
    current=c.processes.get(c.user,process["id"])
    response=c.client.post(PREFIX+f"/{process['id']}/actions",json={"action":"cancel","version":current["version"],"comment":"本人撤回"})
    assert response.status_code==200,response.text
    assert c.store.get("tasks",c.prepared["task"]["id"],c.user)["status"]=="cancelled"
    with pytest.raises(AccessError):context(c)
    result=c.prepares.get(c.user,c.prepared["task"]["id"])
    assert result["adopted"] and not result["runnable"]


@pytest.mark.parametrize("change",["field_acl","grant","provider","delegation_epoch"])
def test_current_authority_is_rechecked_after_adoption_and_before_generation(adoption_case,change):
    c=adoption_case
    process=started(c)
    c.processes.tick()
    if change=="field_acl":
        from hive.enterprise.permissions import AccessPolicy
        AccessPolicy(c.store).save(c.user,"purchase_request",{"version":0,"actions":{},"fields":{"budget":{"read":[]}}})
    elif change=="grant":c.store.update("grants",c.prep_grant["id"],c.user,{"revoked":True})
    elif change=="provider":c.store.update("providers",c.prep_provider["id"],c.user,{"enabled":False})
    else:
        c.store.update("enterprise_task_delegations",c.prepared["delegation"]["id"],c.user,{"authority_epoch":True})
    with pytest.raises(AccessError):context(c)
    assert c.processes.store.system_get(PROCESSES,process["id"],c.user.tenant_id)["status"]=="waiting_ai"


def test_future_ai_node_waits_for_real_human_gate_and_preserves_explicit_stop(adoption_case):
    c=adoption_case
    from test_enterprise_proposal_config import body, publish

    from hive.enterprise.processes import DEFINITIONS
    c.definition=c.store.update(DEFINITIONS,c.definition["id"],c.user,{"start_node":"gate","nodes":[
        {"id":"gate","type":"approval","approval":"all","assignee_ids":[c.user.user_id],"next":"draft"},
        *c.definition["nodes"]]})
    mapping_request=body(c)
    mapping_request["spec"]["fixed_fields"]["/data/supplier_id"]=c.prep_record["id"]
    c.mapping=publish(c,mapping_request)
    request=preparation(c)
    request.update(mapping_id=c.mapping["id"],record_id=c.input["id"],record_version=c.input["version"])
    c.prepared=prepared(c,request)
    process=started(c)
    assert process["status"]=="waiting_approval" and process["current_node"]=="gate"
    with pytest.raises(AccessError):context(c)
    c.app.state.runtime.control(c.user,c.prepared["task"]["id"],"pause")
    response=c.client.post(PREFIX+f"/{process['id']}/actions",json={"action":"approve","version":process["version"],
        "comment":"本人在真实用户通道确认原始私有资料"})
    assert response.status_code==200,response.text
    c.processes.tick()
    current=c.processes.get(c.user,process["id"])
    task=c.store.get("tasks",c.prepared["task"]["id"],c.user)
    assert current["status"]=="waiting_ai" and task["status"]=="paused" and not current["resume_requested"]
    assert context(c)["adoption"]["node_id"]=="draft"


def test_stop_then_reenable_identity_does_not_revive_old_adoption_authority(adoption_case):
    c=adoption_case
    from hive.auth import Auth
    process=started(c)
    c.processes.tick()
    auth=Auth(c.store)
    admin,_=auth.register("adoption-admin@test.example","second admin password","第二实际管理员",invite_token=auth.invite(c.user))
    with c.store._transaction() as connection:
        connection.execute("UPDATE users SET role='admin' WHERE id=?",(admin.user_id,))
    admin=c.store.principal(admin.user_id)
    auth.set_member_status(admin,c.user.user_id,{"version":0,"enabled":False,"reason":"实际停用原本人"})
    auth.set_member_status(admin,c.user.user_id,{"version":1,"enabled":True,"reason":"实际重新启用"})
    assert c.client.post("/api/auth/login",json={"email":c.user.email,"password":"decimal test password"}).status_code==200
    c.user=c.store.principal(c.user.user_id)
    with pytest.raises(AccessError):context(c)
    assert count(c,ADOPTIONS)==1
    assert c.processes.store.system_get(PROCESSES,process["id"],c.user.tenant_id)["status"]=="waiting_ai"


@pytest.mark.parametrize("change",["input_edit","definition","provider_pin","grant_pin","non_ai_node"])
def test_current_input_and_pinned_selection_mismatch_rolls_back_actual_adoption(adoption_case,change):
    c=adoption_case
    from hive.enterprise.processes import DEFINITIONS
    from hive.models import GrantCreate, ProviderCreate
    request=start_body(c)
    before=count(c,PROCESSES)
    if change=="input_edit":
        c.records.edit(c.user,c.input["id"],{"version":c.input["version"],"title":"本人实际编辑过的另一输入版本"})
    elif change=="definition":c.store.update(DEFINITIONS,c.definition["id"],c.user,{"name":"已发布的另一个真实版本"})
    elif change=="provider_pin":
        request["provider_id"]=c.store.create("providers",ProviderCreate(name="另一已启用连接",model="no-paid-call").model_dump(exclude={"api_key"}),c.user)["id"]
    elif change=="grant_pin":
        request["grant_id"]=c.store.create("grants",GrantCreate(name="另一实际授权",tools=c.prep_grant["tools"]).model_dump(),c.user)["id"]
    elif change=="non_ai_node":request["prepared_ai_tasks"]={"review":c.prepared["task"]["id"]}
    response=c.client.post(PREFIX,json=request)
    assert response.status_code in {403,409,422},response.text
    assert count(c,ADOPTIONS)==0 and count(c,PROCESSES)==before
    assert c.records.get(c.user,c.input["id"])["status"]=="draft"


@pytest.mark.parametrize("tenant",["same","other"])
def test_other_authenticated_user_never_adopts_or_reads_private_input_through_selected_task_ids(adoption_case,tenant):
    c=adoption_case
    from hive.auth import Auth
    auth=Auth(c.store)
    other,_=auth.register("adoption-other@test.example","other adoption password","另一实际用户",
        **({"invite_token":auth.invite(c.user)} if tenant=="same" else {}))
    before=count(c,PROCESSES)
    request=start_body(c)
    assert c.client.post("/api/auth/logout").status_code==200
    assert c.client.post("/api/auth/login",json={"email":other.email,"password":"other adoption password"}).status_code==200
    response=c.client.post(PREFIX,json=request)
    assert response.status_code in {403,404} and c.input["title"] not in response.text
    assert count(c,ADOPTIONS)==0 and count(c,PROCESSES)==before


async def test_post_model_wait_does_not_restart_generation_or_advance_business_without_proposal_worker(adoption_case):
    # A current handoff requires a publication from the actual review path.
    from test_enterprise_proposal_handoff import verified_candidate

    c = adoption_case
    process, runtime, task, review = await verified_candidate(c)
    handoff = c.store.finalize_verified(c.user, task["id"], task["version"], task["pending_artifact"],
                                        review["id"], review["output"])
    assert handoff["enterprise_proposal_state"] == "verified"
    with pytest.raises(AccessError):
        context(c)
    assert context(c, model=False)["process"]["id"] == process["id"]
    for _ in range(2):
        c.processes.tick()
        current = c.processes.get(c.user, process["id"])
        assert current["status"] == "waiting_ai" and current["current_node"] == "draft" and not current.get("error")
        assert c.store.get("tasks", task["id"], c.user)["status"] == "waiting_proposal"
    assert runtime.provider.calls == 3
    assert not c.store.list("enterprise_tool_intents", c.user)


def test_unverified_wait_marker_blocks_instead_of_becoming_a_business_handoff(adoption_case):
    c = adoption_case
    process = started(c)
    c.processes.tick()
    task_id = c.prepared["task"]["id"]
    c.store.update("tasks", task_id, c.user,
                   {"status": "waiting_proposal", "enterprise_proposal_state": "waiting_proposal"})
    with pytest.raises(AccessError):
        context(c)
    assert context(c, model=False)["process"]["id"] == process["id"]
    c.processes.tick()
    current = c.processes.get(c.user, process["id"])
    assert current["status"] == "blocked" and current["current_node"] == "draft" and current.get("error")
    assert c.store.get("tasks", task_id, c.user)["status"] == "waiting_proposal"
    assert not c.store.list("enterprise_tool_intents", c.user)


@pytest.mark.parametrize("stop",["ancestor_pause","child_terminal"])
def test_model_phase_never_admits_a_stopped_ancestor_or_completed_child(adoption_case,stop):
    c=adoption_case
    from hive.models import TaskCreate
    started(c)
    c.processes.tick()
    root=c.store.get("tasks",c.prepared["task"]["id"],c.user)
    child=c.app.state.runtime.create_task(c.user,TaskCreate(title="真实可停止子任务",goal="独立核验",
        grant_id=root["grant_id"],provider_id=root["provider_id"],start_paused=True),
        parent_id=root["id"],root_id=root["id"],parent_goal_version=root["goal_version"])
    if stop=="ancestor_pause":c.app.state.runtime.control(c.user,root["id"],"pause")
    else:c.store.update("tasks",child["id"],c.user,{"status":"completed"})
    with pytest.raises(AccessError):context(c,child["id"])


def test_historical_publication_adoption_is_not_current_execution_or_terminal_process_permission(adoption_case):
    c=adoption_case
    from hive.enterprise.proposal_adoption import validate_publication_adoption
    process=started(c)
    c.processes.tick()
    task=c.store.get("tasks",c.prepared["task"]["id"],c.user)
    with c.store._read_snapshot() as connection:
        before=validate_publication_adoption(c.store,connection,c.user,task)
    current=c.processes.get(c.user,process["id"])
    assert c.client.post(PREFIX+f"/{process['id']}/actions",json={"action":"cancel","version":current["version"]}).status_code==200
    task=c.store.get("tasks",task["id"],c.user)
    with pytest.raises(AccessError):context(c)
    with c.store._read_snapshot() as connection:
        assert validate_publication_adoption(c.store,connection,c.user,task)["id"]==before["id"]


def test_historical_publication_adoption_never_accepts_an_unadopted_plan_or_copied_binding(adoption_case):
    c=adoption_case
    from hive.enterprise.proposal_adoption import validate_publication_adoption
    task=c.store.get("tasks",c.prepared["task"]["id"],c.user)
    with c.store._read_snapshot() as connection, pytest.raises(AccessError):
        validate_publication_adoption(c.store,connection,c.user,task)
    process=started(c)
    task=c.store.get("tasks",task["id"],c.user)
    c.store.update(PROCESSES,process["id"],c.user,{"proposal_adoption_ids":{}})
    with c.store._read_snapshot() as connection, pytest.raises(AccessError):
        validate_publication_adoption(c.store,connection,c.user,task)


def test_real_two_node_same_key_reversed_mapping_order_recovers_one_process_without_new_adoption(adoption_case):
    c=adoption_case
    from test_enterprise_proposal_config import body, publish
    c.definition=c.processes.create_definition(c.user,{"name":"双AI实际采用模板","nodes":[
        {"id":"draft","type":"ai","goal":"整理第一阶段提案","output_schema":c.schema,"next":"second"},
        {"id":"second","type":"ai","goal":"整理第二阶段提案","output_schema":c.schema,"next":"review"},
        {"id":"review","type":"approval","approval":"all","assignee_ids":[c.user.user_id],"next":"end"},
        {"id":"end","type":"end"}]})
    selections={}
    for node in ("draft","second"):
        request=body(c)
        request["spec"]["source_node_id"]=node
        request["spec"]["fixed_fields"]["/data/supplier_id"]=c.prep_record["id"]
        mapping=publish(c,request)
        request=preparation(c)
        request.update(mapping_id=mapping["id"],record_id=c.input["id"],record_version=c.input["version"])
        selections[node]=prepared(c,request)["task"]["id"]
    before=count(c,PROCESSES)
    request=start_body(c)
    request["prepared_ai_tasks"]={"second":selections["second"],"draft":selections["draft"]}
    first=started(c,request)
    reversed_request={**request,"prepared_ai_tasks":{"draft":selections["draft"],"second":selections["second"]}}
    replay=c.client.post(PREFIX,json=reversed_request)
    assert replay.status_code==200,replay.text
    assert replay.json()["id"]==first["id"] and count(c,ADOPTIONS)==2 and count(c,PROCESSES)==before+1
