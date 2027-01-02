import json
import uuid

import pytest
from test_enterprise_tool_delegations import bridge_case as bridge_fixture
from test_enterprise_tool_delegations import decimal_case as decimal_fixture
from test_enterprise_tool_delegations import decimal_pg_url as postgres_fixture

from hive.auth import Auth
from hive.enterprise.permissions import AccessPolicy
from hive.enterprise.tool_read_access import (
    MARKER,
    POINTER,
    ROOT_FIELD,
    control_metadata,
    delegation_control_scope,
    require_task_read,
)
from hive.store import AccessError

bridge_case = bridge_fixture
decimal_case = decimal_fixture
decimal_pg_url = postgres_fixture


def artifact(c, task=None):
    return c.store.create("artifacts", {"status": "verified", "summary": "HIDDEN-报告内容",
        "output": {"value": "HIDDEN-业务字段"}, "lessons": []}, c.user, task_id=(task or c.task)["id"])


def grant_revoke(c):
    c.store.update("grants",c.grant["id"],c.user,{"revoked": True})


def test_current_history_read_and_actual_mint_do_not_recurse(bridge_case):
    c = bridge_case
    row = artifact(c)
    for state in ("paused","completed"):
        c.store.update("tasks",c.task["id"],c.user,{"status": state})
        assert c.store.get("artifacts",row["id"],c.user)["output"]["value"] == "HIDDEN-业务字段"
        with c.store._read_snapshot() as connection:
            current = require_task_read(c.store,connection,c.user,c.task["id"])
            assert current["root_task_id"] == c.task["id"] and current["user"] == c.user
    c.running()
    _, operation = c.intent()
    assert c.mint(operation).operation_id == operation["id"]


@pytest.mark.parametrize("cause",["grant","field","delegation"])
def test_old_artifacts_operations_events_and_totals_are_not_read_authority(bridge_case,cause):
    c = bridge_case
    row = artifact(c)
    _, operation = c.intent()
    # Old source-linked events may have no task_id and no saved protection tag.
    with c.store._transaction() as connection:
        legacy = c.store._event(connection,c.user,None,"legacy.task.changed",{"id":c.task["id"]},
                                source_kind="tasks",source_id=c.task["id"])
        connection.execute("UPDATE events SET payload=? WHERE id=?",
                           (c.store._json({"id":c.task["id"]}),legacy["id"]))
    before = c.store.events(c.user,limit=1000)
    assert any(e["task_id"] is None and e["payload"].get("id") == c.task["id"] for e in before)
    if cause == "grant":
        grant_revoke(c)
    elif cause == "field":
        AccessPolicy(c.store).save(c.user,"supplier",{"version":0,"actions":{},"fields":{"qualification":{"read":[]}}})
    else:
        c.service.revoke(c.user,c.delegation["id"],1,"实际撤销")
    for kind,identifier in (("tasks",c.task["id"]),("artifacts",row["id"]),("operations",operation["id"])):
        with pytest.raises(AccessError):c.store.get(kind,identifier,c.user)
    assert c.store.list("artifacts",c.user) == []
    assert c.store.query("artifacts",c.user,limit=1) == []
    assert c.store.counts("artifacts",c.user) == {}
    with pytest.raises(AccessError):c.store.observe_universe(c.user,c.task["id"])
    events = c.store.events(c.user,limit=1000)
    assert not any(e["task_id"] == c.task["id"] or e["payload"].get("id") in {c.task["id"],row["id"]} for e in events)
    assert "HIDDEN" not in json.dumps(events,ensure_ascii=False)


def test_query_filters_before_limit_offset_and_does_not_starve_visible_records(bridge_case):
    c = bridge_case
    for _ in range(66):artifact(c)
    first = c.store.create("artifacts",{"status":"verified","summary":"普通公开于本人资料"},c.user)
    second = c.store.create("artifacts",{"status":"verified","summary":"下一份普通资料"},c.user)
    grant_revoke(c)
    assert [x["id"] for x in c.store.query("artifacts",c.user,limit=1)] == [first["id"]]
    assert [x["id"] for x in c.store.query("artifacts",c.user,limit=1,offset=1)] == [second["id"]]
    assert c.store.counts("artifacts",c.user) == {"verified":2}


def test_protection_tags_inherited_and_cannot_be_removed_or_shared(bridge_case):
    c = bridge_case
    row = artifact(c)
    assert row[POINTER] == c.delegation["id"] and row[ROOT_FIELD] == c.task["id"]
    for changes in ({MARKER:None},{POINTER:"other"},{ROOT_FIELD:"other"},{"scope":"team"}):
        with pytest.raises(AccessError):c.store.update("artifacts",row["id"],c.user,changes)
    with pytest.raises(AccessError):
        c.store.create("artifacts",{"summary":"禁止扩大"},c.user,scope="team",task_id=c.task["id"])
    child = c.store.create("tasks",{"title":"子蜂","goal":"HIDDEN-子蜂业务","mode":"hybrid","status":"queued",
        "grant_id":c.grant["id"],"parent_id":c.task["id"],"root_id":c.task["id"],"parent_goal_version":1},c.user)
    assert child[POINTER] == c.delegation["id"] and child[MARKER] == c.task[MARKER]
    with pytest.raises(AccessError):c.store.update("tasks",child["id"],c.user,{"root_id":"other"})


