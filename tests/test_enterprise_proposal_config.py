"""Owner HTTP controls and actual SQLite/PostgreSQL mapping revisions."""
import importlib.util
import uuid
from concurrent.futures import ThreadPoolExecutor
from threading import Event

import pytest
from fastapi import HTTPException, Request
from fastapi.testclient import TestClient
from test_enterprise_tool_adapter_support import adapter_case as adapter_fixture
from test_supplier_support import decimal_case, decimal_pg_url  # noqa: F401
from test_supplier_support import supplier_context as supplier_fixture

from hive.api import create_app
from hive.auth import Auth
from hive.enterprise.processes import DEFINITIONS
from hive.enterprise.records import stable_id
from hive.store import AccessError

PREFIX = "/api/enterprise/proposal-mappings"
MAPPINGS = "enterprise_proposal_mappings"
supplier_context = supplier_fixture
adapter_case = adapter_fixture


@pytest.fixture(autouse=True)
def forbidden_model(monkeypatch):
    from hive.provider import ModelProvider
    async def forbidden(*args,**kwargs):raise AssertionError("Mapping publication never calls a model")
    monkeypatch.setattr(ModelProvider,"request",forbidden)


@pytest.fixture
def config_case(supplier_context):
    c = supplier_context
    c.user = c.store.principal(c.user.user_id)
    c.schema = {"type":"object","properties":{"legal":{"type":"string"},"day":{"type":"string"}},
                "required":["legal","day"],"additionalProperties":False}
    c.definition = c.processes.create_definition(c.user,{"name":"实际AI节点映射模板","nodes":[
        {"id":"draft","type":"ai","goal":"仅整理内部声明提案","output_schema":c.schema,"next":"review"},
        {"id":"review","type":"approval","approval":"all","assignee_ids":[c.user.user_id],"next":"end"},
        {"id":"end","type":"end"}]})
    c.app = create_app(c.store.data_dir,run_workers=False,database_url=getattr(c.store,"database_url",None))
    # Root installs feature API routers before its SPA catch-all. This isolated
    # module harness removes only that static fallback, rather than shadowing
    # later test-installed GET routes with an unrelated frontend 404.
    c.app.router.routes[:] = [route for route in c.app.router.routes if getattr(route,"path",None) != "/{path:path}"]
    def current(request:Request):
        try:return c.app.state.auth.authenticate(request.cookies.get("hive_session") or "")
        except AccessError as error:raise HTTPException(401,"当前身份无效。") from error
    # The initial real HTTP red phase sees an absent route, rather than a
    # collection ImportError. The completed implementation installs normally.
    if hasattr(c.app.state,"enterprise_proposal_mappings"):
        c.config = c.app.state.enterprise_proposal_mappings
    elif importlib.util.find_spec("hive.enterprise.proposal_api"):
        from hive.enterprise.proposal_api import install_proposal_routes
        c.config = install_proposal_routes(c.app,c.app.state.store,current)
    with TestClient(c.app) as client:
        c.client = client
        assert client.post("/api/auth/login",json={"email":c.user.email,"password":"decimal test password"}).status_code == 200
        yield c


def body(c, *, previous=None, key=None):
    return {"definition_id":c.definition["id"],"definition_version":c.definition["version"],
        "previous_id":previous["id"] if previous else None,"previous_version":previous["version"] if previous else None,
        "revision":previous["revision"]+1 if previous else 1,"idempotency_key":key or uuid.uuid4().hex,
        "reason":"本人按真实模板发布严格业务提案映射","spec":{
            "source_node_id":"draft","expected_output_schema_digest":stable_id(c.schema),
            "target_adapter":"supplier_governance_v1","target_operation":"registration",
            "field_map":[{"output_json_pointer":"/legal","target_dto_field":"/data/legal_name","conversion_id":"identity"},
                         {"output_json_pointer":"/day","target_dto_field":"/data/submitted_date","conversion_id":"iso_date"}],
            "fixed_fields":{"/reason":"内部声明，非外部认证","/data/supplier_id":c.supplier["id"],
                "/data/jurisdiction":"LOCAL","/data/identity_value":"DECLARED-SYNTHETIC",
                "/data/responsible_user_id":c.user.user_id},"material_output_binding":None}}


def publish(c, request=None):
    result = c.client.post(PREFIX,json=request or body(c))
    assert result.status_code == 200,result.text
    return result.json()


