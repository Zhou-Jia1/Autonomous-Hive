import json
import uuid

import pytest
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient
from test_enterprise_tool_delegations import bridge_case as bridge_fixture
from test_enterprise_tool_delegations import decimal_case as decimal_fixture
from test_enterprise_tool_delegations import decimal_pg_url as postgres_fixture

from hive.auth import Auth, SecretVault
from hive.colony_api import install_colony_routes
from hive.enterprise.permissions import AccessPolicy
from hive.runtime import Runtime

bridge_case = bridge_fixture
decimal_case = decimal_fixture
decimal_pg_url = postgres_fixture


@pytest.mark.parametrize("loss",["field","delegation"])
def test_two_users_current_agent_rest_store_views_hide_private_context_without_mutating_compute(bridge_case,loss):
    c = bridge_case
    auth = Auth(c.store)
    _, own_token = auth.login("decimal@test.example","decimal test password")
    other, other_token = auth.register(uuid.uuid4().hex+"@agent-view.test","agent view password","其他成员",
                                      invite_token=auth.invite(c.user))
    runtime = Runtime(c.store,SecretVault(c.store.data_dir),c.store.data_dir)
    roster = runtime.colony_engine.colony.ensure(c.user.tenant_id,c.user.user_id)
    agent = c.store.system_mutate("agents",roster[0]["id"],c.user.tenant_id,lambda current:{
        "mission_id":c.task["id"],"focus_id":None,"name":"HIDDEN-dynamic-name","state":"acting",
        "detail":"HIDDEN-current-work","gene":{"secret":"HIDDEN-private-gene"},
        "specialisation":["HIDDEN-private-specialisation"],"thresholds":{"HIDDEN-stale-gene-key":.01},
        "load":.8,"stats":{"done":73,"failed":11,"tokens":9000001}})
    raw_before = c.store.system_get("agents",agent["id"],c.user.tenant_id)

    def all_views(user):
        direct = c.store.get("agents",agent["id"],user)
        listing = next(row for row in c.store.list("agents",user) if row["id"]==agent["id"])
        query = c.store.query("agents",user,filters={"id":agent["id"]},limit=1)[0]
        return direct,listing,query

    for view in all_views(other):
        assert "HIDDEN" not in json.dumps(view,ensure_ascii=False)
        assert view["projection_restricted"] and view["mission_id"] is None and view["load"] == 0
        assert view["stats"]["tokens"] == 0
    own = all_views(c.user)[0]
    assert own["detail"] == "HIDDEN-current-work" and own["projection_restricted"] is False
    assert "HIDDEN-dynamic-name" not in json.dumps(own) and "gene" not in own
    assert "HIDDEN-stale-gene-key" not in json.dumps(own)

    app = FastAPI()
    def principal(request: Request):
        return auth.authenticate(request.headers["authorization"].removeprefix("Bearer "))
    install_colony_routes(app,c.store,runtime,principal)
    with TestClient(app) as client:
        response = client.get("/api/colony",headers={"authorization":"Bearer "+other_token})
        assert response.status_code == 200 and "HIDDEN" not in response.text
        assert response.json()["division_of_labour"] == 0
        current = client.get("/api/colony",headers={"authorization":"Bearer "+own_token})
        assert "HIDDEN-current-work" in current.text
        assert "HIDDEN-dynamic-name" not in current.text and "HIDDEN-private-gene" not in current.text
        if loss == "field":
            AccessPolicy(c.store).save(c.user,"supplier",{"version":0,"actions":{},"fields":{"qualification":{"read":[]}}})
        else:
            c.service.revoke(c.user,c.delegation["id"],1,"当前观察授权撤销")
        hidden = client.get("/api/colony",headers={"authorization":"Bearer "+own_token})
        assert hidden.status_code == 200 and "HIDDEN" not in hidden.text
        assert hidden.json()["division_of_labour"] == 0
    for view in all_views(c.user):
        assert "HIDDEN" not in json.dumps(view,ensure_ascii=False) and view["projection_restricted"]
    assert c.store.system_get("agents",agent["id"],c.user.tenant_id) == raw_before
