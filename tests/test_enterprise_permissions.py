import csv
import io

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from hive.api import create_app
from hive.auth import Auth
from hive.enterprise.organisation import AssignmentCreate, OrganisationService, PositionCreate, UnitCreate
from hive.enterprise.permissions import AccessPolicy, PolicyEdit
from hive.enterprise.records import RecordService
from hive.store import AccessError, ConflictError


@pytest.fixture
def secured(environment):
    store, owner, *_ = environment
    auth = Auth(store)
    member, _ = auth.register("fields@example.com", "long enough password", "业务人员", invite_token=auth.invite(owner))
    records = RecordService(store)
    records.publish_schema(owner, {"key": "secured", "name": "受控资料", "fields": [
        {"key": "public", "label": "公开内容", "required": True},
        {"key": "secret", "label": "受限内容"}, {"key": "amount", "label": "金额", "type": "number"},
    ]})
    record = records.create(member, {"object_key": "secured", "title": "普通标题", "scope": "team",
                                     "values": {"public": "常规", "secret": "保密指纹-98123", "amount": 0}})
    return store, owner, member, records, record, AccessPolicy(store)


def policy(service, owner, **body):
    return service.save(owner, "secured", {"version": 0, **body})


def test_fields_mask_detail_search_history_export_and_preserve_unwritable_values(secured):
    store, owner, member, records, record, policies = secured
    policy(policies, owner, fields={"secret": {"read": [{"type": "admin"}], "write": [{"type": "admin"}]}})
    visible = records.get(member, record["id"])
    assert "creation_fingerprint" not in visible
    assert visible["values"] == {"public": "常规", "amount": 0}
    assert visible["access"]["readable_fields"] == ["amount", "public"]
    assert records.records(member, search="98123") == ([], 0)
    assert records.records(member, search="常规")[1] == 1
    assert "98123" not in str(records.history(member, record["id"]))
    assert "98123" not in records.export_csv(member, "secured")
    changed = records.edit(member, record["id"], {"version": visible["version"], "values": {"public": "更新", "amount": 0}})
    assert "secret" not in changed["values"]
    assert store.get("enterprise_records", record["id"], member)["values"]["secret"] == "保密指纹-98123"
    with pytest.raises(AccessError):
        records.edit(member, record["id"], {"version": changed["version"], "values": {"public": "更新", "secret": "猜测"}})
    with pytest.raises(AccessError):
        records.edit(member, record["id"], {"version": changed["version"], "values": {"public": "更新", "secret": "保密指纹-98123"}})
    assert records.get(owner, record["id"])["values"]["secret"] == "保密指纹-98123"


def test_read_denial_filters_lists_counts_and_direct_history(secured):
    _, owner, member, records, record, policies = secured
    policy(policies, owner, actions={"read": [{"type": "admin"}]})
    assert records.records(member) == ([], 0)
    for operation in (records.get, records.history):
        with pytest.raises(AccessError):
            operation(member, record["id"])
    assert records.export_csv(member, "secured").splitlines() == ["\ufeff记录标识,标题,状态"]


def test_policy_intersects_private_boundary_and_cannot_grant_other_owners_write(secured):
    _, owner, member, records, record, policies = secured
    policy(policies, owner, actions={"read": [{"type": "member"}], "update": [{"type": "member"}]})
    private = records.create(owner, {"object_key": "secured", "title": "私有", "values": {"public": "私有"}})
    with pytest.raises(AccessError):
        records.get(member, private["id"])
    other = records.create(owner, {"object_key": "secured", "title": "团队", "scope": "team", "values": {"public": "团队"}})
    assert records.get(member, other["id"])["access"]["actions"]["update"] is False
    with pytest.raises(AccessError):
        records.edit(member, other["id"], {"version": other["version"], "title": "越权"})
    assert records.get(member, record["id"])["access"]["actions"]["update"] is True


