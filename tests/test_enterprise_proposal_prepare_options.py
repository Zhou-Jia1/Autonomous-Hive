"""Real owner HTTP option reads, without preparing or executing a task."""
import importlib.util
import json
import os
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Event

import pytest
from test_enterprise_proposal_tasks import (  # noqa: F401
    body,
    decimal_case,
    decimal_pg_url,
    forbidden_model,
    preparation,
    prepared,
    publish,
    supplier_context,
)
from test_enterprise_proposal_tasks import config_case as config_fixture
from test_enterprise_proposal_tasks import prepare_case as prepare_fixture

from hive.auth import Auth
from hive.enterprise.permissions import AccessPolicy
from hive.enterprise.processes import DEFINITIONS
from hive.enterprise.tool_models import TOOL_NAMES

PREFIX = "/api/enterprise/proposal-tasks/options"
config_case = config_fixture
prepare_case = prepare_fixture


@pytest.fixture
def options_case(prepare_case):
    c = prepare_case
    if hasattr(c.app.state,"enterprise_proposal_prepare_options"):
        c.prepare_options = c.app.state.enterprise_proposal_prepare_options
    elif importlib.util.find_spec("hive.enterprise.proposal_prepare_options"):
        from hive.enterprise.proposal_prepare_options import install_proposal_prepare_options_routes
        route = next(route for route in c.app.router.routes
            if getattr(route,"path",None)=="/api/enterprise/proposal-mappings"
            and "POST" in getattr(route,"methods",()))
        current = next(parameter.call for parameter in route.dependant.dependencies)
        c.prepare_options = install_proposal_prepare_options_routes(c.app,c.app.state.store,current)
    yield c


def query(c,**changes):
    return {"mapping_id":c.mapping["id"],"record_id":c.prep_record["id"],
        "record_version":c.prep_record["version"],"grant_id":c.prep_grant["id"],
        "provider_id":c.prep_provider["id"],**changes}


def test_actual_options_reuses_exact_grant_and_formal_references_without_creating_objects(options_case):
    c = options_case
    with c.store._read_snapshot() as connection:
        before = connection.execute("SELECT COUNT(*) AS n FROM documents").fetchone()["n"]
        events = connection.execute("SELECT COUNT(*) AS n FROM events").fetchone()["n"]
    response = c.client.get(PREFIX,params=query(c))
    assert response.status_code == 200,response.text
    result = response.json()
    assert result["configuration_only"] is True and result["authority_ticket"] is False
    assert result["required_bindings"]["supplier_ids"] == [c.prep_record["id"]]
    assert {r["id"] for r in result["resources"]["supplier_ids"]} == {c.prep_record["id"]}
    assert c.prep_review["id"] in {r["id"] for r in result["review_definitions"]}
    assert not result["missing_tools"] and result["requires_descendants"] is True
    assert result["mapping"]["mapping_digest"] == c.mapping["mapping_digest"]
    assert result["input_record"] == {"id":c.prep_record["id"],"version":c.prep_record["version"],"object_key":"supplier"}
    assert not {"spec","record_snapshot","values","output_schema","node_snapshot","api_key"} & set(result)
    directory = os.environ.get("PROPOSAL_OPTIONS_FIXTURE_DIR")
    if directory:
        path = Path(directory)
        path.mkdir(parents=True,exist_ok=True)
        backend = "postgres" if getattr(c.store,"database_url",None) else "sqlite"
        fixture = {"synthetic_authenticated_http":True,"identity":{"owner":c.user.user_id,
            "recordId":c.prep_record["id"],"recordVersion":c.prep_record["version"],"recordScope":"private",
            "recordOwnerId":c.user.user_id,"definitionId":c.definition["id"],"definitionVersion":c.definition["version"],
            "nodeId":"draft","grantId":c.prep_grant["id"],"providerId":c.prep_provider["id"]},
            "mappingId":c.mapping["id"],"options":result}
        (path/f"options-{backend}.json").write_text(json.dumps(fixture,ensure_ascii=False,indent=2)+"\n",encoding="utf-8")
    with c.store._read_snapshot() as connection:
        assert connection.execute("SELECT COUNT(*) AS n FROM documents").fetchone()["n"] == before
        assert connection.execute("SELECT COUNT(*) AS n FROM events").fetchone()["n"] == events


