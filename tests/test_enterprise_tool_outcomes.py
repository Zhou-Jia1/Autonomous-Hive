"""Actual domain commits and HTTP legacy recovery; no invented approval facts."""
import asyncio
import json
import uuid
from threading import Event

import pytest
from test_enterprise_tool_adapter_support import adapter_case as adapter_fixture
from test_enterprise_tool_adapter_support import supplier_context  # noqa: F401
from test_enterprise_tool_adapters import approve, attach, create, submit
from test_enterprise_tool_api import client as client_fixture
from test_supplier_support import decimal_case, decimal_pg_url  # noqa: F401

from hive.enterprise.permissions import AccessPolicy
from hive.enterprise.tool_adapters import EnterpriseToolAdapters
from hive.enterprise.tool_models import TOOL_NAMES
from hive.enterprise.tool_outcomes import inspect_outcome
from hive.store import AccessError

adapter_case = adapter_fixture
client = client_fixture


@pytest.fixture(autouse=True)
def no_paid_models(monkeypatch):
    from hive.provider import ModelProvider
    async def forbidden(*args,**kwargs):raise AssertionError("Outcome recovery never calls a model")
    monkeypatch.setattr(ModelProvider,"request",forbidden)


def operation(c, identifier):
    return c.c.store.system_get("operations",identifier,c.user.tenant_id)


def decision(c, args):
    task = c.c.store.get("tasks",c.task["id"],c.user)
    row = c.c.store.create("decisions",{"status":"recorded","goal_version":1,"policy_version":1,"step":0,
        "decision":{"action":"tool","tool":"enterprise.supplier.source.create","arguments":args}},
        c.user,task_id=task["id"])
    return task,row


@pytest.mark.parametrize("case",["committed_fake_failed","missing_fake_completed"])
def test_old_reconcile_cannot_downgrade_actual_domain_commit_or_fabricate_missing_commit(adapter_case,client,case):
    c = adapter_case
    if case == "committed_fake_failed":
        ref = c.run("enterprise.supplier.source.create",c.registration("real-commit-before-old-reconcile"))
        intent = c.intent(ref)
        identifier = intent["origin"]["operation_id"]
        assert intent["committed"]
        body = {"status":"failed","evidence":"fake failure"}
    else:
        identifier = c.mint("enterprise.supplier.source.create",c.registration("no-domain-commit")).operation_id
        body = {"status":"completed","evidence":"model or human prose is no proof","output":{"fake":"HIDDEN"}}
    before = operation(c,identifier)
    assert before["status"] == "started"
    denied = client.post(f"/api/operations/{identifier}/reconcile",json=body)
    assert denied.status_code == 403 and operation(c,identifier) == before


def test_old_reconcile_is_closed_for_all_fifteen_exact_names(adapter_case,client):
    c = adapter_case
    for name in TOOL_NAMES:
        inv = c.mint(name,{})
        before = operation(c,inv.operation_id)
        for status in ("completed","failed"):
            response = client.post(f"/api/operations/{inv.operation_id}/reconcile",json={"status":status,"evidence":"untrusted assertion"})
            assert response.status_code == 403, (name,status,response.text)
            assert operation(c,inv.operation_id) == before


@pytest.mark.asyncio
async def test_actual_committed_source_with_archive_oserror_retains_real_reference(adapter_case,monkeypatch):
    c = adapter_case
    args = c.registration("real-domain-before-archive-error")
    task,row = decision(c,args)
    def fail_archive(*args,**kwargs):raise OSError("controlled unavailable receipt archive")
    monkeypatch.setattr(c.tools,"archive",fail_archive)
    try:
        receipt = await c.tools.execute(c.user,task,"enterprise.supplier.source.create",args,uuid.uuid4().hex,decision_id=row["id"])
    except OSError:
        receipt = None
    intents = c.c.store.list("enterprise_tool_intents",c.user)
    assert len(intents) == 1 and intents[0]["committed"]
    actual = operation(c,intents[0]["origin"]["operation_id"])
    assert actual["status"] == "completed"
    assert actual["execution_outcome"] == "confirmed_domain_commit"
    assert actual["receipt"]["enterprise_reference"]["protected"] is True
    assert receipt is not None and "identity_value" not in json.dumps(actual["receipt"])