@pytest.mark.parametrize("operation,field",[("scope_policy","buyer_id"),("risk","previous_risk_id"),
                                           ("capability","previous_capability_id")])
def test_formal_optional_reference_null_is_preserved_without_becoming_a_synthetic_id(config_case,operation,field):
    c = config_case
    from hive.enterprise.proposal_models import OPERATION_MODELS
    assert {"type":"null"} in OPERATION_MODELS[operation].model_json_schema()["properties"][field]["anyOf"]
    request = body(c)
    request["spec"].update(target_operation=operation,field_map=[],fixed_fields={f"/data/{field}":None})
    first = publish(c,request)
    assert first["spec"]["fixed_fields"] == {f"/data/{field}":None}
    assert c.config.validate_for_new_execution(c.user,first["id"])["spec"] == first["spec"]


def test_required_fixed_reference_null_and_unknown_previous_capability_never_pass_configuration_checks(config_case):
    c = config_case
    invalid = body(c)
    invalid["spec"]["fixed_fields"]["/data/supplier_id"] = None
    assert c.client.post(PREFIX,json=invalid).status_code in {400,403,422}
    invalid = body(c)
    invalid["spec"].update(target_operation="capability",field_map=[],
        fixed_fields={"/data/previous_capability_id":"unavailable-capability-reference"})
    denied = c.client.post(PREFIX,json=invalid)
    assert denied.status_code in {403,404} and "unavailable-capability-reference" not in denied.text
    assert not c.store.list(MAPPINGS,c.user)


def test_real_http_publishes_private_frozen_schema_and_idempotently_recovers_only_same_body(config_case):
    c = config_case
    request = body(c)
    first = publish(c,request)
    assert first["scope"] == "private" and first["owner_id"] == c.user.user_id and first["revision"] == 1
    assert first["definition_digest"] == stable_id(c.definition) and first["output_schema_digest"] == stable_id(c.schema)
    assert first["definition_snapshot"] == c.definition and first["output_schema_snapshot"] == c.schema
    assert first["node_digest"] == stable_id(c.definition["nodes"][0])
    assert publish(c,request) == first
    changed = {**request,"reason":"同key不同请求"}
    assert c.client.post(PREFIX,json=changed).status_code == 409
    assert len(c.store.list(MAPPINGS,c.user)) == 1
    assert c.client.get(PREFIX+f"/{first['id']}").json() == first
    listed = c.client.get(PREFIX).json()["items"]
    assert [row["id"] for row in listed] == [first["id"]]
    assert not {"spec","definition_snapshot","node_snapshot","output_schema_snapshot","reason"} & set(listed[0])
    assert not c.store.list("enterprise_tool_intents",c.user)


def test_new_revision_is_immutable_and_competing_previous_cas_has_one_winner(config_case):
    c = config_case
    first = publish(c)
    a,b = body(c,previous=first),body(c,previous=first)
    a["reason"],b["reason"] = "竞争修订A","竞争修订B"
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda value:c.client.post(PREFIX,json=value),[a,b]))
    assert sorted(response.status_code for response in results) == [200,409]
    winner = next(response.json() for response in results if response.status_code == 200)
    assert winner["previous_id"] == first["id"] and winner["revision"] == 2 and winner["id"] != first["id"]
    assert c.store.get(MAPPINGS,first["id"],c.user)["spec"] == first["spec"]
    assert c.store.get(MAPPINGS,first["id"],c.user)["version"] == first["version"]
    assert len(c.store.list(MAPPINGS,c.user)) == 2
    assert c.client.post(PREFIX,json=body(c,previous=first)).status_code == 409
    from hive.store import ConflictError
    with pytest.raises(ConflictError):c.config.validate_for_new_execution(c.user,first["id"])
    assert c.config.validate_for_new_execution(c.user,winner["id"])["id"] == winner["id"]


def test_owner_revoke_uses_cas_never_unrevokes_and_old_key_preserves_immutable_configuration(config_case):
    c = config_case
    request = body(c)
    first = publish(c,request)
    stale = {"version":first["version"]+1,"reason":"本人撤销"}
    assert c.client.post(PREFIX+f"/{first['id']}/revoke",json=stale).status_code == 409
    result = c.client.post(PREFIX+f"/{first['id']}/revoke",json={"version":first["version"],"reason":"本人明确撤销"})
    assert result.status_code == 200 and result.json()["revoked"]
    saved = c.store.get(MAPPINGS,first["id"],c.user)
    assert saved["spec"] == first["spec"] and saved["definition_snapshot"] == first["definition_snapshot"]
    repeated = publish(c,request)
    assert repeated["revoked"] and repeated["id"] == first["id"]
    assert c.client.post(PREFIX+f"/{first['id']}/revoke",json={"version":first["version"],"reason":"旧版本重试"}).status_code == 409
    assert c.client.patch(PREFIX+f"/{first['id']}",json={"revoked":False}).status_code in {404,405}
    assert c.client.post(PREFIX,json=body(c,previous=saved)).status_code == 403