def test_actual_options_rejects_team_scope_and_client_role_instead_of_treating_them_as_authority(options_case):
    c = options_case
    assert c.client.get(PREFIX,params=query(c,source_scope="team")).status_code == 422
    assert c.client.get(PREFIX,params=query(c,role="admin")).status_code == 422


@pytest.mark.parametrize("fault",["revoked","expired","provider","version","team_input","mapping_revoke","template","head"])
def test_invalid_current_config_input_grant_or_provider_returns_no_stale_options(options_case,fault):
    c = options_case
    params = query(c)
    expected = 403
    if fault=="revoked":c.store.update("grants",c.prep_grant["id"],c.user,{"revoked":True})
    elif fault=="expired":c.store.update("grants",c.prep_grant["id"],c.user,{"expires_at":1.0})
    elif fault=="provider":c.store.update("providers",c.prep_provider["id"],c.user,{"enabled":False})
    elif fault=="version":params["record_version"] += 1;expected = 409
    elif fault=="team_input":params.update(record_id=c.supplier["id"],record_version=c.supplier["version"])
    elif fault=="mapping_revoke":c.config.revoke(c.user,c.mapping["id"],{"version":c.mapping["version"],"reason":"实际撤销"})
    elif fault=="template":
        node = {**c.definition["nodes"][0],"output_schema":{"type":"object","properties":{"other":{"type":"integer"}}}}
        c.store.update(DEFINITIONS,c.definition["id"],c.user,{"nodes":[node,*c.definition["nodes"][1:]]})
        expected = 409
    else:
        next_body = body(c,previous=c.mapping)
        next_body["spec"]["fixed_fields"]["/data/supplier_id"] = c.prep_record["id"]
        publish(c,next_body)
        expected = 409
    response = c.client.get(PREFIX,params=params)
    assert response.status_code == expected,response.text
    assert "mapping_digest" not in response.text and "review_definitions" not in response.text


def test_tools_are_exact_current_grant_intersection_and_missing_requirements_are_not_auto_added(options_case):
    c = options_case
    c.store.update("grants",c.prep_grant["id"],c.user,{"tools":["enterprise.supplier.source.preview","files.read"]})
    response = c.client.get(PREFIX,params=query(c))
    assert response.status_code == 200,response.text
    result = response.json()
    assert [item["name"] for item in result["tools"]] == ["enterprise.supplier.source.preview"]
    assert set(result["missing_tools"]) == {"enterprise.supplier.source.create","enterprise.materials.attach","enterprise.review.submit"}
    assert "grant_missing_required_tools" in result["gaps"]
    c.store.update("grants",c.prep_grant["id"],c.user,{"tools":["enterprise.*"]})
    result = c.client.get(PREFIX,params=query(c)).json()
    assert result["tools"] == []  # Ordinary namespaces are not implicit grant wildcards.
    c.store.update("grants",c.prep_grant["id"],c.user,{"tools":["*"]})
    result = c.client.get(PREFIX,params=query(c)).json()
    assert [item["name"] for item in result["tools"]] == list(TOOL_NAMES)
    assert not result["missing_tools"]
    assert all("*" not in item["name"] for item in result["tools"])


def test_no_credentials_input_values_or_unselected_private_business_titles_are_projected(options_case):
    c = options_case
    c.store.update("providers",c.prep_provider["id"],c.user,{"api_key":"SENSITIVE-CIPHERTEXT-DO-NOT-OPEN",
        "base_url":"https://provider-secret.invalid/internal"})
    unselected = c.new_supplier(scope="private",name="UNSELECTED-PRIVATE-SUPPLIER-TITLE")
    response = c.client.get(PREFIX,params=query(c))
    assert response.status_code == 200,response.text
    assert not any(value in response.text for value in ("SENSITIVE-CIPHERTEXT","provider-secret.invalid",
        unselected["id"],unselected["title"],"DECLARED-SYNTHETIC","qualification"))
    result = response.json()
    assert result["requirements_complete"] is True and result["dynamic_resource_fields"] == []
    assert result["material_gap"] == {"kind":None,"code":"missing_material_binding"}
    explicit = c.client.get(PREFIX,params=query(c,supplier_id=unselected["id"]))
    assert explicit.status_code == 200
    assert {row["id"] for row in explicit.json()["resources"]["supplier_ids"]} == {c.prep_record["id"],unselected["id"]}