@pytest.mark.asyncio
async def test_after_ledger_commit_cleanup_error_keeps_valid_archive_and_returns_protected_receipt(adapter_case,monkeypatch):
    c = adapter_case
    args = c.registration("after-ledger-commit-cleanup")
    task,row = decision(c,args)
    original = c.tools._finish_operation
    saved = []
    def completed_then_cleanup_failed(operation,changes):
        value = original(operation,changes)
        if changes.get("status") == "completed":
            saved.append(value)
            raise OSError("controlled cleanup failure after committed ledger")
        return value
    monkeypatch.setattr(c.tools,"_finish_operation",completed_then_cleanup_failed)
    returned = await c.tools.execute(c.user,task,"enterprise.supplier.source.create",args,uuid.uuid4().hex,decision_id=row["id"])
    assert len(saved) == 1
    actual = operation(c,saved[0]["id"])
    assert actual["status"] == "completed" and actual["execution_outcome"] == "confirmed_domain_commit"
    assert actual["receipt"] == saved[0]["receipt"]  # real immutable file/hash survive
    assert actual["receipt"]["pointer"] and returned["enterprise_reference"]["protected"]


@pytest.mark.asyncio
async def test_actual_domain_then_reference_permission_loss_never_becomes_failed(adapter_case,monkeypatch):
    c = adapter_case
    args = c.registration("real-domain-before-reference-withdrawal")
    task,row = decision(c,args)
    original = EnterpriseToolAdapters._reference
    def revoked(self,*args,**kwargs):
        c.c.store.update("grants",c.grant["id"],c.user,{"revoked":True})
        return original(self,*args,**kwargs)
    monkeypatch.setattr(EnterpriseToolAdapters,"_reference",revoked)
    with pytest.raises(AccessError):
        await c.tools.execute(c.user,task,"enterprise.supplier.source.create",args,uuid.uuid4().hex,decision_id=row["id"])
    rows = c.c.store.system_query("enterprise_tool_intents",c.user.tenant_id)
    assert len(rows) == 1 and rows[0]["committed"]
    actual = operation(c,rows[0]["origin"]["operation_id"])
    assert actual["status"] == "unknown" and actual["execution_outcome"] == "domain_committed_reference_unavailable"
    assert "identity_value" not in json.dumps(actual.get("receipt",{}))
    assert c.c.store.get("grants",c.grant["id"],c.user)["revoked"]


def test_actual_four_domain_actions_are_proved_and_existing_refs_recover_without_redispatch(adapter_case,client,monkeypatch):
    c = adapter_case
    _, create_ref, create_intent, source = create(c,"proof-create")
    _, attach_ref, attach_intent, source = attach(c,source,"proof-attach")
    _, review_ref, review_intent, process = submit(c,source,"proof-review")
    approve(c,process)
    source = c.c.records.get(c.user,source["id"])
    apply_ref = c.run("enterprise.supplier.source.apply",{"intent_id":"proof-apply","source_id":source["id"],
        "source_version":source["version"],"material_id":attach_intent["outcome"]["result_id"]})
    apply_intent = c.intent(apply_ref)
    originals = [(create_ref,create_intent),(attach_ref,attach_intent),(review_ref,review_intent),(apply_ref,apply_intent)]
    counts = {kind:len(c.c.store.system_query(kind,c.user.tenant_id)) for kind in
        ("enterprise_records","enterprise_record_materials","enterprise_processes","enterprise_supplier_registrations")}
    def forbidden(*args,**kwargs):raise AssertionError("Factual recovery must not dispatch any domain action")
    monkeypatch.setattr(EnterpriseToolAdapters,"execute",forbidden)
    for ref,intent in originals:
        original = operation(c,intent["origin"]["operation_id"])
        facts = inspect_outcome(c.c.store,original)
        assert facts.state == "committed" and facts.reference["reference_id"] == ref["reference_id"]
        recovered = client.post(f"/api/operations/{original['id']}/recover-enterprise",json={})
        assert recovered.status_code == 200, recovered.text
        assert recovered.json()["status"] == "completed"
        assert "arguments" not in recovered.json()
    assert counts == {kind:len(c.c.store.system_query(kind,c.user.tenant_id)) for kind in counts}


