import threading
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager

import pytest
from test_enterprise_tool_adapter_support import adapter_case as adapter_fixture
from test_enterprise_tool_adapter_support import supplier_context as supplier_fixture
from test_enterprise_tool_delegations import bridge_case as bridge_fixture
from test_enterprise_tool_delegations import key, wait_named_advisory
from test_supplier_support import decimal_case as decimal_fixture
from test_supplier_support import decimal_pg_url as postgres_fixture

from hive.auth import SecretVault
from hive.enterprise.tool_delegations import EnterpriseDelegationService
from hive.runtime import Runtime
from hive.store import AccessError, ConflictError

adapter_case = adapter_fixture
bridge_case = bridge_fixture
supplier_context = supplier_fixture
decimal_case = decimal_fixture
decimal_pg_url = postgres_fixture


def labels(store,monkeypatch):
    local = threading.local()
    original = store._transaction

    @contextmanager
    def transaction():
        with original() as connection:
            if hasattr(store,"pool") and getattr(local,"name",None):
                connection.execute("SELECT set_config('application_name',?,true)",(local.name,))
            yield connection
    monkeypatch.setattr(store,"_transaction",transaction)
    return local


def counts(store):
    with store._connect() as connection:
        return tuple(connection.execute("SELECT COUNT(*) AS n FROM documents WHERE kind=?",(kind,)).fetchone()["n"]
                     for kind in ("enterprise_records","enterprise_tool_intents","enterprise_tool_resource_bindings"))


@pytest.mark.parametrize("cause",["grant","cancel"])
def test_real_public_authority_change_wins_before_waiting_domain_effect(adapter_case,monkeypatch,cause):
    c = adapter_case
    store = c.c.store
    before = counts(store)
    mutation_kind, identifier, change = (("grants",c.grant["id"],{"revoked":True}) if cause=="grant" else
        ("tasks",c.task["id"],{"status":"cancelled","lease_epoch":2}))
    if not hasattr(store,"pool"):
        store.update(mutation_kind,identifier,c.user,change)
        with pytest.raises(AccessError):c.run("enterprise.supplier.source.create",c.registration())
        assert counts(store) == before
        return
    local = labels(store,monkeypatch)
    entered, release = threading.Event(), threading.Event()
    original_get = store._get
    mutation_name, effect_name = "auth-write-"+key(), "auth-effect-"+key()

    def get(connection,kind,doc_id,user,*,write=False):
        value = original_get(connection,kind,doc_id,user,write=write)
        if write and kind==mutation_kind and doc_id==identifier and getattr(local,"name",None)==mutation_name:
            entered.set()
            assert release.wait(15)
        return value
    monkeypatch.setattr(store,"_get",get)

    def mutate():
        local.name = mutation_name
        return store.update(mutation_kind,identifier,c.user,change)

    def effect():
        local.name = effect_name
        return c.run("enterprise.supplier.source.create",c.registration())

    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(mutate)
        assert entered.wait(10)
        second = pool.submit(effect)
        try:
            wait_named_advisory(store,effect_name)
            assert not second.done()
        finally:
            release.set()
        first.result(timeout=15)
        with pytest.raises(AccessError):second.result(timeout=15)
    assert counts(store) == before


