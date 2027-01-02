"""Real four-tool, authenticated review, explicit owner handover acceptance."""
import json
import os
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Event as ThreadEvent

import pytest
from test_enterprise_proposal_worker import (  # noqa: F401
    config_case,
    decimal_case,
    decimal_pg_url,
    forbidden_model,
    one,
    preparation,
    prepare_case,
    prepared,
    supplier_context,
)
from test_enterprise_proposal_worker import worker_case as worker_fixture

from hive.enterprise.proposal_handover_acceptance import ACCEPTANCES, EVENT, TASK_POINTER
from hive.enterprise.tool_review_waits import EnterpriseReviewWaits
from hive.store import AccessError

worker_case=worker_fixture


@pytest.fixture
async def handover_case(worker_case):
    c=worker_case
    for _ in range(4):row=await one(c)
    process=c.processes.get(c.user,row["review_process_id"])
    response=c.client.post(f"/api/enterprise/processes/{process['id']}/actions",json={
        "action":"approve","version":process["version"],"comment":"实际认证用户批准原提案"})
    assert response.status_code==200,response.text
    EnterpriseReviewWaits(c.store).tick()
    c.handover=await one(c)
    assert c.handover["status"]=="approved_handover"
    if hasattr(c.app.state,"enterprise_proposal_handover_acceptances"):
        c.handover_service=c.app.state.enterprise_proposal_handover_acceptances
    else:
        from hive.enterprise.proposal_handover_acceptance import install_handover_acceptance_routes
        route=next(route for route in c.app.router.routes if getattr(route,"path",None)=="/api/enterprise/proposal-mappings"
            and "POST" in getattr(route,"methods",()))
        current=next(parameter.call for parameter in route.dependant.dependencies)
        c.handover_service=install_handover_acceptance_routes(c.app,c.app.state.store,current)
    yield c


def path(c):return f"/api/enterprise/proposal-tasks/{c.task['id']}/handover"


def preview(c):
    response=c.client.get(path(c))
    assert response.status_code==200,response.text
    return response.json()


def request(c,frame=None):
    frame=frame or preview(c)
    return {**{key:frame[key]for key in ("task_version","proposal_version","parent_version","control_epoch","basis_digest")},
        "acceptance":"approved_proposal_handover","reason":"明确验收已批准提案交接，不冒认业务事实已应用", "idempotency_key":uuid.uuid4().hex}


def raw_acceptances(c):
    with c.store._read_snapshot() as connection:
        return [c.store._document(row)for row in connection.execute("SELECT * FROM documents WHERE kind=? AND tenant_id=?",
            (ACCEPTANCES,c.user.tenant_id))]


def stored(c,kind,identifier):
    with c.store._read_snapshot() as connection:
        return dict(connection.execute("SELECT * FROM documents WHERE kind=? AND id=? AND tenant_id=?",
            (kind,identifier,c.user.tenant_id)).fetchone())


def restore(c,row):
    with c.store._transaction() as connection:
        connection.execute("UPDATE documents SET data=?,version=?,updated_at=? WHERE kind=? AND id=? AND tenant_id=?",
            (row["data"],row["version"],row["updated_at"],row["kind"],row["id"],row["tenant_id"]))