@pytest.mark.parametrize("field,values",[("supplier_id",["*"]),("supplier_id",["same","same"]),
    ("unit_id",[str(i) for i in range(21)]),("review_limit",["31"]),("record_version",["1.0"]),
    ("review_limit",["0"]),("grant_id",["a","b"]),("scope_key",[" "*3])])
def test_query_schema_is_strict_and_bounded_without_echoing_selector_values(options_case,field,values):
    c = options_case
    params = [(key,str(value)) for key,value in query(c).items() if key != field]
    response = c.client.get(PREFIX,params=[*params,*[(field,value) for value in values]])
    assert response.status_code == 422,response.text
    assert "review_definitions" not in response.text


def test_dynamic_reference_requirements_are_not_confused_with_normal_output_fields(options_case):
    c = options_case
    request = body(c)
    request["spec"]["field_map"].append({"output_json_pointer":"/legal","target_dto_field":"/data/supplier_id",
        "conversion_id":"identity"})
    del request["spec"]["fixed_fields"]["/data/supplier_id"]
    mapping = publish(c,request)
    result = c.client.get(PREFIX,params=query(c,mapping_id=mapping["id"])).json()
    assert result["requirements_complete"] is False
    assert result["dynamic_resource_fields"] == ["/data/supplier_id"]
    assert result["required_bindings"]["supplier_ids"] == []
    assert result["resources"]["supplier_ids"] == []
    assert "explicit_business_resource_required" in result["gaps"]
    assert "dynamic_business_references_require_runtime_validation" in result["gaps"]


def test_unit_root_requirements_can_be_partial_without_becoming_an_authorized_delegation(options_case):
    c = options_case
    request = body(c)
    request["spec"].update(target_operation="category_define",field_map=[],fixed_fields={"/reason":"只读单位根配置"})
    mapping = publish(c,request)
    result = c.client.get(PREFIX,params=query(c,mapping_id=mapping["id"])).json()
    assert result["required_bindings"]["unit_root_operations"] == ["category_define"]
    assert result["required_bindings"]["unit_ids"] == []
    assert result["requirements_complete"] is False
    assert "explicit_unit_binding_required" in result["gaps"]
    with_unit = c.client.get(PREFIX,params=query(c,mapping_id=mapping["id"],unit_id=c.unit["id"]))
    assert with_unit.status_code == 200,with_unit.text
    assert "explicit_unit_binding_required" not in with_unit.json()["gaps"]
    assert with_unit.json()["requirements_complete"] is True
    assert with_unit.json()["resources"]["unit_ids"][0]["id"] == c.unit["id"]


def test_static_empty_resource_requirements_are_incomplete_until_an_explicit_formal_root_is_selected(options_case):
    c = options_case
    request = body(c)
    del request["spec"]["fixed_fields"]["/data/supplier_id"]
    mapping = publish(c,request)
    response = c.client.get(PREFIX,params=query(c,mapping_id=mapping["id"]))
    assert response.status_code == 200,response.text
    result = response.json()
    assert result["dynamic_resource_fields"] == []  # legal/day are not references.
    assert result["requirements_complete"] is False
    assert "explicit_business_resource_required" in result["gaps"]
    selected = c.client.get(PREFIX,params=query(c,mapping_id=mapping["id"],supplier_id=c.prep_record["id"]))
    assert selected.status_code == 200,selected.text
    assert selected.json()["requirements_complete"] is True
    assert "explicit_business_resource_required" not in selected.json()["gaps"]
    assert selected.json()["material_gap"] == {"kind":None,"code":"missing_material_binding"}
    assert selected.json()["authority_ticket"] is False


def test_current_and_first_complete_field_acl_is_required_even_for_admin(options_case):
    c = options_case
    AccessPolicy(c.store).save(c.user,"supplier",{"version":0,"actions":{},"fields":{"qualification":{"read":[]}}})
    response = c.client.get(PREFIX,params=query(c))
    assert response.status_code == 403,response.text
    assert c.prep_record["title"] not in response.text and "supplier_ids" not in response.text


