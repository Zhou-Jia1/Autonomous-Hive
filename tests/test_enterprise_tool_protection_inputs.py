import io
import json
import uuid

import pytest
from test_enterprise_tool_adapter_support import adapter_case as adapter_fixture
from test_enterprise_tool_adapter_support import supplier_context as supplier_fixture
from test_supplier_support import decimal_case as decimal_fixture
from test_supplier_support import decimal_pg_url as postgres_fixture

from hive.enterprise.tool_delegations import EnterpriseDelegationService
from hive.enterprise.tool_invocation import EnterpriseInvocationService, input_digest
from hive.enterprise.tool_read_access import MARKER, POINTER, ROOT_FIELD
from hive.store import AccessError

adapter_case = adapter_fixture
supplier_context = supplier_fixture
decimal_case = decimal_fixture
decimal_pg_url = postgres_fixture


def mint_for(c, task, delegation, tool, arguments):
    store, user = c.c.store, c.user
    current = store.get("tasks",task["id"],user)
    decision = store.create("decisions",{"status":"recorded","goal_version":1,"policy_version":1,"step":0,
        "decision":{"action":"tool","tool":tool,"arguments":arguments}},user,task_id=task["id"])
    operation = store.create("operations",{"name":tool,"arguments":arguments,"operation_key":uuid.uuid4().hex,
        "input_digest":input_digest(tool,arguments),"decision_id":decision["id"],"status":"started","step":0,
        "grant_version":c.grant["version"],"grant_id":c.grant["id"],"lease_epoch":current["lease_epoch"],
        "task_goal_version":1,"policy_version":1,"owner_identity_version":user.identity_version},user,task_id=task["id"])
    return EnterpriseInvocationService(store).mint(user,task["id"],operation["id"],delegation["id"])


def test_actual_upload_before_binding_then_create_and_attach_keeps_current_access_gate(adapter_case):
    c = adapter_case
    store = c.c.store
    task = store.create("tasks",{"title":"原件先上传","goal":"按实际原件准备内部提案","mode":"hybrid",
        "status":"paused","grant_id":c.grant["id"],"goal_version":1,"policy_version":1,"step":0,"lease_epoch":1},c.user)
    data = b"HIDDEN-immutable owner input before enterprise binding"
    original = c.tools.materials.upload(c.user,task["id"],"before.txt",io.BytesIO(data))
    assert not any(key in original for key in (MARKER,POINTER,ROOT_FIELD))
    delegation = EnterpriseDelegationService(store).create(c.user,{
        "root_task_id":task["id"],"tool_names":c.delegation["tool_names"],
        "supplier_operations":c.delegation["supplier_operations"],
        "resource_bindings":c.delegation["resource_bindings"],"source_scope":"team",
        "review_definition_id":c.definition["id"],"allow_descendants":False,
        "reason":"本人先上传不可变输入后绑定明确业务范围","idempotency_key":uuid.uuid4().hex})
    assert original["created_at"] <= delegation["issued_at"]
    assert c.tools.materials.path(c.user,original["id"])[1].read_bytes() == data
    with pytest.raises(ValueError):store.update("materials",original["id"],c.user,{"created_at":delegation["issued_at"]})
    store.update("tasks",task["id"],c.user,{"status":"running"})

    def run(tool,args):return c.adapter.execute(mint_for(c,task,delegation,tool,args),args)

    receipt = run("enterprise.supplier.source.create",c.registration("prebind-real-source"))
    source_intent = c.intent(receipt)
    source = c.c.records.get(c.user,source_intent["outcome"]["source_id"])
    attached = run("enterprise.materials.attach",{"intent_id":"prebind-real-attach","source_id":source["id"],
        "source_version":source["version"],"origin":{"kind":"task_input","material_id":original["id"],
        "expected_sha256":original["sha256"],"expected_bytes":len(data),"display_name":"original.txt"}})
    attach_intent = c.intent(attached)
    assert attach_intent["committed"] and attach_intent["outcome"]["source_id"] == source["id"]
    # A later service update promotes the old input to explicit immutable tags.
    promoted = store.update("materials",original["id"],c.user,{})
    assert promoted[ROOT_FIELD] == task["id"] and promoted[POINTER] == delegation["id"]
    fresh = c.tools.materials.upload(c.user,task["id"],"after.txt",io.BytesIO(data))
    with store._transaction() as connection:
        for identifier in (original["id"],fresh["id"]):
            row = connection.execute("SELECT data FROM documents WHERE kind='materials' AND id=?",(identifier,)).fetchone()
            fields = json.loads(row["data"])
            for key in (MARKER,POINTER,ROOT_FIELD):fields.pop(key)
            connection.execute("UPDATE documents SET data=? WHERE kind='materials' AND id=?",(store._json(fields),identifier))
    for identifier in (original["id"],fresh["id"]):
        with pytest.raises(AccessError):c.tools.materials.path(c.user,identifier)
    store.update("grants",c.grant["id"],c.user,{"revoked":True})
    for identifier in (original["id"],fresh["id"]):
        with pytest.raises(AccessError):c.tools.materials.path(c.user,identifier)