@pytest.mark.asyncio
@pytest.mark.parametrize("worker_case",["hybrid","colony"],indirect=True)
async def test_actual_owner_accepts_four_step_handover_parent_advances_and_original_retry_is_historical(handover_case):
    c=handover_case
    frame=preview(c)
    assert frame["available"] and not frame["accepted"] and frame["domain_application_proven"] is False
    body=request(c,frame)
    operations=c.store.list("operations",c.user,c.task["id"])
    response=c.client.post(path(c)+"/accept",json=body)
    assert response.status_code==200,response.text
    result=response.json()
    assert result["accepted"] and not result["available"] and result["status"]=="accepted_handover"
    task=c.store.get("tasks",c.task["id"],c.user)
    assert task["status"]=="completed" and task["enterprise_proposal_state"]=="approved_handover"
    assert task["memory_pending"] is False and task[TASK_POINTER]==result["acceptance_id"]
    assert c.store.list("operations",c.user,c.task["id"])==operations
    row=raw_acceptances(c)[0]
    assert row["scope"]=="private" and row["task_id"]==task["id"] and row["owner_id"]==c.user.user_id
    assert row["domain_application_proven"] is False and row["authenticated_origin"]["channel"]=="authenticated_user_review"
    assert len(c.store.get("enterprise_tool_proposals",c.handover["id"],c.user)["history"])==4
    assert c.client.post(path(c)+"/accept",json=body).json()["acceptance_id"]==row["id"]
    assert c.client.post(path(c)+"/accept",json={**body,"reason":"原键另一正文"}).status_code==409
    with pytest.raises(AccessError):c.store.update(ACCEPTANCES,row["id"],c.user,{})
    with pytest.raises(AccessError):c.store.create(ACCEPTANCES,{"protocol":row["protocol"]},c.user,task_id=task["id"])
    c.processes.tick()
    parent=c.processes.get(c.user,c.adopted_process["id"])
    assert parent["current_node"]=="owner" and parent["status"]=="waiting_approval"
    outcome=parent["results"]["draft"]["business_outcome"]
    assert outcome["status"]=="accepted_handover" and outcome["domain_application_proven"] is False
    assert "result_kind" not in outcome and "result_id" not in outcome
    after_parent=preview(c)
    assert after_parent["accepted"]
    assert c.client.post(path(c)+"/accept",json=body).status_code==200
    c.runtime.maintenance()
    assert not c.store.list("memories",c.user,c.task["id"])
    assert c.brain.calls==c.generation_calls and len(raw_acceptances(c))==1
    directory=os.environ.get("HANDOVER_ACCEPTANCE_FIXTURE_DIR")
    if directory:
        target=Path(directory)
        target.mkdir(parents=True,exist_ok=True)
        backend="postgres"if getattr(c.store,"database_url",None)else"sqlite"
        (target/f"handover-{backend}-{c.mode}.json").write_text(json.dumps({"synthetic_authenticated_http":True,
            "owner":c.user.user_id,"task_id":c.task["id"],"preview":frame,"command":body,
            "accepted":result,"after_parent":after_parent},ensure_ascii=False,indent=2)+"\n",encoding="utf-8")
    if c.mode=="hybrid":
        from hive.auth import Auth
        auth=c.app.state.auth
        peer,_=auth.register("handover-other-admin@test.example","other handover password","另一管理员",
            invite_token=auth.invite(c.user))
        with c.store._transaction() as connection:connection.execute("UPDATE users SET role='admin' WHERE id=?",(peer.user_id,))
        peer=c.store.principal(peer.user_id)
        assert c.client.post("/api/auth/login",json={"email":peer.email,"password":"other handover password"}).status_code==200
        assert c.client.get(path(c)).status_code==403
        assert c.client.post(path(c)+"/accept",json=body).status_code==403
        outside,_=Auth(c.store).register("handover-other-tenant@test.example","outside handover password","其他租户")
        assert c.client.post("/api/auth/login",json={"email":outside.email,"password":"outside handover password"}).status_code==200
        assert c.client.get(path(c)).status_code in {403,404}
        auth.set_member_status(peer,c.user.user_id,{"version":0,"enabled":False,"reason":"实际停用旧身份"})
        auth.set_member_status(peer,c.user.user_id,{"version":1,"enabled":True,"reason":"实际重新启用身份"})
        assert c.client.post("/api/auth/login",json={"email":c.user.email,"password":"decimal test password"}).status_code==200
        assert c.client.get(path(c)).status_code==403
        assert c.client.post(path(c)+"/accept",json=body).status_code==403
        assert len(raw_acceptances(c))==1


@pytest.mark.asyncio
@pytest.mark.parametrize("worker_case",["hybrid"],indirect=True)
async def test_cas_stop_epoch_current_field_and_grant_cannot_be_bypassed_by_handover_acceptance(handover_case):
    c=handover_case
    body=request(c)
    for key in ("task_version","proposal_version","parent_version","control_epoch"):
        response=c.client.post(path(c)+"/accept",json={**body,key:body[key]+1})
        assert response.status_code==409,response.text
    for extra in ({"applied":True},{"actor_id":c.user.user_id},{"status":"completed"}):
        assert c.client.post(path(c)+"/accept",json={**body,**extra}).status_code==422
    from hive.enterprise.proposal_handover_acceptance import HandoverAcceptanceService
    with pytest.raises(AccessError):HandoverAcceptanceService(c.store).accept(c.user,c.task["id"],body)
    c.runtime.control(c.user,c.task["id"],"pause",expected_version=body["task_version"])
    paused=c.store.get("tasks",c.task["id"],c.user)
    assert not preview(c)["available"]
    assert c.client.post(path(c)+"/accept",json=body).status_code==409
    c.runtime.control(c.user,c.task["id"],"resume",expected_version=paused["version"])
    body=request(c)
    from hive.enterprise.permissions import AccessPolicy
    policy=AccessPolicy(c.store)
    policy.save(c.user,"supplier",{"version":0,"actions":{},"fields":{"qualification":{"read":[]}}})
    assert c.client.get(path(c)).status_code==403
    assert c.client.post(path(c)+"/accept",json=body).status_code==403
    policy.save(c.user,"supplier",{"version":1,"actions":{},"fields":{}})
    body=request(c)
    c.store.update("grants",c.prep_grant["id"],c.user,{"revoked":True})
    assert c.client.get(path(c)).status_code==403
    assert c.client.post(path(c)+"/accept",json=body).status_code==403
    assert raw_acceptances(c)==[]