@pytest.mark.parametrize("change",["grant","fields","provider","mapping"])
def test_late_authority_change_discards_first_options_projection(options_case,monkeypatch,change):
    c = options_case
    entered,release = Event(),Event()
    original = c.prepare_options._read
    calls = []
    def delayed(*args,**kwargs):
        result = original(*args,**kwargs)
        calls.append(1)
        if len(calls)==1:
            entered.set()
            assert release.wait(25)
        return result
    monkeypatch.setattr(c.prepare_options,"_read",delayed)
    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(c.client.get,PREFIX,params=query(c))
        assert entered.wait(25)
        try:
            if change=="grant":c.store.update("grants",c.prep_grant["id"],c.user,{"revoked":True})
            elif change=="provider":c.store.update("providers",c.prep_provider["id"],c.user,{"enabled":False})
            elif change=="mapping":c.config.revoke(c.user,c.mapping["id"],{"version":c.mapping["version"],"reason":"队列期间撤销"})
            else:AccessPolicy(c.store).save(c.user,"supplier",{"version":0,"actions":{},"fields":{"qualification":{"read":[]}}})
        finally:release.set()
        response = future.result(timeout=25)
    assert response.status_code == 403,response.text
    assert "supplier_ids" not in response.text and "mapping_digest" not in response.text


def test_manual_review_choices_are_formal_private_all_human_chains_and_keyset_bounded(options_case):
    c = options_case
    peer,_ = Auth(c.store).register("options-peer@test.example","options peer password","其他人",
        invite_token=Auth(c.store).invite(c.user))
    invalid = []
    for nodes in ([{"id":"any","type":"approval","approval":"any","assignee_ids":[c.user.user_id],"next":"end"},{"id":"end","type":"end"}],
        [{"id":"other","type":"approval","approval":"all","assignee_ids":[peer.user_id],"next":"end"},{"id":"end","type":"end"}],
        [{"id":"auto","type":"ai","goal":"不允许AI假装审核","next":"end"},{"id":"end","type":"end"}]):
        invalid.append(c.processes.create_definition(c.user,{"name":"不可用于本私有来源的模板","nodes":nodes})["id"])
    valid = {c.prep_review["id"]}
    for i in range(4):
        valid.add(c.processes.create_definition(c.user,{"name":f"本人实际逐人模板{i}","nodes":[
            {"id":"human","type":"approval","approval":"all","assignee_ids":[c.user.user_id],"next":"end"},
            {"id":"end","type":"end"}]})["id"])
    seen,cursor = set(),None
    for _ in range(30):
        result = c.client.get(PREFIX,params=query(c,review_limit=1,**({"after_review_id":cursor} if cursor else {})))
        assert result.status_code == 200,result.text
        page = result.json()
        assert len(page["review_definitions"])<=1
        for item in page["review_definitions"]:
            assert item["id"] not in invalid
            assert item["reviewer_user_ids"] == [c.user.user_id]
            assert not {"nodes","goal","output_schema"} & set(item)
            assert item["id"] not in seen
            seen.add(item["id"])
        cursor = page["next_review_cursor"]
        if cursor is None:break
    else:raise AssertionError("Review keyset did not converge")
    assert valid <= seen
    assert c.client.get(PREFIX,params=query(c,after_review_id="nonexistent-private-cursor")).status_code == 403


def list_query(c,**changes):
    return {"record_id":c.prep_record["id"],"record_version":c.prep_record["version"],
            "definition_id":c.definition["id"],**changes}