@pytest.mark.parametrize("writer",["grant","field","organisation"])
def test_actual_domain_effect_commit_is_retained_before_waiting_grant_revocation(adapter_case,monkeypatch,writer):
    c = adapter_case
    store = c.c.store
    if writer == "field":
        from hive.enterprise.permissions import AccessPolicy
        mutate = lambda: AccessPolicy(store).save(c.user,"supplier",{
            "version":0,"actions":{},"fields":{"qualification":{"read":[]}}})
    elif writer == "organisation":
        from hive.enterprise.organisation import (
            AssignmentCreate,
            AssignmentPatch,
            OrganisationService,
            PositionCreate,
        )
        from hive.enterprise.permissions import AccessPolicy
        org = OrganisationService(store)
        position = org.create_position(c.user,PositionCreate(name="真实供应商资料读取岗位",unit_id=c.c.unit["id"],code=key()))
        assignment = org.create_assignment(c.user,AssignmentCreate(user_id=c.user.user_id,position_id=position["id"]))
        AccessPolicy(store).save(c.user,"supplier",{"version":0,"actions":{},
            "fields":{"qualification":{"read":[{"type":"position","id":position["id"]}]}}})
        mutate = lambda: org.update_assignment(c.user,assignment["id"],AssignmentPatch(version=assignment["version"],active=False))
    else:
        mutate = lambda: store.update("grants",c.grant["id"],c.user,{"revoked":True})
    before = counts(store)
    if not hasattr(store,"pool"):
        c.run("enterprise.supplier.source.create",c.registration())
        mutate()
    else:
        local = labels(store,monkeypatch)
        entered, release = threading.Event(), threading.Event()
        original = c.adapter.supplier.base.admit
        effect_name, mutation_name = "fx-first-"+key(), "grant-after-"+key()

        def admitted(connection,user):
            current = original(connection,user)
            if getattr(local,"name",None)==effect_name:
                entered.set()
                assert release.wait(15)
            return current
        monkeypatch.setattr(c.adapter.supplier.base,"admit",admitted)

        def effect():
            local.name = effect_name
            return c.run("enterprise.supplier.source.create",c.registration())

        def revoke():
            local.name = mutation_name
            return mutate()

        with ThreadPoolExecutor(max_workers=2) as pool:
            first = pool.submit(effect)
            assert entered.wait(10)
            second = pool.submit(revoke)
            try:
                wait_named_advisory(store,mutation_name)
                assert not second.done()
            finally:
                release.set()
            # Publication of a new task reference may race with later revocation.
            # Actual domain outcome must survive even if that publication denies.
            try:first.result(timeout=15)
            except AccessError:pass
            second.result(timeout=15)
    after = counts(store)
    assert after == (before[0]+1,before[1]+1,before[2]+1)
    with store._connect() as connection:
        row = connection.execute("SELECT data FROM documents WHERE kind='enterprise_tool_intents' AND task_id=?",
                                 (c.task["id"],)).fetchone()
        import json
        actual = json.loads(row["data"])
    assert actual["committed"] and actual["outcome"]["source_id"]


@pytest.mark.parametrize("winner",["claim","delegation"])
def test_first_binding_and_actual_claim_serialize_without_phantom_skip(bridge_case,monkeypatch,winner):
    c = bridge_case
    root = c.store.create("tasks",{"title":"首次授权竞争","goal":"明确业务范围","mode":"hybrid","status":"queued",
        "grant_id":c.grant["id"],"goal_version":1,"policy_version":1,"step":0,"lease_epoch":0},c.user)
    runtime = Runtime(c.store,SecretVault(c.store.data_dir),c.store.data_dir)
    service = EnterpriseDelegationService(c.store)
    request = {**c.request,"root_task_id":root["id"],"idempotency_key":key()}
    if not hasattr(c.store,"pool"):
        if winner=="claim":
            runtime.claim(c.user,root["id"])
            with pytest.raises(ConflictError):service.create(c.user,request)
        else:
            bound = service.create(c.user,request)
            assert runtime.claim(c.user,root["id"])["enterprise_delegation_id"] == bound["id"]
        return
    local = labels(c.store,monkeypatch)
    entered, release = threading.Event(), threading.Event()
    claim_name, delegation_name = "first-claim-"+key(), "first-bind-"+key()
    original_get, original_root = c.store._get, service._root

    def get(connection,kind,identifier,user,*,write=False):
        actual = original_get(connection,kind,identifier,user,write=write)
        if winner=="claim" and write and kind=="tasks" and identifier==root["id"] and getattr(local,"name",None)==claim_name:
            entered.set()
            assert release.wait(15)
        return actual

    def root_check(connection,user,identifier):
        actual = original_root(connection,user,identifier)
        if winner=="delegation" and identifier==root["id"]:
            entered.set()
            assert release.wait(15)
        return actual

    monkeypatch.setattr(c.store,"_get",get)
    monkeypatch.setattr(service,"_root",root_check)

    def claim():
        local.name = claim_name
        return runtime.claim(c.user,root["id"])

    def delegate():
        local.name = delegation_name
        return service.create(c.user,request)

    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(claim if winner=="claim" else delegate)
        assert entered.wait(10)
        second = pool.submit(delegate if winner=="claim" else claim)
        try:
            wait_named_advisory(c.store,delegation_name if winner=="claim" else claim_name)
            assert not second.done()
        finally:
            release.set()
        result = first.result(timeout=15)
        if winner=="claim":
            with pytest.raises(ConflictError):second.result(timeout=15)
            assert c.store.get("tasks",root["id"],c.user).get("enterprise_delegation_id") is None
        else:
            assert second.result(timeout=15)["enterprise_delegation_id"] == result["id"]