@pytest.mark.parametrize("part",["operation","decision","intent","binding","command","owner_epoch","foreign_root","origin"])
def test_corrupted_server_proof_cannot_turn_unknown_into_completed(adapter_case,part):
    c = adapter_case
    _,_ref,intent,_ = create(c,"proof-corruption")
    original = operation(c,intent["origin"]["operation_id"])
    from hive.enterprise.supplier_governance_contract import COMMANDS
    from hive.enterprise.tool_delegations import RESOURCE_BINDINGS
    rows = {"operation":original,"decision":c.c.store.get("decisions",original["decision_id"],c.user),"intent":intent,
        "binding":c.c.store.list(RESOURCE_BINDINGS,c.user)[0],"command":c.c.store.list(COMMANDS,c.user)[0]}
    row = rows["operation"] if part in {"owner_epoch","foreign_root"} else rows["intent"] if part == "origin" else rows[part]
    with c.c.store._transaction() as connection:
        raw = connection.execute("SELECT data FROM documents WHERE kind=? AND id=?",(row["kind"],row["id"])).fetchone()
        data = json.loads(raw["data"])
        if part == "operation":data["arguments"]["request"]["data"]["legal_name"] = "HIDDEN-mismatched DTO"
        elif part == "decision":data["decision"]["arguments"] = {}
        elif part == "intent":data["request_digest"] = "0"*64
        elif part == "binding":data["origin_operation_id"] = "HIDDEN-forged-origin"
        elif part == "owner_epoch":data["owner_identity_version"] += 1
        elif part == "foreign_root":data["enterprise_root_task_id"] = "HIDDEN-other-root"
        elif part == "origin":data["origin"]["actor_kind"] = "human"
        else:data["fingerprint"] = "0"*64
        connection.execute("UPDATE documents SET data=? WHERE kind=? AND id=?",(c.c.store._json(data),row["kind"],row["id"]))
    facts = inspect_outcome(c.c.store,operation(c,original["id"]))
    assert facts.state == "unknown" and facts.reference is None
    recovered = c.tools.recover_enterprise_operation(operation(c,original["id"]))
    assert recovered["status"] == "unknown" and recovered["execution_outcome"] == "unconfirmed"
    assert "HIDDEN" not in recovered["error"]


@pytest.mark.parametrize("cause",["grant","identity","goal_lease"])
def test_factual_recovery_after_authority_loss_preserves_result_without_execution_or_task_changes(adapter_case,cause):
    c = adapter_case
    _,ref,intent,_ = create(c,"prior-domain-commit")
    if cause == "grant":c.c.store.update("grants",c.grant["id"],c.user,{"revoked":True})
    elif cause == "goal_lease":
        c.c.store.update("tasks",c.task["id"],c.user,{"status":"cancelled","goal_version":2,"lease_epoch":9})
    else:
        from hive.auth import Auth
        auth = Auth(c.c.store)
        admin,_ = auth.register("outcome-admin@test.example","another outcome password","第二管理员",invite_token=auth.invite(c.user))
        with c.c.store._transaction() as connection:connection.execute("UPDATE users SET role='admin' WHERE id=?",(admin.user_id,))
        auth.set_member_status(c.c.store.principal(admin.user_id),c.user.user_id,{"enabled":False,"version":0,"reason":"实际停用"})
    before_task = c.c.store.system_get("tasks",c.task["id"],c.user.tenant_id)
    actual = operation(c,intent["origin"]["operation_id"])
    done = c.tools.recover_enterprise_operation(actual)
    assert done["status"] == "completed" and done["execution_outcome"] == "confirmed_domain_commit"
    assert done["receipt"]["enterprise_reference"]["reference_id"] == ref["reference_id"]
    assert "identity_value" not in json.dumps(done["receipt"])
    assert c.c.store.system_get("tasks",c.task["id"],c.user.tenant_id) == before_task
    with pytest.raises(AccessError):c.c.store.get("operations",done["id"],c.user)


def test_recovery_http_is_closed_current_owner_authorized_and_does_not_fabricate_unknown(adapter_case,client):
    c = adapter_case
    inv = c.mint("enterprise.supplier.source.create",c.registration("unknown-no-domain"))
    for body in ({"status":"completed"},{"evidence":"trust me"},{"output":{"fake":True}}, {"actor_kind":"human"}):
        assert client.post(f"/api/operations/{inv.operation_id}/recover-enterprise",json=body).status_code == 422
    recovered = client.post(f"/api/operations/{inv.operation_id}/recover-enterprise",json={})
    assert recovered.status_code == 200 and recovered.json()["status"] == "unknown"
    assert not c.c.store.list("enterprise_tool_intents",c.user)
    c.c.store.update("grants",c.grant["id"],c.user,{"revoked":True})
    before = operation(c,inv.operation_id)
    assert client.post(f"/api/operations/{inv.operation_id}/recover-enterprise",json={}).status_code == 403
    assert operation(c,inv.operation_id) == before