@pytest.mark.parametrize("extra",[{"role":"admin"},{"owner_id":"other"},{"scope":"team"},{"schema":{"type":"object"}},{"actor_kind":"human"}])
def test_client_cannot_publish_identity_scope_or_schema_claims(config_case,extra):
    c = config_case
    assert c.client.post(PREFIX,json={**body(c),**extra}).status_code == 422
    assert not c.store.list(MAPPINGS,c.user)


def test_current_template_ai_node_schema_and_private_owner_are_real_not_self_reported(config_case):
    c = config_case
    invalid = body(c)
    invalid["spec"]["source_node_id"] = "review"
    assert c.client.post(PREFIX,json=invalid).status_code in {400,409}
    invalid = body(c)
    invalid["spec"]["expected_output_schema_digest"] = "0"*64
    assert c.client.post(PREFIX,json=invalid).status_code in {400,409}
    stale = body(c)
    changed = {**c.schema,"required":["legal"]}
    c.definition = c.store.update(DEFINITIONS,c.definition["id"],c.user,{"nodes":[{**c.definition["nodes"][0],"output_schema":changed},*c.definition["nodes"][1:]]})
    assert c.client.post(PREFIX,json=stale).status_code == 409
    stale["definition_version"] = c.definition["version"]
    assert c.client.post(PREFIX,json=stale).status_code in {400,409}
    assert not c.store.list(MAPPINGS,c.user)


def test_other_member_other_tenant_and_hidden_fixed_resource_cannot_read_or_publish_for_owner(config_case):
    c = config_case
    first = publish(c)
    auth = Auth(c.store)
    other,_ = auth.register("other-config@test.example","other mapping password","另一成员",invite_token=auth.invite(c.user))
    secret = c.new_supplier(actor=other,scope="private",name="HIDDEN-private-resource")
    invalid = body(c)
    invalid["spec"]["fixed_fields"]["/data/supplier_id"] = secret["id"]
    denied = c.client.post(PREFIX,json=invalid)
    assert denied.status_code in {403,404} and "HIDDEN" not in denied.text
    for person in (other,auth.register("outside-config@test.example","outside mapping password","其他企业")[0]):
        assert c.client.post("/api/auth/logout").status_code == 200
        password = "other mapping password" if person == other else "outside mapping password"
        assert c.client.post("/api/auth/login",json={"email":person.email,"password":password}).status_code == 200
        assert c.client.get(PREFIX+f"/{first['id']}").status_code in {403,404}
        assert c.client.get(PREFIX).json()["items"] == []
        assert c.client.post(PREFIX+f"/{first['id']}/revoke",json={"version":first["version"],"reason":"不能代别人撤销"}).status_code in {403,404}


def test_concurrent_same_key_is_one_immutable_publication_and_unauthenticated_requests_are_rejected(config_case):
    c = config_case
    request = body(c)
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _:c.client.post(PREFIX,json=request),range(2)))
    assert [r.status_code for r in results] == [200,200]
    assert results[0].json() == results[1].json() and len(c.store.list(MAPPINGS,c.user)) == 1
    identifier = results[0].json()["id"]
    assert c.client.post("/api/auth/logout").status_code == 200
    assert c.client.get(PREFIX).status_code == 401
    assert c.client.get(PREFIX+f"/{identifier}").status_code == 401
    assert c.client.post(PREFIX,json=body(c)).status_code == 401


def test_actual_fixed_field_withdrawal_clears_body_but_owner_can_still_revoke(config_case):
    c = config_case
    from hive.enterprise.permissions import AccessPolicy
    request = body(c)
    first = publish(c,request)
    AccessPolicy(c.store).save(c.user,"supplier",{"version":0,"actions":{},"fields":{"qualification":{"read":[]}}})
    response = c.client.get(PREFIX+f"/{first['id']}")
    assert response.status_code == 200 and not response.json()["can_read"]
    assert not {"spec","definition_snapshot","reason","output_schema_snapshot"} & set(response.json())
    assert c.supplier["id"] not in response.text
    # Recover the original publication key as safe metadata, never overwrite it.
    assert publish(c,request)["id"] == first["id"]
    with pytest.raises(AccessError):c.config.validate_for_new_execution(c.user,first["id"])
    assert c.client.post(PREFIX+f"/{first['id']}/revoke",json={"version":first["version"],"reason":"权限变化后仍可本人撤销"}).json()["revoked"]