def test_prepared_list_and_detail_use_real_plan_and_current_read_without_returning_input_body(options_case):
    c = options_case
    created = [prepared(c,preparation(c)) for _ in range(3)]
    seen,cursor = [],None
    for _ in range(4):
        response = c.client.get("/api/enterprise/proposal-tasks",params=list_query(c,limit=1,
            **({"after_id":cursor} if cursor else {})))
        assert response.status_code == 200,response.text
        result = response.json()
        assert len(result["items"]) == 1
        item = result["items"][0]
        assert item["status"] == "paused" and item["adopted"] is False and item["runnable"] is False
        assert item["mapping_revision"] == c.mapping["revision"] and item["source_node_id"] == "draft"
        assert not {"goal","plan","spec","values","record_snapshot","delegation"} & set(item)
        seen.append(item["id"])
        cursor = result["next_cursor"]
        assert result["has_more"] is bool(cursor)
        if not cursor:break
    assert set(seen) == {value["task"]["id"] for value in created}
    detail = c.client.get("/api/enterprise/proposal-tasks/"+seen[0])
    assert detail.status_code == 200 and detail.json()["task"]["id"] == seen[0]
    directory = os.environ.get("PROPOSAL_OPTIONS_FIXTURE_DIR")
    if directory:
        path = Path(directory)
        path.mkdir(parents=True,exist_ok=True)
        backend = "postgres" if getattr(c.store,"database_url",None) else "sqlite"
        fixture = {"synthetic_authenticated_http":True,"identity":{"owner":c.user.user_id,
            "recordId":c.prep_record["id"],"recordVersion":c.prep_record["version"],"recordScope":"private",
            "recordOwnerId":c.user.user_id,"definitionId":c.definition["id"],"definitionVersion":c.definition["version"],
            "nodeId":"draft","grantId":c.prep_grant["id"],"providerId":c.prep_provider["id"]},
            "mappingId":c.mapping["id"],"prepared_page":c.client.get("/api/enterprise/proposal-tasks",
                params=list_query(c)).json(),"prepared_detail":detail.json()}
        (path/f"prepared-{backend}.json").write_text(json.dumps(fixture,ensure_ascii=False,indent=2)+"\n",encoding="utf-8")
    assert c.client.get("/api/enterprise/proposal-tasks",params=list_query(c,node_id="not_a_node")).status_code == 409
    AccessPolicy(c.store).save(c.user,"supplier",{"version":0,"actions":{},"fields":{"qualification":{"read":[]}}})
    assert c.client.get("/api/enterprise/proposal-tasks",params=list_query(c)).status_code == 403
    assert c.client.get("/api/enterprise/proposal-tasks/"+seen[0]).status_code == 403


def test_lost_task_at_front_of_list_does_not_starve_later_valid_task_or_leak_title(options_case):
    c = options_case
    tasks = sorted([prepared(c,preparation(c)) for _ in range(3)],key=lambda result:result["task"]["id"])
    first = tasks[0]
    from hive.enterprise.tool_delegations import EnterpriseDelegationService
    EnterpriseDelegationService(c.store).revoke(c.user,first["delegation"]["id"],first["delegation"]["version"],"实际撤销前段任务")
    response = c.client.get("/api/enterprise/proposal-tasks",params=list_query(c,limit=1))
    assert response.status_code == 200,response.text
    result = response.json()
    assert result["items"][0]["id"] == tasks[1]["task"]["id"]
    assert first["task"]["id"] not in response.text
    after_lost = c.client.get("/api/enterprise/proposal-tasks",params=list_query(c,after_id=first["task"]["id"]))
    assert after_lost.status_code == 200
    assert {row["id"] for row in after_lost.json()["items"]} == {tasks[1]["task"]["id"],tasks[2]["task"]["id"]}


def test_another_owner_cannot_read_configuration_or_use_private_task_cursor(options_case):
    c = options_case
    original = prepared(c)
    peer,_ = Auth(c.store).register("options-other-owner@test.example","other owner password","独立本人",
        invite_token=Auth(c.store).invite(c.user))
    peer = c.store.principal(peer.user_id)
    from hive.models import TaskCreate
    peer_task = c.app.state.runtime.create_task(peer,TaskCreate(title="HIDDEN-PEER-TASK",goal="HIDDEN-PEER-GOAL",
        scope="private",start_paused=True))
    response = c.client.get("/api/enterprise/proposal-tasks",params=list_query(c,after_id=peer_task["id"]))
    assert response.status_code == 403 and "HIDDEN-PEER" not in response.text
    assert c.client.post("/api/auth/login",json={"email":peer.email,"password":"other owner password"}).status_code == 200
    response = c.client.get(PREFIX,params=query(c))
    assert response.status_code == 403 and c.prep_record["title"] not in response.text
    response = c.client.get("/api/enterprise/proposal-tasks/"+original["task"]["id"])
    assert response.status_code in {403,404} and c.prep_record["title"] not in response.text