def test_automatic_fact_recovery_is_idempotent_without_event_or_version_churn(adapter_case):
    c = adapter_case
    inv = c.mint("enterprise.supplier.source.create",c.registration("unknown-idempotence"))
    first = c.tools.recover_enterprise_operation(operation(c,inv.operation_id))
    before_cursor = c.c.store.event_cursor(c.user)
    for _ in range(3):assert c.tools.recover_enterprise_operation(first) == first
    assert c.c.store.event_cursor(c.user) == before_cursor
    _,ref,intent,_ = create(c,"actual-idempotence")
    done = c.tools.recover_enterprise_operation(operation(c,intent["origin"]["operation_id"]))
    before_cursor = c.c.store.event_cursor(c.user)
    for _ in range(3):assert c.tools.recover_enterprise_operation(done) == done
    assert done["receipt"]["enterprise_reference"]["reference_id"] == ref["reference_id"]
    assert c.c.store.event_cursor(c.user) == before_cursor


def test_locked_recovery_rechecks_newer_real_commit_instead_of_downgrading_snapshot(adapter_case,monkeypatch):
    c = adapter_case
    _,ref,intent,_ = create(c,"lock-recheck")
    original = operation(c,intent["origin"]["operation_id"])
    from hive.enterprise import tool_outcomes
    actual_inspect = tool_outcomes.inspect_outcome
    calls = []
    def first_snapshot_unknown(*args,**kwargs):
        calls.append(1)
        return tool_outcomes.OutcomeFacts() if len(calls) == 1 else actual_inspect(*args,**kwargs)
    monkeypatch.setattr(tool_outcomes,"inspect_outcome",first_snapshot_unknown)
    recovered = c.tools.recover_enterprise_operation(original)
    assert len(calls) == 2 and recovered["status"] == "completed"
    assert recovered["receipt"]["enterprise_reference"]["reference_id"] == ref["reference_id"]


def test_fact_update_uses_one_actual_connection_including_postgres_pool_size_one(adapter_case):
    c = adapter_case
    _,ref,intent,_ = create(c,"single-connection-proof")
    store = c.c.store
    if hasattr(store,"pool"):
        store.pool.resize(min_size=1,max_size=1)
        assert store.pool.get_stats()["pool_max"] == 1
    done = c.tools.recover_enterprise_operation(operation(c,intent["origin"]["operation_id"]))
    assert done["status"] == "completed"
    assert done["receipt"]["enterprise_reference"]["reference_id"] == ref["reference_id"]


@pytest.mark.asyncio
async def test_missing_reference_after_real_withdrawal_is_restored_only_after_current_read_authority(adapter_case,client,monkeypatch):
    c = adapter_case
    args = c.registration("missing-ref-recovery")
    task,row = decision(c,args)
    original = EnterpriseToolAdapters._reference
    policy = AccessPolicy(c.c.store)
    from hive.enterprise.supplier_governance_contract import OPERATION_SOURCE
    object_key = OPERATION_SOURCE["registration"]
    denied_policy = []
    def withdraw(self,*args,**kwargs):
        denied_policy.append(policy.save(c.user,object_key,{"version":0,"actions":{},"fields":{"supplier_data":{"read":[]}}}))
        return original(self,*args,**kwargs)
    key = uuid.uuid4().hex
    with monkeypatch.context() as change:
        change.setattr(EnterpriseToolAdapters,"_reference",withdraw)
        with pytest.raises(AccessError):
            await c.tools.execute(c.user,task,"enterprise.supplier.source.create",args,key,decision_id=row["id"])
    intents = c.c.store.system_query("enterprise_tool_intents",c.user.tenant_id)
    assert len(intents) == 1 and intents[0]["committed"]
    intent = intents[0]
    actual = operation(c,intent["origin"]["operation_id"])
    assert actual["status"] == "unknown" and actual["execution_outcome"] == "domain_committed_reference_unavailable"
    assert not c.c.store.system_query("enterprise_tool_result_refs",c.user.tenant_id)
    assert client.post(f"/api/operations/{actual['id']}/recover-enterprise",json={}).status_code == 403
    policy.save(c.user,object_key,{"version":denied_policy[0]["version"],"actions":{},"fields":{}})
    def forbidden(*args,**kwargs):raise AssertionError("Original-key recovery cannot redispatch a domain write")
    monkeypatch.setattr(EnterpriseToolAdapters,"execute",forbidden)
    recovered = client.post(f"/api/operations/{actual['id']}/recover-enterprise",json={})
    assert recovered.status_code == 200, recovered.text
    assert recovered.json()["status"] == "completed" and recovered.json()["receipt"]["enterprise_reference"]["protected"]
    assert json.loads(recovered.json()["receipt"]["summary"])["source"]["id"] == intent["outcome"]["source_id"]
    again = await c.tools.execute(c.user,task,"enterprise.supplier.source.create",args,key,decision_id=row["id"])
    assert again["enterprise_reference"]["reference_id"] == recovered.json()["receipt"]["enterprise_reference"]["reference_id"]
    assert len(c.c.store.list("enterprise_tool_intents",c.user)) == 1


