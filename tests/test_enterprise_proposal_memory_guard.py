"""Actual applied-domain/publication proof gates private prepared-root learning."""

import pytest
from test_enterprise_proposal_memory import applied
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

from hive.memory import Memory
from hive.store import AccessError, ConflictError

worker_case = worker_fixture


def raw_cards(c):
    with c.store._read_snapshot() as connection:
        return [c.store._document(row) for row in connection.execute(
            "SELECT * FROM documents WHERE kind='memories' AND tenant_id=? AND task_id=? ORDER BY id",
            (c.user.tenant_id,c.task["id"]))]


@pytest.mark.asyncio
@pytest.mark.parametrize("worker_case",[("hybrid","apply")],indirect=True)
async def test_verified_publication_before_real_business_apply_cannot_enter_memory(worker_case):
    c = worker_case
    task = c.store.get("tasks",c.task["id"],c.user)
    artifact = c.store.get("artifacts",task["verified_artifact"],c.user)
    assert task["status"] == "waiting_proposal" and artifact["status"] == "verified"
    with pytest.raises((AccessError,ConflictError,ValueError)):
        Memory(c.store).distill(c.user,{key:value for key,value in task.items()
            if not key.startswith("enterprise_proposal")},artifact)
    assert raw_cards(c) == []
    verifier = c.runtime.children(c.user,task)[0]
    review = c.store.list("artifacts",c.user,verifier["id"])[0]
    with pytest.raises((AccessError,ConflictError,ValueError)):
        Memory(c.store).distill(c.user,verifier,review)
    assert raw_cards(c) == []
    c.store.update("tasks",task["id"],c.user,{"status":"completed","enterprise_proposal_state":"applied"})
    with pytest.raises((AccessError,ConflictError,ValueError)):
        Memory(c.store).distill(c.user,c.store.get("tasks",task["id"],c.user),artifact)
    assert raw_cards(c) == []  # Labels do not manufacture the five domain steps.


@pytest.mark.asyncio
@pytest.mark.parametrize("worker_case",[("hybrid","apply")],indirect=True)
async def test_actual_applied_learning_is_private_strongly_bound_and_idempotent(worker_case,monkeypatch):
    c = worker_case
    task = await applied(c)
    artifact = c.store.get("artifacts",task["verified_artifact"],c.user)
    c.processes.tick()
    assert c.processes.get(c.user,c.adopted_process["id"])["current_node"] == "owner"
    import hive.enterprise.proposal_worker as module
    original_basis,original_create = module.applied_memory_basis,c.store._create
    original_once,original_mutate = c.store.create_once,c.store.mutate
    connections,fail = [],[True]
    def basis(store,connection,*args,**kwargs):
        result = original_basis(store,connection,*args,**kwargs)
        connections.append(connection.connection)
        return result
    def create(connection,kind,*args,**kwargs):
        result = original_create(connection,kind,*args,**kwargs)
        if kind == "memories":
            assert connection is connections[-1]
            if fail[0]:raise OSError("Injected after-memory-insert failure; the same transaction must roll back")
        return result
    def forbidden(*args,**kwargs):raise AssertionError("Prepared learning opened a nested public write transaction")
    monkeypatch.setattr(module,"applied_memory_basis",basis)
    monkeypatch.setattr(c.store,"_create",create)
    monkeypatch.setattr(c.store,"create_once",forbidden)
    monkeypatch.setattr(c.store,"mutate",forbidden)
    with pytest.raises(OSError):Memory(c.store).distill(c.user,task,artifact)
    assert raw_cards(c) == []
    fail[0] = False
    card = Memory(c.store).distill(c.user,task,{**artifact,"summary":"CALLER-FAKE-SOLUTION","lessons":[]})
    assert card["scope"] == "private" and card["owner_id"] == c.user.user_id and card["task_id"] == task["id"]
    assert card["success_protocol"] == "enterprise_proposal_success_memory_v1"
    assert card["evidence"] == [artifact["id"]] and card["source_task_ids"] == [task["id"]]
    assert card["successes"] == 1 and card["status"] == "candidate"
    assert card["solution"] == artifact["summary"] and "CALLER-FAKE" not in card["solution"]
    proof = card["success_basis"]
    assert proof["publication_id"] == artifact["publication"]["id"]
    assert proof["result_id"] and proof["apply_operation_id"] and proof["apply_intent_id"]
    assert Memory(c.store).distill(c.user,task,artifact) == card
    assert raw_cards(c) == [card]
    monkeypatch.setattr(module,"applied_memory_basis",original_basis)
    monkeypatch.setattr(c.store,"_create",original_create)
    monkeypatch.setattr(c.store,"create_once",original_once)
    monkeypatch.setattr(c.store,"mutate",original_mutate)
    # Original Store.create_once key compatibility, not a second key scheme.
    existing,created = c.store.create_once("memories",{},c.user,f"experience:{card['fingerprint']}",task_id=task["id"])
    assert not created and existing == card
    memory = Memory(c.store)
    promoted = memory.evaluate(c.user,card["id"],True,[artifact["id"]],"Actual current independent owner feedback")
    assert promoted["status"] == "active" and promoted["successes"] == 2
    assert memory.distill(c.user,task,artifact) == promoted
    ordinary = c.store.create("memories",{"problem":"Prepare public fixture","solution":"Public ordinary lesson",
        "status":"active","successes":2,"failures":0},c.user)
    assert [row["id"]for row in memory.retrieve(c.user,"Prepare")] == [ordinary["id"]]
    assert {row["id"]for row in memory.retrieve(c.user,"Prepare",task=task)} == {ordinary["id"],card["id"]}
    sibling = c.app.state.runtime.create_task(c.user,{"title":"Separate ordinary root","goal":"Prepare another root",
        "scope":"private","start_paused":True,"grant_id":c.prep_grant["id"],"provider_id":c.prep_provider["id"]})
    assert [row["id"]for row in memory.retrieve(c.user,"Prepare",task=sibling)] == [ordinary["id"]]
    assert c.brain.calls == c.generation_calls