def test_explicit_selector_requires_current_full_permissions_and_never_leaks_other_owner_label(options_case):
    c = options_case
    auth = Auth(c.store)
    peer,_ = auth.register("options-resource-peer@test.example","peer resource password","另一资源本人",
        invite_token=auth.invite(c.user))
    peer = c.store.principal(peer.user_id)
    private = c.new_supplier(scope="private",actor=peer,name="PRIVATE-PEER-RESOURCE-LABEL")
    response = c.client.get(PREFIX,params=query(c,supplier_id=private["id"]))
    assert response.status_code == 403 and private["title"] not in response.text
    response = c.client.get(PREFIX,params=query(c,source_id=c.prep_record["id"]))
    assert response.status_code == 403 and c.prep_record["title"] not in response.text


def test_actual_fixed_policy_and_source_reference_closure_is_used_instead_of_guessing_names(options_case):
    c = options_case
    from test_supplier_support import establish_scope
    category,policy = establish_scope(c)
    request = body(c)
    request["spec"].update(target_operation="scope_policy",field_map=[],fixed_fields={
        "/reason":"实际固定事实范围闭包","/data/category_id":category["id"],
        "/data/previous_policy_id":policy["id"],"/data/organization_unit_id":c.unit["id"]})
    mapping = publish(c,request)
    response = c.client.get(PREFIX,params=query(c,mapping_id=mapping["id"],source_id=policy["source_id"]))
    assert response.status_code == 200,response.text
    result = response.json()
    assert result["required_bindings"]["scope_keys"] == [policy["scope_key"]]
    assert result["required_bindings"]["unit_ids"] == [c.unit["id"]]
    assert result["required_bindings"]["unit_root_operations"] == ["scope_policy"]
    assert result["resources"]["scope_keys"][0]["id"] == policy["scope_key"]
    assert result["resources"]["source_ids"][0]["id"] == policy["source_id"]
    from hive.enterprise.supplier_governance_contract import OPERATION_SOURCE
    AccessPolicy(c.store).save(c.user,OPERATION_SOURCE["scope_policy"],{"version":0,"actions":{"read":[]},"fields":{}})
    response = c.client.get(PREFIX,params=query(c,mapping_id=mapping["id"]))
    assert response.status_code == 403,response.text


def test_reenabled_identity_cannot_reuse_old_mapping_options_or_prepared_history(options_case):
    c = options_case
    old = prepared(c)
    auth = Auth(c.store)
    admin,_ = auth.register("options-second-admin@test.example","second options password","第二管理员",
        invite_token=auth.invite(c.user))
    with c.store._transaction() as connection:connection.execute("UPDATE users SET role='admin' WHERE id=?",(admin.user_id,))
    admin = c.store.principal(admin.user_id)
    auth.set_member_status(admin,c.user.user_id,{"version":0,"enabled":False,"reason":"真实停用"})
    assert c.client.get(PREFIX,params=query(c)).status_code == 401
    auth.set_member_status(admin,c.user.user_id,{"version":1,"enabled":True,"reason":"真实重新启用"})
    assert c.client.post("/api/auth/login",json={"email":c.user.email,"password":"decimal test password"}).status_code == 200
    assert c.client.get(PREFIX,params=query(c)).status_code == 403
    assert c.client.get("/api/enterprise/proposal-tasks/"+old["task"]["id"]).status_code == 403
    listed = c.client.get("/api/enterprise/proposal-tasks",params=list_query(c))
    assert listed.status_code == 200 and listed.json()["items"] == []


def test_unrelated_tenant_never_receives_mapping_or_record_details(options_case):
    c = options_case
    outsider,_ = Auth(c.store).register("outside-options@test.example","outside options password","不同租户")
    assert c.client.post("/api/auth/login",json={"email":outsider.email,"password":"outside options password"}).status_code == 200
    response = c.client.get(PREFIX,params=query(c))
    assert response.status_code == 403 and c.prep_record["title"] not in response.text
    response = c.client.get("/api/enterprise/proposal-tasks",params=list_query(c))
    assert response.status_code == 403 and c.prep_record["title"] not in response.text


