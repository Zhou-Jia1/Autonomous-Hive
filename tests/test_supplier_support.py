"""Actual internal sources, original bytes and standard human process helpers."""

import io
import uuid
from datetime import timedelta
from types import SimpleNamespace

import pytest
from test_enterprise_decimal import decimal_case as decimal_fixture
from test_enterprise_decimal import decimal_pg_url as postgres_fixture

from hive.enterprise.apps import APP_BY_KEY
from hive.enterprise.materials import RecordMaterials
from hive.enterprise.organisation import OrganisationService, UnitCreate
from hive.enterprise.processes import ProcessService
from hive.enterprise.supplier_governance import SupplierGovernanceService
from hive.enterprise.supplier_governance_contract import APP_KEY
from hive.enterprise.supplier_state import today

decimal_case = decimal_fixture
decimal_pg_url = postgres_fixture


def key():
    return uuid.uuid4().hex


def attach_governance(c):
    """Reusable by real L/M/N fixtures; no approved records or facts are inserted."""
    package = APP_BY_KEY[APP_KEY]
    c.records.install(c.user, package)
    c.materials = getattr(c, "materials", None) or RecordMaterials(c.store)
    c.processes = getattr(c, "processes", None) or ProcessService(c.store, None)
    c.governance = SupplierGovernanceService(c.store, c.materials)
    c.gov_current = lambda row: c.records.get(c.user, row["id"])

    def original(
        row, content=b"actual synthetic supplier governance evidence, internal manual review only", actor=None
    ):
        current = c.records.get(actor or c.user, row["id"])
        return c.materials.upload(
            actor or c.user,
            row["id"],
            current["version"],
            key(),
            "supplier-governance-original.txt",
            io.BytesIO(content),
        )["material"]

    def approve(row, reviewers=None, actor=None):
        actor = actor or c.user
        reviewers = reviewers or [c.user]
        definition = c.processes.create_definition(
            c.user,
            {
                "name": "供应商治理实际人工评审",
                "object_key": row["object_key"],
                "nodes": [
                    {
                        "id": "review",
                        "type": "approval",
                        "approval": "all",
                        "assignee_ids": [u.user_id for u in reviewers],
                        "next": "end",
                    },
                    {"id": "end", "type": "end"},
                ],
            },
        )
        process = c.processes.start(
            actor, {"record_id": row["id"], "definition_id": definition["id"], "idempotency_key": key()}
        )
        assert process["status"] == "waiting_approval"
        for reviewer in reviewers:
            process = c.processes.act(
                reviewer,
                process["id"],
                {
                    "version": process["version"],
                    "action": "approve",
                    "comment": "本人对照真实非空原件与本地来源逐项批准",
                },
            )
        assert process["status"] == "completed"
        return c.records.get(actor, row["id"])

    def source(data, *, actor=None, scope="team", anchor=None, idempotency_key=None):
        body = {
            "scope": scope,
            "reason": "实际资料、真实原件与标准人工审核后登记",
            "idempotency_key": idempotency_key or key(),
            "data": data,
        }
        if anchor:
            body.update(
                anchor_id=anchor["id"], version=c.records.get(actor or c.user, anchor["id"])["version"]
            )
        return c.governance.create(actor or c.user, body), body

    def applied(data, *, actor=None, reviewers=None, scope="team", anchor=None):
        created, create_body = source(data, actor=actor, scope=scope, anchor=anchor)
        row = created["record"]
        material = original(row, actor=actor)
        row = approve(row, reviewers, actor)
        apply_body = {"version": row["version"], "material_id": material["id"], "idempotency_key": key()}
        result = c.governance.apply(actor or c.user, row["id"], apply_body)
        return SimpleNamespace(
            result=result, source=row, material=material, create_body=create_body, apply_body=apply_body
        )

    c.gov_file = original
    c.gov_approve = approve
    c.gov_source = source
    c.gov_applied = applied
    return c