def test_explicit_empty_audience_denies_and_disabled_policy_restores_baseline(secured):
    _, owner, member, records, record, policies = secured
    saved = policy(policies, owner, actions={"archive": [], "create": [], "submit": []})
    with pytest.raises(AccessError):
        records.archive(member, record["id"], record["version"])
    with pytest.raises(AccessError):
        records.create(member, {"object_key": "secured", "title": "不能建", "values": {"public": "测试"}})
    effective = policies.effective(member, "secured")
    assert not effective["actions"]["create"] and not effective["actions"]["submit"]
    policies.save(owner, "secured", {"version": saved["version"], "enabled": False})
    assert records.archive(member, record["id"], record["version"])["status"] == "archived"


def test_current_role_used_and_config_versions_audited(secured):
    store, owner, member, records, record, policies = secured
    saved = policy(policies, owner, fields={"secret": {"read": [{"type": "admin"}]}})
    assert policies.list(owner)[0]["version"] == saved["version"]
    with pytest.raises(ConflictError):
        policies.save(owner, "secured", {"version": 0})
    with pytest.raises(AccessError):
        policies.list(member)
    with store._transaction() as connection:
        connection.execute("UPDATE users SET role='member' WHERE id=?", (owner.user_id,))
    assert "secret" not in records.get(owner, record["id"])["values"]
    with pytest.raises(AccessError):
        policies.save(owner, "secured", {"version": saved["version"]})
    assert any(e["type"] == "enterprise.permissions.changed" for e in store.events(member))


def test_dated_position_and_exact_department_membership_is_current(secured):
    _, owner, member, records, record, policies = secured
    org = OrganisationService(records.store)
    unit = org.create_unit(owner, UnitCreate(name="研发部", type="department"))
    position = org.create_position(owner, PositionCreate(name="分析员", unit_id=unit["id"]))
    assignment = org.create_assignment(owner, AssignmentCreate(user_id=member.user_id, position_id=position["id"]))
    policy(policies, owner, fields={"secret": {"read": [{"type": "position", "id": position["id"]}]}})
    assert "secret" in records.get(member, record["id"])["values"]
    from hive.enterprise.organisation import AssignmentPatch
    org.update_assignment(owner, assignment["id"], AssignmentPatch(version=assignment["version"], active=False))
    assert "secret" not in records.get(member, record["id"])["values"]
    saved = policies.list(owner)[0]
    policies.save(owner, "secured", {"version": saved["version"], "actions": {"read": [{"type": "unit", "id": unit["id"]}]}})
    assert records.records(member) == ([], 0)


@pytest.mark.parametrize("body", [
    {"actions": {"invented": []}}, {"actions": {"read": [{"type": "user"}]}},
    {"fields": {"secret": {"read": [{"type": "owner", "id": "unexpected"}]}}},
])
def test_policy_contract_rejects_unknown_actions_and_ambiguous_subjects(body):
    with pytest.raises(ValidationError):
        PolicyEdit.model_validate({"version": 0, **body})


def test_policy_rejects_unknown_fields_and_other_tenant_subjects(secured):
    store, owner, _, _, _, policies = secured
    outsider, _ = Auth(store).register("policy-outside@example.com", "long enough password", "外部")
    for body in ({"fields": {"unknown": {"read": []}}}, {"actions": {"read": [{"type": "user", "id": outsider.user_id}]}}):
        with pytest.raises(ValueError):
            policy(policies, owner, **body)


def test_create_idempotency_does_not_bypass_current_policy_and_zero_survives(secured):
    _, owner, member, records, _, policies = secured
    body = {"object_key": "secured", "title": "新数据", "values": {"public": "初始", "amount": 0}, "idempotency_key": "new"}
    first = records.create(member, body)
    assert records.create(member, body)["id"] == first["id"]
    policy(policies, owner, fields={"amount": {"write": [{"type": "admin"}]}})
    with pytest.raises(AccessError):
        records.create(member, body)