def test_raw_missing_root_marker_cannot_fall_back_to_legacy(bridge_case):
    c = bridge_case
    row = artifact(c)
    with c.store._transaction() as connection:
        raw = connection.execute("SELECT data FROM documents WHERE kind='tasks' AND id=?",(c.task["id"],)).fetchone()
        data = json.loads(raw["data"])
        for key in (MARKER,POINTER,ROOT_FIELD):data.pop(key,None)
        connection.execute("UPDATE documents SET data=? WHERE kind='tasks' AND id=?",(c.store._json(data),c.task["id"]))
    with pytest.raises(AccessError):c.store.get("tasks",c.task["id"],c.user)
    with pytest.raises(AccessError):c.store.get("artifacts",row["id"],c.user)


def test_control_scope_is_metadata_only_preserves_payload_and_can_revoke(bridge_case):
    c = bridge_case
    row = artifact(c)
    original = c.store.get("tasks",c.task["id"],c.user)
    grant_revoke(c)
    with c.store._connect() as connection:
        safe = control_metadata(c.store,connection,c.user,c.task["id"])
    assert "goal" not in safe and "title" not in safe
    with delegation_control_scope(c.store,c.user,delegation_id=c.delegation["id"]):
        projected = c.store.get("tasks",c.task["id"],c.user)
        assert "goal" not in projected and "title" not in projected
        changed = c.store.update("tasks",c.task["id"],c.user,{"status":"paused","lease_epoch":8})
        assert "goal" not in changed and "title" not in changed
        with pytest.raises(AccessError):c.store.update("tasks",c.task["id"],c.user,{"goal":"overwrite"})
        with pytest.raises(AccessError):c.store.get("artifacts",row["id"],c.user)
        revoked = c.service.revoke(c.user,c.delegation["id"],1,"失去业务读取后仍可本人撤销")
        assert revoked["revoked"]
    with c.store._connect() as connection:
        data = json.loads(connection.execute("SELECT data FROM documents WHERE kind='tasks' AND id=?",
                                             (c.task["id"],)).fetchone()["data"])
    assert data["goal"] == original["goal"] and data["title"] == original["title"]
    assert data[MARKER] == original[MARKER]


def test_scope_cannot_change_identity_and_agent_cannot_enter_user_control(bridge_case):
    c = bridge_case
    from hive.enterprise.tool_invocation import invocation_scope
    c.running()
    _, operation = c.intent()
    invocation = c.mint(operation)
    with invocation_scope(invocation), pytest.raises(AccessError), delegation_control_scope(c.store,c.user,root_task_id=c.task["id"]):
        pass
    other,_ = Auth(c.store).register(uuid.uuid4().hex+"@protection.test","test protection password","独立租户")
    with pytest.raises(AccessError), delegation_control_scope(c.store,other,delegation_id=c.delegation["id"]):
        pass


def test_current_field_access_can_be_restored_without_recreating_old_result(bridge_case):
    c = bridge_case
    row = artifact(c)
    policies = AccessPolicy(c.store)
    denied = policies.save(c.user,"supplier",{"version":0,"actions":{},"fields":{"qualification":{"read":[]}}})
    with pytest.raises(AccessError):c.store.get("artifacts",row["id"],c.user)
    policies.save(c.user,"supplier",{"version":denied["version"],"actions":{},"fields":{}})
    assert c.store.get("artifacts",row["id"],c.user)["version"] == row["version"]


def test_reenabled_identity_does_not_restore_old_task_data_or_memory(bridge_case):
    c = bridge_case
    auth = Auth(c.store)
    admin,_ = auth.register(uuid.uuid4().hex+"@read-epoch.test","read protection password","第二管理员",
                            invite_token=auth.invite(c.user))
    with c.store._transaction() as connection:
        connection.execute("UPDATE users SET role='admin' WHERE id=?",(admin.user_id,))
    admin = c.store.principal(admin.user_id)
    row = artifact(c)
    auth.set_member_status(admin,c.user.user_id,{"enabled":False,"version":0,"reason":"实际停用"})
    with pytest.raises(AccessError):c.store.get("artifacts",row["id"],c.user)
    auth.set_member_status(admin,c.user.user_id,{"enabled":True,"version":1,"reason":"实际重开"})
    current = c.store.principal(c.user.user_id)
    with pytest.raises(AccessError):c.store.get("artifacts",row["id"],current)
    with c.store._connect() as connection:
        assert "goal" not in control_metadata(c.store,connection,current,c.task["id"])