def test_same_connection_projection_does_not_call_nested_public_services_or_acquire_document_write_locks(options_case,monkeypatch):
    c = options_case
    from hive.enterprise.proposal_config import ProposalMappingConfig
    from hive.enterprise.proposal_tasks import ProposalTaskService
    from hive.enterprise.tool_delegations import EnterpriseDelegationService
    def forbidden(*args,**kwargs):raise AssertionError("Options attempted public execution, transaction nesting, or a write")
    monkeypatch.setattr(ProposalMappingConfig,"validate_for_new_execution",forbidden)
    monkeypatch.setattr(ProposalTaskService,"prepare",forbidden)
    monkeypatch.setattr(EnterpriseDelegationService,"create",forbidden)
    monkeypatch.setattr(c.prepare_options.store,"_create",forbidden)
    monkeypatch.setattr(c.prepare_options.store,"_update",forbidden)
    response = c.client.get(PREFIX,params=query(c))
    assert response.status_code == 200,response.text
    # A one-connection pool would deadlock on nested public transactions.
    if getattr(c.store,"database_url",None):
        from hive.postgres import PostgresStore
        isolated = PostgresStore(c.store.data_dir,c.store.database_url,pool_size=1)
        try:
            from hive.enterprise.proposal_prepare_options import ProposalPrepareOptions
            service = ProposalPrepareOptions(isolated)
            assert service.get(c.user,query(c))["mapping"]["id"] == c.mapping["id"]
        finally:isolated.close()


@pytest.mark.parametrize("kind",["task_input","workspace_generated"])
def test_material_gap_is_an_explicit_later_input_without_inventing_a_material_id(options_case,kind):
    c = options_case
    request = body(c)
    request["spec"]["fixed_fields"]["/data/supplier_id"] = c.prep_record["id"]
    target = "/material_id" if kind=="task_input" else "/relative_path"
    request["spec"]["material_output_binding"] = {"kind":kind,"field_map":[
        {"output_json_pointer":"/legal","target_dto_field":target,"conversion_id":"identity"}],
        "fixed_fields":{"/expected_sha256":"a"*64,"/expected_bytes":1,"/display_name":"实际声明原件"}}
    mapping = publish(c,request)
    response = c.client.get(PREFIX,params=query(c,mapping_id=mapping["id"]))
    assert response.status_code == 200,response.text
    assert response.json()["material_gap"] == {"kind":kind,"code":"task_input_upload_after_prepare"
        if kind=="task_input" else "generated_material_requires_verified_output"}
    assert "material_id" not in response.json()["material_gap"]


def test_prepared_list_fresh_projection_discards_title_after_delegation_revocation(options_case,monkeypatch):
    c = options_case
    old = prepared(c)
    entered,release = Event(),Event()
    original = c.prepare_options._prepared_read
    calls = []
    def delayed(*args,**kwargs):
        result = original(*args,**kwargs)
        calls.append(1)
        if len(calls)==1:
            entered.set()
            assert release.wait(25)
        return result
    monkeypatch.setattr(c.prepare_options,"_prepared_read",delayed)
    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(c.client.get,"/api/enterprise/proposal-tasks",params=list_query(c))
        assert entered.wait(25)
        try:
            from hive.enterprise.tool_delegations import EnterpriseDelegationService
            EnterpriseDelegationService(c.store).revoke(c.user,old["delegation"]["id"],old["delegation"]["version"],"晚到的撤销")
        finally:release.set()
        response = future.result(timeout=25)
    assert response.status_code == 200 and response.json()["items"] == []
    assert old["task"]["title"] not in response.text


def actual_label_scope(c,*,label,region,buyer=None):
    category = c.gov_applied({"operation":"category_define","organization_unit_id":c.unit["id"],
        "code":uuid.uuid4().hex,"label":label,"rule_version":"local_label_v1"}).result["result"]
    policy = c.gov_applied({"operation":"scope_policy","organization_unit_id":c.unit["id"],
        "category_id":category["id"],"region":region,"policy_version":"local_label_v1","enabled":True,
        "enforcement":"selected_origins","allowed_grades":["A"],"valid_from":c.today,"valid_until":c.until,
        "reviewer_user_ids":[c.user.user_id],**({"buyer_id":buyer} if buyer else {})}).result["result"]
    return category,policy