def test_csv_download_blocks_spreadsheet_formula_and_retains_types(secured):
    _, _, member, records, record, _ = secured
    records.edit(member, record["id"], {"version": record["version"], "title": "=HYPERLINK(1)",
                                      "values": {"public": " @cmd", "amount": -1}})
    cells = list(csv.reader(io.StringIO(records.export_csv(member, "secured").lstrip("\ufeff"))))
    assert cells[1][1] == "'=HYPERLINK(1)"
    assert "' @cmd" in cells[1] and "-1" in cells[1]


def test_api_overview_export_and_effective_use_same_policy(tmp_path):
    app = create_app(tmp_path, run_workers=False)
    with TestClient(app) as client:
        client.post("/api/auth/register", json={"email": "api@policy.test", "password": "long enough password", "name": "管理员"})
        schema = {"key": "api_secured", "name": "接口对象", "fields": [{"key": "value", "label": "值"}]}
        assert client.post("/api/enterprise/schemas", json=schema).status_code == 200
        record = client.post("/api/enterprise/records", json={"object_key": "api_secured", "title": "标题", "values": {"value": "不该泄露"}}).json()
        saved = client.put("/api/enterprise/permissions/api_secured", json={"version": 0, "fields": {"value": {"read": []}}})
        assert saved.status_code == 200, saved.text
        assert client.get(f'/api/enterprise/records/{record["id"]}').json()["values"] == {}
        exported = client.get("/api/enterprise/record-export?object_key=api_secured")
        assert exported.status_code == 200 and "不该泄露" not in exported.text
        assert "attachment" in exported.headers["Content-Disposition"]
        assert client.get("/api/enterprise/permissions/effective?object_key=api_secured").json()["readable_fields"] == []
        saved = client.put("/api/enterprise/permissions/api_secured", json={"version": saved.json()["version"], "actions": {"read": []}})
        assert saved.status_code == 200
        assert client.get("/api/enterprise/overview").json()["business_records"] == 0
        assert client.get(f'/api/enterprise/records/{record["id"]}').status_code == 403


def test_ai_team_input_cannot_broaden_field_audience(secured):
    _, owner, member, _, record, policies = secured
    policy(policies, owner, fields={"secret": {"read": [{"type": "admin"}]}})
    with policies.store._read_snapshot() as connection:
        with pytest.raises(AccessError):
            policies.require_ai(connection, owner, record)
        private = {**record, "scope": "private", "owner_id": owner.user_id}
        policies.require_ai(connection, owner, private)
        with pytest.raises(AccessError):
            policies.require_ai(connection, member, private)


def test_removed_fields_stay_hidden_in_history_after_migration_and_policy_replacement(secured):
    _, owner, member, records, record, policies = secured
    saved = policy(policies, owner, fields={"secret": {"read": [{"type": "admin"}]}})
    schema = next(item for item in records.schemas(owner) if item["key"] == "secured")
    revised = records.revise_schema(owner, "secured", {"version": schema["version"],
        "fields": [field for field in schema["fields"] if field["key"] != "secret"]})
    records.migrate(owner, record["id"], {"version": record["version"], "target_revision": revised["revision"],
                                         "values": {"public": "迁移", "amount": 0}})
    policies.save(owner, "secured", {"version": saved["version"], "fields": {}})
    assert "98123" not in str(records.history(member, record["id"]))
    assert all("secret" not in row["values"] for row in records.history(owner, record["id"]))
    # A rule for a published historical field can still be retained or tightened.
    policies.save(owner, "secured", {"version": saved["version"] + 1, "fields": {"secret": {"read": []}}})


def test_migration_cannot_erase_readonly_field_by_omission(secured):
    _, owner, member, records, record, policies = secured
    policy(policies, owner, fields={"secret": {"write": []}})
    schema = next(item for item in records.schemas(owner) if item["key"] == "secured")
    revised = records.revise_schema(owner, "secured", {"version": schema["version"], "fields": schema["fields"]})
    with pytest.raises(AccessError):
        records.migrate(member, record["id"], {"version": record["version"], "target_revision": revised["revision"],
                                              "values": {"public": "尝试删除只读值", "amount": 0}})
    assert records.get(member, record["id"])["values"]["secret"] == "保密指纹-98123"
