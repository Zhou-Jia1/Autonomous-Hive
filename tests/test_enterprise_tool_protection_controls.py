import json
import time

import pytest
from test_enterprise_tool_delegations import bridge_case as bridge_fixture
from test_enterprise_tool_delegations import decimal_case as decimal_fixture
from test_enterprise_tool_delegations import decimal_pg_url as postgres_fixture

from hive.enterprise.tool_read_access import (
    MARKER,
    POINTER,
    ROOT_FIELD,
    control_metadata,
    control_tree_metadata,
    delegation_control_scope,
)
from hive.store import AccessError

bridge_case = bridge_fixture
decimal_case = decimal_fixture
decimal_pg_url = postgres_fixture


def child(c, parent):
    return c.store.create("tasks", {"title":"HIDDEN-子蜂标题", "goal":"HIDDEN-子蜂资料",
        "status":"running", "mode":"hybrid", "parent_id":parent["id"], "root_id":c.task["id"],
        "grant_id":c.grant["id"], "lease_epoch":3}, c.user)


def test_owner_control_enumerates_complete_lineage_after_loss_without_business_payload(bridge_case):
    c = bridge_case
    first = child(c,c.task)
    second = child(c,first)
    leaf = child(c,second)
    # A declared root_id without the actual parent chain grants no control.
    unrelated = c.store.create("tasks",{"title":"HIDDEN-other", "goal":"HIDDEN-other","status":"running"},c.user)
    with c.store._transaction() as connection:
        row = connection.execute("SELECT data FROM documents WHERE kind='tasks' AND id=?",(unrelated["id"],)).fetchone()
        data = {**json.loads(row["data"]),"root_id":c.task["id"]}
        connection.execute("UPDATE documents SET data=? WHERE kind='tasks' AND id=?",(c.store._json(data),unrelated["id"]))
    c.store.update("grants",c.grant["id"],c.user,{"revoked":True})
    with c.store._connect() as connection:
        meta = control_metadata(c.store,connection,c.user,leaf["id"])
    assert meta[ROOT_FIELD] == c.task["id"] and "goal" not in meta
    with pytest.raises(AccessError), c.store._connect() as connection:
        control_tree_metadata(c.store,connection,c.user,c.task["id"])
    collected, cursor = [], None
    with delegation_control_scope(c.store,c.user,root_task_id=c.task["id"]):
        while True:
            with c.store._connect() as connection:
                page = control_tree_metadata(c.store,connection,c.user,c.task["id"],after_id=cursor,limit=1)
            assert "HIDDEN" not in json.dumps(page) and set(page) == {"tasks","next_cursor"}
            collected.extend(page["tasks"])
            cursor = page["next_cursor"]
            if cursor is None:break
        assert {row["id"] for row in collected} == {c.task["id"],first["id"],second["id"],leaf["id"]}
        for row in collected:
            stopped = c.store.update("tasks",row["id"],c.user,{"status":"cancelled",
                "lease_epoch":row.get("lease_epoch",0)+1,"lease_until":0,
                "cancellation_kind":"owner_control","cancellation_reason":"用户取消了此任务。"})
            assert stopped["status"] == "cancelled" and "goal" not in stopped
        with pytest.raises(AccessError):c.store.get("tasks",unrelated["id"],c.user)
    assert c.store.system_get("tasks",leaf["id"],c.user.tenant_id)["goal"] == "HIDDEN-子蜂资料"


def test_metadata_control_can_stop_broken_or_orphan_binding_but_cannot_revive_or_export(bridge_case):
    c = bridge_case
    broken = child(c,c.task)
    orphan = child(c,broken)
    with c.store._transaction() as connection:
        for task in (broken,orphan):
            row = connection.execute("SELECT data FROM documents WHERE kind='tasks' AND id=?",(task["id"],)).fetchone()
            data = json.loads(row["data"])
            if task is broken:data.pop(MARKER)
            else:data["parent_id"] = "missing-real-parent"
            connection.execute("UPDATE documents SET data=? WHERE kind='tasks' AND id=?",(c.store._json(data),task["id"]))
    with pytest.raises(AccessError):c.store.get("tasks",broken["id"],c.user)
    with delegation_control_scope(c.store,c.user,delegation_id=c.delegation["id"]):
        with c.store._connect() as connection:
            ids = {row["id"] for row in control_tree_metadata(c.store,connection,c.user,c.task["id"])["tasks"]}
        assert {broken["id"],orphan["id"]} <= ids
        for changes in ({"status":"queued"},{"status":"running"},{"lease_epoch":1},
                        {"lease_until":time.time()+120},{"cancellation_reason":"HIDDEN-user text"},
                        {"goal":"HIDDEN-new"},{POINTER:"other"}):
            with pytest.raises(AccessError):c.store.update("tasks",broken["id"],c.user,changes)
        stopped = c.store.update("tasks",broken["id"],c.user,{"status":"paused","lease_until":0,"lease_epoch":4})
        assert stopped["status"] == "paused" and "goal" not in stopped
    raw = c.store.system_get("tasks",broken["id"],c.user.tenant_id)
    assert MARKER not in raw and raw[POINTER] == c.delegation["id"] and raw["goal"] == "HIDDEN-子蜂资料"
    with pytest.raises(AccessError):c.store.get("tasks",broken["id"],c.user)