def test_reenabled_owner_gets_only_old_control_metadata_and_can_stop_old_configuration(config_case):
    c = config_case
    first = publish(c)
    auth = Auth(c.store)
    admin,_ = auth.register("mapping-second-admin@test.example","mapping admin password","第二管理员",invite_token=auth.invite(c.user))
    with c.store._transaction() as connection:connection.execute("UPDATE users SET role='admin' WHERE id=?",(admin.user_id,))
    admin = c.store.principal(admin.user_id)
    auth.set_member_status(admin,c.user.user_id,{"version":0,"enabled":False,"reason":"实际停用"})
    assert c.client.get(PREFIX).status_code == 401
    auth.set_member_status(admin,c.user.user_id,{"version":1,"enabled":True,"reason":"实际重新启用"})
    assert c.client.post("/api/auth/login",json={"email":c.user.email,"password":"decimal test password"}).status_code == 200
    response = c.client.get(PREFIX+f"/{first['id']}")
    assert response.status_code == 200 and not response.json()["can_read"] and "spec" not in response.json()
    fresh = c.store.principal(c.user.user_id)
    with pytest.raises(AccessError):c.config.validate_for_new_execution(fresh,first["id"])
    stopped = c.client.post(PREFIX+f"/{first['id']}/revoke",json={"version":first["version"],"reason":"新身份仅停止旧配置"})
    assert stopped.status_code == 200 and stopped.json()["revoked"]
    assert c.store.get(MAPPINGS,first["id"],fresh)["owner_identity_version"] == first["owner_identity_version"]


def test_real_late_permission_withdrawal_discards_queued_mapping_body(config_case,monkeypatch):
    c = config_case
    from hive.enterprise.permissions import AccessPolicy
    first = publish(c)
    entered,release = Event(),Event()
    original = c.config._present
    calls = []
    def delayed(*args,**kwargs):
        result = original(*args,**kwargs)
        calls.append(1)
        if len(calls) == 1:
            entered.set()
            assert release.wait(20)
        return result
    monkeypatch.setattr(c.config,"_present",delayed)
    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(c.client.get,PREFIX+f"/{first['id']}")
        assert entered.wait(20)
        try:AccessPolicy(c.store).save(c.user,"supplier",{"version":0,"actions":{},"fields":{"qualification":{"read":[]}}})
        finally:release.set()
        result = future.result(timeout=20)
    assert result.status_code == 200 and not result.json()["can_read"] and "spec" not in result.json()


def test_agent_invocation_cannot_publish_or_edit_owner_configuration(adapter_case):
    c = adapter_case
    from hive.enterprise.proposal_config import ProposalMappingConfig
    from hive.enterprise.tool_invocation import invocation_scope
    invocation = c.mint("enterprise.supplier.options",{})
    service = ProposalMappingConfig(c.c.store)
    with invocation_scope(invocation):
        with pytest.raises(AccessError):service.publish(c.user,{})
        with pytest.raises(AccessError):service.revoke(c.user,"unknown",{})
        with pytest.raises(AccessError):service.list(c.user)
    assert not c.c.store.list(MAPPINGS,c.user)


def actual_instance(c, *, actor=None):
    actor = actor or c.user
    provider = c.store.create("providers",{"name":"仅配置快照测试","enabled":True,"model":"never-called"},actor)
    grant = c.store.create("grants",{"name":"仅配置快照测试","tools":["files.read"],"revoked":False},actor)
    record = c.records.create(actor,{"object_key":"purchase_request","title":"仅创建真实冻结流程快照","scope":"team",
        "values":{"items":"独立规格","quantity":1,"unit":"台","budget":"100","currency":"CNY",
                  "delivery_date":c.until,"reason":"实际实例，不调用模型"},"idempotency_key":uuid.uuid4().hex})
    return c.processes.start(actor,{"definition_id":c.definition["id"],"record_id":record["id"],
        "provider_id":provider["id"],"grant_id":grant["id"],"idempotency_key":uuid.uuid4().hex})