@pytest.fixture
def supplier_context(decimal_case):
    from datetime import date

    store, user, records = decimal_case
    c = attach_governance(SimpleNamespace(store=store, user=user, records=records))
    records.install(user, APP_BY_KEY["procurement"])
    c.today = today()
    c.until = (date.fromisoformat(c.today) + timedelta(days=365)).isoformat()
    c.unit = OrganisationService(store).create_unit(
        user, UnitCreate(name="真实隔离采购组织", type="company", code=key())
    )

    def supplier(*, scope="team", name="人工原件核对供应商", actor=None):
        actor = actor or user
        row = records.create(
            actor,
            {
                "object_key": "supplier",
                "title": name,
                "scope": scope,
                "values": {
                    "supplier_code": key(),
                    "company_name": name,
                    "qualification": "人工资料；未联网官方核验",
                },
                "idempotency_key": key(),
            },
        )
        c.gov_file(row, actor=actor)
        return c.gov_approve(row, reviewers=[actor], actor=actor)

    c.new_supplier = supplier
    c.supplier = supplier()
    return c


def establish_scope(c, *, enforcement="selected_origins", required=()):
    category = c.gov_applied(
        {
            "operation": "category_define",
            "organization_unit_id": c.unit["id"],
            "code": key(),
            "label": "实际批准设备供应品类",
            "rule_version": "local_category_v1",
        }
    ).result["result"]
    policy = c.gov_applied(
        {
            "operation": "scope_policy",
            "organization_unit_id": c.unit["id"],
            "category_id": category["id"],
            "region": "本地明确履约区域",
            "policy_version": "local_review_v1",
            "enabled": True,
            "enforcement": enforcement,
            "required_qualification_types": list(required),
            "allowed_grades": ["A", "B"],
            "valid_from": c.today,
            "valid_until": c.until,
            "reviewer_user_ids": [c.user.user_id],
        }
    ).result["result"]
    return category, policy


def register_supplier(c, supplier=None, identity=None, scope=None):
    supplier = supplier or c.supplier
    return c.gov_applied(
        {
            "operation": "registration",
            "supplier_id": supplier["id"],
            "jurisdiction": "declared-local",
            "identity_value": identity or "MANUAL-" + key(),
            "legal_name": supplier["values"]["company_name"],
            "submitted_date": c.today,
            "responsible_user_id": c.user.user_id,
        },
        scope=scope or supplier["scope"],
    )


def new_purchase(c):
    row = c.records.create(
        c.user,
        {
            "object_key": "purchase_request",
            "title": "实际原需求，未从物品文本推断组织",
            "scope": "team",
            "values": {
                "items": "人工明确的规格文本，不自动拆分类",
                "quantity": 2,
                "unit": "台",
                "budget": "100",
                "currency": "CNY",
                "delivery_date": c.until,
                "reason": "实际独立需求",
            },
            "idempotency_key": key(),
        },
    )
    c.gov_file(row)
    return c.gov_approve(row)


def mapped_admission(c, *, required=(), enforcement="selected_origins"):
    category, policy = establish_scope(c, enforcement=enforcement, required=required)
    registration = register_supplier(c)
    purchase = new_purchase(c)
    mapping = c.gov_applied(
        {"operation": "origin_mapping", "purchase_id": purchase["id"], "policy_id": policy["id"]}
    )
    qualifications = []
    for kind in required:
        qualification = c.gov_applied(
            {
                "operation": "qualification",
                "supplier_id": c.supplier["id"],
                "policy_ids": [policy["id"]],
                "qualification_type": kind,
                "rule_version": "manual_certificate_v1",
                "certificate_reference": key(),
                "declared_issuer": "原件声明的颁发方；未联网认证",
                "information_date": c.today,
                "valid_from": c.today,
                "valid_until": c.until,
                "reviewer_user_ids": [c.user.user_id],
            }
        )
        qualifications.append(qualification)
    admission = c.gov_applied(
        {
            "operation": "admission",
            "supplier_id": c.supplier["id"],
            "policy_id": policy["id"],
            "decision": "admitted",
            "grade": "A",
            "rule_version": "manual_admission_v1",
            "valid_from": c.today,
            "valid_until": c.until,
            "review_due": c.until,
            "reviewer_user_ids": [c.user.user_id],
            "qualification_ids": [q.result["result"]["id"] for q in qualifications],
            "review_basis": "本人实际核对原件及已批准范围与逐证资料",
        }
    )
    return SimpleNamespace(**locals())