@pytest.mark.asyncio
async def test_cancellation_while_archiving_preserves_real_commit_and_pointer(adapter_case,monkeypatch):
    c = adapter_case
    args = c.registration("cancel-after-domain-commit")
    task,row = decision(c,args)
    entered,release,finished = Event(),Event(),Event()
    original = c.tools.archive
    def delayed(*args,**kwargs):
        entered.set()
        try:
            assert release.wait(20)
            return original(*args,**kwargs)
        finally:finished.set()
    monkeypatch.setattr(c.tools,"archive",delayed)
    running = asyncio.create_task(c.tools.execute(c.user,task,"enterprise.supplier.source.create",args,uuid.uuid4().hex,decision_id=row["id"]))
    try:
        assert await asyncio.to_thread(entered.wait,20)
        running.cancel()
        with pytest.raises(asyncio.CancelledError):await running
    finally:
        release.set()
        assert await asyncio.to_thread(finished.wait,20)
    intents = c.c.store.list("enterprise_tool_intents",c.user)
    assert len(intents) == 1 and intents[0]["committed"]
    actual = operation(c,intents[0]["origin"]["operation_id"])
    assert actual["status"] == "completed" and actual["execution_outcome"] == "confirmed_domain_commit"
    assert actual["receipt"]["enterprise_reference"]["protected"]


@pytest.mark.asyncio
@pytest.mark.parametrize("stage",["before_dispatch","unproved_executor_error"])
async def test_only_actual_host_pre_dispatch_boundary_proves_not_dispatched(adapter_case,monkeypatch,stage):
    c = adapter_case
    args = c.registration("pre-admission-proof")
    task,row = decision(c,args)
    if stage == "before_dispatch":
        original = c.tools.authorized
        calls = []
        def authorization(*args,**kwargs):
            calls.append(1)
            if len(calls)>1:raise AccessError("controlled pre-dispatch refusal")
            return original(*args,**kwargs)
        monkeypatch.setattr(c.tools,"authorized",authorization)
        error = AccessError
    else:
        def unavailable(*args,**kwargs):raise ValueError("executor outcome is not proved by exception type")
        monkeypatch.setattr(c.tools,"_dispatch_enterprise",unavailable)
        error = ValueError
    with pytest.raises(error):
        await c.tools.execute(c.user,task,"enterprise.supplier.source.create",args,uuid.uuid4().hex,decision_id=row["id"])
    rows = c.c.store.list("operations",c.user)
    assert len(rows) == 1
    actual = rows[0]
    assert not c.c.store.list("enterprise_tool_intents",c.user)
    assert (actual["status"],actual["execution_outcome"]) == (("failed","not_dispatched")
        if stage == "before_dispatch" else ("unknown","unconfirmed"))


@pytest.mark.asyncio
async def test_legacy_plain_completed_receipt_cannot_replay_as_enterprise_result(adapter_case,monkeypatch):
    c = adapter_case
    args = c.registration("legacy-unproved-completion")
    task,row = decision(c,args)
    key = uuid.uuid4().hex
    def unavailable(*args,**kwargs):raise ValueError("no proved domain outcome")
    with monkeypatch.context() as change:
        change.setattr(c.tools,"_dispatch_enterprise",unavailable)
        with pytest.raises(ValueError):
            await c.tools.execute(c.user,task,"enterprise.supplier.source.create",args,key,decision_id=row["id"])
    old = c.c.store.list("operations",c.user)[0]
    c.c.store.update("operations",old["id"],c.user,{"status":"completed","receipt":{"summary":"HIDDEN-fabricated result"}})
    # The stored key belongs to this exact operation and its actual decision.
    old = operation(c,old["id"])
    from hive.tools import ToolError
    with pytest.raises(ToolError):
        await c.tools.execute(c.user,task,"enterprise.supplier.source.create",args,old["operation_key"],decision_id=old["decision_id"])
    actual = operation(c,old["id"])
    assert actual["status"] == "unknown" and "HIDDEN" not in json.dumps(actual["receipt"])