def test_new_prepare_checks_current_template_while_real_instance_keeps_its_frozen_snapshot(config_case):
    c = config_case
    first = publish(c)
    instance = actual_instance(c)
    assert c.config.validate_for_new_execution(c.user,first["id"])["mapping_digest"] == first["mapping_digest"]
    changed = {**c.definition["nodes"][0],"output_schema":{"type":"object","properties":{"different":{"type":"integer"}}}}
    c.store.update(DEFINITIONS,c.definition["id"],c.user,{"nodes":[changed,*c.definition["nodes"][1:]]})
    from hive.store import ConflictError
    with pytest.raises(ConflictError):c.config.validate_for_new_execution(c.user,first["id"])
    pinned = c.config.check_pinned_instance(c.user,first["id"],instance["id"])
    assert pinned["definition_snapshot"] == first["definition_snapshot"]
    assert c.config.check_pinned_instance(c.user,first["id"],instance["id"],for_execution=True)["mapping_digest"] == first["mapping_digest"]
    assert c.client.post(PREFIX+f"/{first['id']}/revoke",json={"version":first["version"],"reason":"停止后续采用"}).status_code == 200
    assert c.config.check_pinned_instance(c.user,first["id"],instance["id"])["revoked"]
    with pytest.raises(AccessError):c.config.check_pinned_instance(c.user,first["id"],instance["id"],for_execution=True)


def test_pinned_old_revision_stays_frozen_but_never_bypasses_current_business_permissions(config_case):
    c = config_case
    from hive.enterprise.permissions import AccessPolicy
    from hive.store import ConflictError
    first = publish(c)
    instance = actual_instance(c)
    next_request = body(c,previous=first)
    next_request["spec"]["fixed_fields"]["/reason"] = "第二版原因，不覆写旧流程"
    second = publish(c,next_request)
    with pytest.raises(ConflictError):c.config.validate_for_new_execution(c.user,first["id"])
    assert c.config.validate_for_new_execution(c.user,second["id"])["id"] == second["id"]
    assert c.config.check_pinned_instance(c.user,first["id"],instance["id"],for_execution=True)["spec"] == first["spec"]
    AccessPolicy(c.store).save(c.user,"supplier",{"version":0,"actions":{},"fields":{"qualification":{"read":[]}}})
    for execution in (False,True):
        with pytest.raises(AccessError):c.config.check_pinned_instance(c.user,first["id"],instance["id"],for_execution=execution)


def test_template_query_supplies_actual_digest_and_rejects_non_ai_or_foreign_schema_claims(config_case):
    c = config_case
    result = c.client.get(PREFIX+f"/templates/{c.definition['id']}/nodes/draft")
    assert result.status_code == 200,result.text
    data = result.json()
    assert data["output_schema"] == c.schema and data["output_schema_digest"] == stable_id(c.schema)
    assert data["definition_digest"] == stable_id(c.definition) and data["node_digest"] == stable_id(c.definition["nodes"][0])
    assert c.client.get(PREFIX+f"/templates/{c.definition['id']}/nodes/review").status_code == 409


def test_admin_readable_foreign_process_cannot_be_used_as_owners_pinned_instance(config_case):
    c = config_case
    first = publish(c)
    auth = Auth(c.store)
    other,_ = auth.register("foreign-instance@test.example","foreign instance password","另一流程发起人",invite_token=auth.invite(c.user))
    instance = actual_instance(c,actor=other)
    assert c.processes.get(c.user,instance["id"])["id"] == instance["id"]
    with pytest.raises(AccessError):c.config.check_pinned_instance(c.user,first["id"],instance["id"])


def test_tampered_published_spec_is_not_executable_and_remains_revocable(config_case):
    c = config_case
    first = publish(c)
    mutated = {**first["spec"],"fixed_fields":{**first["spec"]["fixed_fields"],"/reason":"HIDDEN-injected"}}
    row = c.store.update(MAPPINGS,first["id"],c.user,{"spec":mutated})
    with pytest.raises(AccessError):c.config.validate_for_new_execution(c.user,first["id"])
    response = c.client.get(PREFIX+f"/{first['id']}")
    assert response.status_code == 200 and "HIDDEN" not in response.text and not response.json()["can_read"]
    assert c.client.post(PREFIX+f"/{first['id']}/revoke",json={"version":row["version"],"reason":"停止破损配置"}).json()["revoked"]