def stored_row(c,kind,identifier):
    with c.store._read_snapshot() as connection:
        return dict(connection.execute("SELECT * FROM documents WHERE kind=? AND id=? AND tenant_id=?",
            (kind,identifier,c.user.tenant_id)).fetchone())


def restore_row(c,row):
    # Disposable fault-injection restoration only: preserve the genuine original
    # publication/version, never regenerate a publication over forged data.
    with c.store._transaction() as connection:
        connection.execute("UPDATE documents SET data=?,version=?,updated_at=? WHERE kind=? AND id=? AND tenant_id=?",
            (row["data"],row["version"],row["updated_at"],row["kind"],row["id"],row["tenant_id"]))


@pytest.mark.asyncio
@pytest.mark.parametrize("worker_case",[("hybrid","apply")],indirect=True)
async def test_actual_success_facts_publication_and_current_authority_cannot_be_replaced_by_labels(worker_case):
    c = worker_case
    task = await applied(c)
    artifact = c.store.get("artifacts",task["verified_artifact"],c.user)
    memory = Memory(c.store)
    source_proposal = c.store.get("enterprise_tool_proposals",task["enterprise_proposal_id"],c.user)
    mutations = [("artifacts",artifact["id"],{"publication":None}),
        ("artifacts",artifact["id"],{"output":{**artifact["output"],"legal":"FALSE-PUBLISHED-OUTPUT"}}),
        ("enterprise_tool_proposals",source_proposal["id"],{"result_id":"FALSE-APPLIED-RESULT"}),
        ("enterprise_tool_proposals",source_proposal["id"],{"history":source_proposal["history"][:-1]})]
    operation = c.store.get("operations",source_proposal["history"][-1]["operation_id"],c.user)
    reference = c.store.get("enterprise_tool_result_refs",operation["receipt"]["enterprise_reference"]["reference_id"],c.user)
    intent = c.store.get("enterprise_tool_intents",reference["intent_id"],c.user)
    mutations.append(("enterprise_tool_intents",intent["id"],{"committed":False}))
    for kind,identifier,changes in mutations:
        original = stored_row(c,kind,identifier)
        c.store.update(kind,identifier,c.user,changes)
        try:
            with pytest.raises((AccessError,ConflictError,ValueError)):memory.distill(c.user,task,artifact)
            assert raw_cards(c) == []
        finally:restore_row(c,original)
    with c.store._transaction() as connection:
        event = dict(connection.execute("SELECT * FROM events WHERE tenant_id=? AND source_kind='artifacts' "
            "AND source_id=? AND event_type='artifact.published'",(c.user.tenant_id,artifact["id"])).fetchone())
        connection.execute("DELETE FROM events WHERE id=?",(event["id"],))
    try:
        with pytest.raises((AccessError,ConflictError,ValueError)):memory.distill(c.user,task,artifact)
        assert raw_cards(c) == []
    finally:
        with c.store._transaction() as connection:
            connection.execute("INSERT INTO events ("+",".join(event)+") VALUES ("+",".join("?"for _ in event)+")",tuple(event.values()))
    from hive.enterprise.permissions import AccessPolicy
    policy = AccessPolicy(c.store)
    policy.save(c.user,"supplier",{"version":0,"actions":{},"fields":{"qualification":{"read":[]}}})
    with pytest.raises((AccessError,ConflictError,ValueError)):memory.distill(c.user,task,artifact)
    assert raw_cards(c) == []
    policy.save(c.user,"supplier",{"version":1,"actions":{},"fields":{}})
    c.store.update("grants",c.prep_grant["id"],c.user,{"revoked":True})
    with pytest.raises((AccessError,ConflictError,ValueError)):memory.distill(c.user,task,artifact)
    assert raw_cards(c) == [] and c.brain.calls == c.generation_calls
