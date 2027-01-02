"""Actual in-process supplier route contracts; no HTTP server or external calls."""

from fastapi import FastAPI
from fastapi.testclient import TestClient
from test_supplier_support import (  # noqa: F401
    decimal_case,
    decimal_pg_url,
    key,
    register_supplier,
)
from test_supplier_support import supplier_context as supplier_fixture

from hive.enterprise.supplier_governance import install_supplier_governance_routes
from hive.enterprise.supplier_governance_contract import APPLY_ACTION, CREATE_ACTION, PREFIX

supplier_context = supplier_fixture


def client(c):
    app = FastAPI()
    service = install_supplier_governance_routes(app, c.store, lambda: c.user, c.materials)
    assert service.store is c.store
    return TestClient(app)


def test_unit_root_routes_recover_original_create_and_actual_apply_without_fake_record_anchor(
    supplier_context,
):
    c = supplier_context
    with client(c) as api:
        body = {
            "scope": "team",
            "reason": "真实组织的内部批准品类，尚无采购需求也可正常建立",
            "idempotency_key": key(),
            "data": {
                "operation": "category_define",
                "organization_unit_id": c.unit["id"],
                "code": key(),
                "label": "实际独立组织品类",
                "rule_version": "actual_unit_category_v1",
            },
        }
        preview = api.post(PREFIX + "/preview", json=body)
        assert preview.status_code == 200
        created = api.post(PREFIX + "/sources", json=body)
        assert created.status_code == 200
        source = created.json()["record"]
        assert created.json()["result_kind"] == "enterprise_records"
        replay = api.get(
            PREFIX + "/command-status",
            params={
                "action": CREATE_ACTION,
                "idempotency_key": body["idempotency_key"],
            },
        )
        assert replay.status_code == 200 and replay.json()["record"]["id"] == source["id"]
        material = c.gov_file(source)
        source = c.gov_approve(source)
        apply_body = {"version": source["version"], "material_id": material["id"], "idempotency_key": key()}
        applied = api.post(PREFIX + f"/sources/{source['id']}/apply", json=apply_body)
        assert applied.status_code == 200
        status = api.get(
            PREFIX + "/command-status",
            params={
                "action": APPLY_ACTION,
                "idempotency_key": apply_body["idempotency_key"],
            },
        )
        assert status.status_code == 200 and status.json()["result"] == applied.json()["result"]
        shown = api.get(PREFIX + f"/sources/{source['id']}").json()
        assert shown["actions"][APPLY_ACTION] is False
        assert shown["applied_results"][0]["result"] == applied.json()["result"]
        assert not c.store.list("enterprise_supplier_admissions", c.user)
        assert not [
            r for r in c.store.list("enterprise_records", c.user) if r["object_key"] == "purchase_request"
        ]


def test_actual_selected_supplier_route_dto_and_strict_operation_discriminator(supplier_context):
    c = supplier_context
    registration = register_supplier(c)
    with client(c) as api:
        options = api.get(PREFIX + "/options", params={"supplier_id": c.supplier["id"]})
        summary = api.get(PREFIX + "/summary", params={"supplier_id": c.supplier["id"]})
        assert options.status_code == summary.status_code == 200
        assert options.json()["selected_supplier"] == summary.json()
        assert summary.json()["registrations"][0]["id"] == registration.result["result"]["id"]
        malformed = api.post(
            PREFIX + "/preview",
            json={
                "scope": "team",
                "reason": "严格操作不能由客户端伪造批准标记",
                "idempotency_key": key(),
                "data": {"operation": "registration", "supplier_id": c.supplier["id"], "approved": True},
            },
        )
        assert malformed.status_code == 422