def test_scope_choices_distinguish_actual_units_categories_and_regions_without_using_hash_names(options_case):
    c = options_case
    category_a,policy_a = actual_label_scope(c,label="实际设备甲品类",region="原始华东履约范围")
    category_b,policy_b = actual_label_scope(c,label="实际设备乙品类",region="后续华北履约范围")
    response = c.client.get(PREFIX,params=[*query(c).items(),("scope_key",policy_a["scope_key"]),
        ("scope_key",policy_b["scope_key"])])
    assert response.status_code == 200,response.text
    rows = {row["id"]:row for row in response.json()["resources"]["scope_keys"]}
    assert set(rows) == {policy_a["scope_key"],policy_b["scope_key"]}
    assert rows[policy_a["scope_key"]]["label"] != rows[policy_b["scope_key"]]["label"]
    for category,policy in ((category_a,policy_a),(category_b,policy_b)):
        label = rows[policy["scope_key"]]["label"]
        assert c.unit["name"] in label and category["label"] in label and policy["region"] in label
        assert policy["scope_key"] not in label and category["category_key"] not in label
    assert policy_b["region"] not in rows[policy_a["scope_key"]]["label"]
    assert "region" not in rows[policy_a["scope_key"]] and "category_id" not in rows[policy_a["scope_key"]]
    # A real but unrelated later policy is not a naming substitute for the
    # original scope, even when all its values are independently readable.
    from hive.enterprise.revenue_base import ReadProjection
    from hive.enterprise.tool_read_access import authority_admission_guard
    with c.store._read_snapshot() as connection:
        authority_admission_guard(c.store,connection,c.user.tenant_id)
        label = c.prepare_options._scope_label(ReadProjection(connection),c.user,policy_a["scope_key"],[policy_b])
    assert label == "历史业务范围（标签依据受限）"
    assert policy_b["region"] not in label and category_b["label"] not in label


def test_hidden_scope_label_fields_never_leak_through_selected_choices_even_to_admin(options_case):
    c = options_case
    _,policy = actual_label_scope(c,label="HIDDEN-CATEGORY-LABEL",region="HIDDEN-REGION-LABEL")
    from hive.enterprise.supplier_governance_contract import DATA_FIELD, OPERATION_SOURCE
    AccessPolicy(c.store).save(c.user,OPERATION_SOURCE["scope_policy"],{"version":0,"actions":{},
        "fields":{DATA_FIELD:{"read":[]}}})
    response = c.client.get(PREFIX,params=query(c,scope_key=policy["scope_key"]))
    assert response.status_code == 403,response.text
    assert "HIDDEN-CATEGORY-LABEL" not in response.text and "HIDDEN-REGION-LABEL" not in response.text


def test_same_named_scope_choices_use_actual_approved_buyer_names_not_buyer_ids(options_case):
    c = options_case
    from hive.enterprise.apps import APP_BY_KEY
    from hive.enterprise.procurement_finance_profiles import ProcurementFinanceProfiles
    c.records.install(c.user,APP_BY_KEY["procurement_settlement"])
    service = ProcurementFinanceProfiles(c.store,c.materials)
    policies = []
    for name in ("实际独立甲买方","实际独立乙买方"):
        anchor = c.records.get(c.user,c.supplier["id"])
        source = service.create_buyer(c.user,{"anchor_id":anchor["id"],"version":anchor["version"],
            "legal_name":name,"legal_identity":uuid.uuid4().hex,"identity_scheme":"explicit_local",
            "jurisdiction":"仅本地已审核资料","reason":"实际标签依据","idempotency_key":uuid.uuid4().hex})["record"]
        material = c.gov_file(source)
        source = c.gov_approve(c.records.get(c.user,source["id"]))
        buyer = service.apply(c.user,source["id"],{"version":source["version"],"material_id":material["id"],
            "idempotency_key":uuid.uuid4().hex},"buyer")["buyer"]
        _,policy = actual_label_scope(c,label="同名已批准品类",region="同名履约地区",buyer=buyer["id"])
        policies.append((name,buyer,policy))
    response = c.client.get(PREFIX,params=[*query(c).items(),*[("scope_key",policy["scope_key"])for _,_,policy in policies]])
    assert response.status_code == 200,response.text
    rows = {row["id"]:row for row in response.json()["resources"]["scope_keys"]}
    assert len({row["label"] for row in rows.values()}) == 2
    for name,buyer,policy in policies:
        assert name in rows[policy["scope_key"]]["label"]
        assert buyer["id"] not in rows[policy["scope_key"]]["label"]
