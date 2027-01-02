import uuid

import pytest
from test_enterprise_tool_delegations import bridge_case as bridge_fixture
from test_enterprise_tool_delegations import decimal_case as decimal_fixture
from test_enterprise_tool_delegations import decimal_pg_url as postgres_fixture
from test_enterprise_tool_protection import artifact, grant_revoke

from hive.memory import Memory
from hive.store import AccessError

bridge_case = bridge_fixture
decimal_case = decimal_fixture
decimal_pg_url = postgres_fixture


def test_private_partition_fingerprint_default_retrieval_and_same_root_only(bridge_case):
    c = bridge_case
    memory = Memory(c.store)
    first = memory.distill(c.user,c.task,artifact(c))
    assert first["scope"] == "private" and first["task_id"] == c.task["id"]
    c.store.update("memories",first["id"],c.user,{"status":"active"})
    ordinary = c.store.create("memories",{"problem":"实际业务","solution":"普通全局卡","status":"active",
                                            "successes":2,"failures":0},c.user)
    assert [x["id"] for x in memory.retrieve(c.user,"实际业务")] == [ordinary["id"]]
    assert {x["id"] for x in memory.retrieve(c.user,"实际业务",task=c.task)} == {first["id"],ordinary["id"]}
    other = c.store.create("tasks",{"title":c.task["title"],"goal":c.task["goal"],"status":"paused","mode":"hybrid",
        "grant_id":c.grant["id"],"goal_version":1,"policy_version":1,"lease_epoch":0},c.user)
    c.service.create(c.user,{**c.request,"root_task_id":other["id"],"idempotency_key":uuid.uuid4().hex})
    other = c.store.get("tasks",other["id"],c.user)
    second = memory.distill(c.user,other,artifact(c,other))
    assert second["id"] != first["id"] and second["fingerprint"] != first["fingerprint"]
    assert [x["id"] for x in memory.retrieve(c.user,"实际业务",task=other)] == [ordinary["id"]]
    grant_revoke(c)
    assert [x["id"] for x in memory.retrieve(c.user,"实际业务")] == [ordinary["id"]]
    with pytest.raises(AccessError):c.store.get("memories",first["id"],c.user)


def test_protected_artifact_cannot_promote_ordinary_global_card(bridge_case):
    c = bridge_case
    card = c.store.create("memories",{"problem":"普通卡","solution":"无企业内容","status":"candidate",
                                     "successes":1,"failures":0},c.user)
    with pytest.raises(ValueError,match="保护分区"):
        Memory(c.store).evaluate(c.user,card["id"],True,[artifact(c)["id"]])