@pytest.mark.asyncio
@pytest.mark.parametrize("worker_case",["hybrid"],indirect=True)
async def test_original_review_and_publication_cannot_be_faked_and_failed_transaction_leaves_no_acceptance(handover_case,monkeypatch):
    c=handover_case
    body=request(c)
    review=c.store.get("enterprise_processes",c.handover["review_process_id"],c.user)
    snapshot=stored(c,"enterprise_processes",review["id"])
    history=[{key:value for key,value in item.items()if key!="execution_origin"}for item in review["history"]]
    c.store.update("enterprise_processes",review["id"],c.user,{"history":history})
    try:
        assert c.client.post(path(c)+"/accept",json=body).status_code in {403,409}
        assert raw_acceptances(c)==[]
    finally:restore(c,snapshot)
    artifact=c.store.get("artifacts",c.task["verified_artifact"],c.user)
    snapshot=stored(c,"artifacts",artifact["id"])
    c.store.update("artifacts",artifact["id"],c.user,{"output":{**artifact["output"],"legal":"FAKE-STRONG-OUTPUT"}})
    try:
        assert c.client.post(path(c)+"/accept",json=body).status_code in {403,409}
        assert raw_acceptances(c)==[]
    finally:restore(c,snapshot)
    original=c.handover_service.store._create
    def fail(connection,kind,*args,**kwargs):
        result=original(connection,kind,*args,**kwargs)
        if kind==ACCEPTANCES:raise OSError("Injected after acceptance append; all effects must roll back")
        return result
    monkeypatch.setattr(c.handover_service.store,"_create",fail)
    with pytest.raises(OSError):c.client.post(path(c)+"/accept",json=body)
    assert raw_acceptances(c)==[] and c.store.get("tasks",c.task["id"],c.user)["status"]=="waiting_proposal"
    monkeypatch.setattr(c.handover_service.store,"_create",original)
    accepted=c.client.post(path(c)+"/accept",json=body)
    assert accepted.status_code==200,accepted.text
    with c.store._transaction() as connection:
        event=dict(connection.execute("SELECT * FROM events WHERE tenant_id=? AND source_kind=? AND event_type=?",
            (c.user.tenant_id,ACCEPTANCES,EVENT)).fetchone())
        connection.execute("DELETE FROM events WHERE id=?",(event["id"],))
    assert c.client.get(path(c)).status_code==403


@pytest.mark.asyncio
@pytest.mark.parametrize("worker_case",["hybrid"],indirect=True)
async def test_late_grant_loss_after_commit_does_not_turn_real_acceptance_into_available_false_or_retry_new_key(handover_case,monkeypatch):
    c=handover_case
    body=request(c)
    entered,release=ThreadEvent(),ThreadEvent()
    original=c.handover_service.get
    def delayed(*args,**kwargs):
        entered.set()
        assert release.wait(25)
        return original(*args,**kwargs)
    monkeypatch.setattr(c.handover_service,"get",delayed)
    with ThreadPoolExecutor(max_workers=1) as pool:
        pending=pool.submit(c.client.post,path(c)+"/accept",json=body)
        assert entered.wait(25)
        try:
            assert len(raw_acceptances(c))==1
            c.store.update("grants",c.prep_grant["id"],c.user,{"revoked":True})
        finally:release.set()
        response=pending.result(timeout=25)
    assert response.status_code==403 and "available"not in response.text
    assert len(raw_acceptances(c))==1


@pytest.mark.asyncio
@pytest.mark.parametrize("worker_case",["hybrid"],indirect=True)
async def test_authenticated_acceptance_timestamp_and_reason_are_bound_to_the_real_event(handover_case):
    c=handover_case
    body=request(c)
    response=c.client.post(path(c)+"/accept",json=body)
    assert response.status_code==200,response.text
    identifier=response.json()["acceptance_id"]
    snapshot=stored(c,ACCEPTANCES,identifier)
    original=json.loads(snapshot["data"])
    for field,value in (("accepted_at","2001-01-01T01:02:03+00:00"),("reason","被改写的验收原因"),("reason",None)):
        changed={**original}
        if value is None:changed.pop(field)
        else:changed[field]=value
        with c.store._transaction() as connection:
            connection.execute("UPDATE documents SET data=? WHERE kind=? AND id=? AND tenant_id=?",
                (json.dumps(changed,ensure_ascii=False),ACCEPTANCES,identifier,c.user.tenant_id))
        try:
            rejected=c.client.get(path(c))
            assert rejected.status_code==403,rejected.text
            assert c.client.post(path(c)+"/accept",json=body).status_code==403
        finally:restore(c,snapshot)
        restored=c.client.get(path(c))
        assert restored.status_code==200,restored.text
        assert restored.json()["accepted"]
        assert c.client.post(path(c)+"/accept",json=body).status_code==200
