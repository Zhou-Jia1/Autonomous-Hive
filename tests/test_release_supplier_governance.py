"""Read-only release fences; historical marker fixtures are not business proofs."""

import json
from copy import deepcopy
from pathlib import Path

import pytest
from test_enterprise_decimal import decimal_case as decimal_fixture
from test_enterprise_decimal import decimal_pg_url as postgres_fixture
from test_procurement_lot_smoke import lots as lots_fixture
from test_procurement_lot_smoke import operations, project_cost  # noqa: F401
from test_procurement_lot_smoke import sourcing as sourcing_fixture
from test_release_project_reconciliation import assert_history_fenced
from test_runtime_release import source_tree
from test_supplier_support import supplier_context as supplier_fixture

from hive.enterprise.procurement_allocation_effects import ORDER_ISSUES
from hive.enterprise.procurement_finance_contract import FACT_KINDS as FINANCE_FACTS
from hive.enterprise.procurement_finance_contract import SOURCE_KEYS as FINANCE_SOURCES
from hive.enterprise.procurement_purpose_contract import FACT_KINDS as PURPOSE_FACTS
from hive.enterprise.procurement_purpose_contract import SOURCE_KEYS as PURPOSE_SOURCES
from hive.enterprise.procurement_sourcing import ISSUES
from hive.enterprise.records import stable_id
from hive.enterprise.supplier_governance_contract import (
    CAPABILITY,
    CATEGORIES,
    FACT_KINDS,
    OPERATION_SOURCE,
    PAYLOAD_TYPES,
    PROTOCOL,
    SOURCE_KEYS,
)
from hive.enterprise.supplier_governance_models import SupplierSourceCreate
from scripts import check_release_compatibility as gate
from scripts.build_runtime_release import build_release

decimal_case = decimal_fixture
decimal_pg_url = postgres_fixture
supplier_context = supplier_fixture
lots = lots_fixture
sourcing = sourcing_fixture


def operation_request(operation):
    common = {
        "supplier_id": "original-supplier",
        "reviewer_user_ids": ["actual-reviewer"],
        "valid_from": "2026-01-01",
        "valid_until": "2027-01-01",
    }
    data = {
        "category_define": {
            "organization_unit_id": "unit",
            "code": "category",
            "label": "设备",
            "rule_version": "v1",
        },
        "scope_policy": {
            "organization_unit_id": "unit",
            "category_id": "category",
            "region": "local",
            "policy_version": "v1",
            "enabled": True,
            "enforcement": "selected_origins",
            "allowed_grades": ["A"],
        },
        "origin_mapping": {"purchase_id": "original-purchase", "policy_id": "approved-policy"},
        "registration": {
            "jurisdiction": "local",
            "identity_value": "declared-id",
            "legal_name": "声明主体",
            "submitted_date": "2026-01-01",
            "responsible_user_id": "owner",
        },
        "identity_resolution": {
            "candidate_id": "candidate",
            "decision": "link_existing",
            "review_basis": "真实资料核对",
        },
        "qualification": {
            "policy_ids": ["policy"],
            "qualification_type": "certificate",
            "rule_version": "v1",
            "certificate_reference": "certificate",
            "declared_issuer": "declared issuer",
            "information_date": "2026-01-01",
        },
        "qualification_withdrawal": {"qualification_id": "certificate", "withdrawal_date": "2026-01-01"},
        "admission": {
            "policy_id": "policy",
            "decision": "admitted",
            "grade": "A",
            "rule_version": "v1",
            "review_basis": "真实资料核对",
            "review_due": "2026-12-01",
        },
        "capability": {
            "policy_ids": ["policy"],
            "capacity": "10",
            "capacity_unit": "台",
            "period_start": "2026-01-01",
            "period_end": "2026-12-01",
            "delivery_regions": ["local"],
            "information_date": "2026-01-01",
            "declared_by": "内部代录",
        },
        "contact_change": {
            "purpose": "delivery",
            "name": "联系人",
            "channel_type": "email",
            "channel": "synthetic@local.test",
            "visibility": "team",
        },
        "performance": {
            "order_kind": "allocated",
            "issue_id": "issue",
            "order_line_id": "line",
            "evaluation_date": "2026-01-01",
            "dimension": "delivery",
            "score": "90",
            "opinion": "内部主观意见",
        },
        "performance_review": {
            "performance_id": "performance",
            "review_type": "internal_objection",
            "opinion": "内部代录异议",
            "dimension": "delivery",
        },
        "risk": {
            "policy_id": "policy",
            "decision": "report",
            "category": "delivery",
            "evidence_date": "2026-01-01",
            "description": "人工风险资料",
        },
        "exit": {
            "policy_ids": ["policy"],
            "exit_date": "2026-01-01",
            "handling_owner_id": "owner",
            "handling_due": "2026-12-01",
        },
        "exit_close": {"exit_id": "exit", "closure_basis": "真实本地未结逐项核对"},
    }[operation]
    schema = SupplierSourceCreate.model_json_schema()
    definition = next(
        row
        for row in schema["$defs"].values()
        if row.get("properties", {}).get("operation", {}).get("const") == operation
    )
    values = {key: value for key, value in common.items() if key in definition["properties"]}
    return SupplierSourceCreate.model_validate(
        {
            "scope": "team",
            "reason": "固定历史结构测试，非审批或执行证明",
            "idempotency_key": "source-key",
            "data": {**values, **data, "operation": operation},
        }
    ).model_dump()


def protocol_values(operation="category_define"):
    request = operation_request(operation)
    return {
        "supplier_data": json.dumps(
            {
                "format_version": 1,
                "protocol": PROTOCOL,
                "record_ids": ["original-historical-reference"],
                "fact_refs": [],
                "data": {
                    "payload_type": PAYLOAD_TYPES[OPERATION_SOURCE[operation]],
                    "request": request,
                    "display": {},
                },
            }
        ),
        "reason": request["reason"],
        "request_digest": stable_id(request),
    }


def manifests(root):
    source_tree(root)
    contract = root / "hive/runtime_contract.json"
    capabilities = json.loads(
        (Path(__file__).resolve().parents[1] / "hive/runtime_contract.json").read_text()
    )["capabilities"]
    previous = [capability for capability in capabilities if capability != CAPABILITY]
    contract.write_text(json.dumps({"capabilities": previous}), encoding="utf-8")
    old, _ = build_release(root, "before-supplier-governance")
    contract.write_text(json.dumps({"capabilities": [*previous, CAPABILITY]}), encoding="utf-8")
    new, _ = build_release(root, "with-supplier-governance")
    return old / "release.json", new / "release.json"


def test_old_runtime_cannot_consume_closed_supplier_history(decimal_case, tmp_path):
    store, user, _ = decimal_case
    old, new = manifests(tmp_path / "release")
    assert gate.check_compatibility(old, store.data_dir, getattr(store, "database_url", None))["compatible"]
    # Explicit compatibility marker, not an approved category or financial fact.
    store.create(CATEGORIES, {"status": "closed", "source_id": "removed-historical-source"}, user)
    assert_history_fenced(store, old, new, {CAPABILITY})


def test_exact_new_vocabulary_does_not_expand_old_finance_or_purpose_capabilities():
    assert len(SOURCE_KEYS) == 15 and SOURCE_KEYS == gate.SUPPLIER_GOVERNANCE_SOURCES
    assert OPERATION_SOURCE == gate.SUPPLIER_GOVERNANCE_OPERATION_SOURCES
    assert len(FACT_KINDS) == 22 and FACT_KINDS == gate.FACT_CAPABILITIES[CAPABILITY]
    assert FINANCE_SOURCES == gate.PROCUREMENT_SETTLEMENT_SOURCES
    assert PURPOSE_SOURCES == gate.PROCUREMENT_PURPOSE_SOURCES
    assert FINANCE_FACTS == gate.FACT_CAPABILITIES[gate.PROCUREMENT_SETTLEMENT_CAPABILITY]
    assert PURPOSE_FACTS == gate.FACT_CAPABILITIES[gate.PROCUREMENT_PURPOSE_CAPABILITY]
    assert not SOURCE_KEYS & (FINANCE_SOURCES | PURPOSE_SOURCES)
    assert not FACT_KINDS & (FINANCE_FACTS | PURPOSE_FACTS)
    runtime = json.loads((Path(__file__).resolve().parents[1] / "hive/runtime_contract.json").read_text())
    assert CAPABILITY in runtime["capabilities"]


@pytest.mark.parametrize("kind", sorted(FACT_KINDS - {CATEGORIES}))
def test_each_immutable_historical_supplier_kind_fences_old_runtime(decimal_case, tmp_path, kind):
    store, user, _ = decimal_case
    old, new = manifests(tmp_path / "release")
    store.create(kind, {"status": "reversed", "active": False, "source_id": "orphan-historical-source"}, user)
    assert_history_fenced(store, old, new, {CAPABILITY})


@pytest.mark.parametrize("source", sorted(SOURCE_KEYS))
@pytest.mark.parametrize("slot", ["key", "schema_key", "object_key"])
def test_all_exact_source_identity_slots_and_bounded_containers(source, slot):
    assert gate.supplier_governance_source({slot: source})
    for container in ("schema_snapshot", "definition_snapshot", "context", "record", "snapshot"):
        assert gate.supplier_governance_source({container: {slot: source}})
    assert not gate.supplier_governance_source({"notes": source, "metadata": {slot: source}})


@pytest.mark.parametrize(
    "kind,data",
    [
        ("enterprise_schemas", {"key": "supplier_category_source"}),
        ("enterprise_schema_versions", {"schema_key": "supplier_qualification_source"}),
        ("enterprise_records", {"object_key": "supplier_registration_source"}),
        ("enterprise_record_revisions", {"schema_snapshot": {"object_key": "supplier_admission_source"}}),
        (
            "enterprise_processes",
            {"definition_snapshot": {"context": {"record": {"object_key": "supplier_exit_source"}}}},
        ),
    ],
)
def test_original_and_migrated_history_identity_slots_fence_runtime(decimal_case, tmp_path, kind, data):
    store, user, _ = decimal_case
    old, new = manifests(tmp_path / "release")
    store.create(kind, data, user)
    assert_history_fenced(store, old, new, {CAPABILITY})


@pytest.mark.parametrize("operation", sorted(OPERATION_SOURCE))
def test_full_actual_DTO_structure_and_payload_discriminator(operation):
    values = protocol_values(operation)
    assert gate.supplier_governance_protocol(values)
    body = operation_request(operation)
    definition = next(
        row
        for row in SupplierSourceCreate.model_json_schema()["$defs"].values()
        if row.get("properties", {}).get("operation", {}).get("const") == operation
    )
    required, optional = gate.SUPPLIER_GOVERNANCE_REQUEST_FIELDS[operation]
    assert set(required.split()) == set(definition["required"]) - {"operation"}
    assert set(optional.split()) == set(definition["properties"]) - set(definition["required"])
    assert gate._supplier_request_operation(body) == operation


@pytest.mark.parametrize(
    "kind,data",
    [
        ("enterprise_records", {"object_key": "ordinary_note", "values": protocol_values()}),
        (
            "enterprise_record_revisions",
            {"record_id": "deleted-original", "values": protocol_values("performance")},
        ),
        ("enterprise_processes", {"status": "completed", "snapshot": protocol_values("exit_close")}),
        (
            "enterprise_processes",
            {"snapshot": {"context": {"record": {"values": protocol_values("qualification")}}}},
        ),
    ],
)
def test_complete_orphan_protocol_after_identity_migration_requires_only_own_capability(
    decimal_case, tmp_path, kind, data
):
    store, user, _ = decimal_case
    old, new = manifests(tmp_path / "release")
    store.create(kind, data, user)
    assert_history_fenced(store, old, new, {CAPABILITY})


@pytest.mark.parametrize(
    "mutation",
    [
        "boolean-version",
        "string-version",
        "wrong-version",
        "wrong-protocol",
        "extra-envelope",
        "missing-envelope",
        "empty-roots",
        "bad-record-ref",
        "duplicate-record",
        "bad-fact-ref",
        "bad-fact-kind",
        "bad-fact-id",
        "extra-data",
        "missing-type",
        "wrong-type",
        "loose-type",
        "empty-request",
        "extra-request",
        "boolean-anchor-version",
        "unpaired-anchor",
        "bad-operation",
        "operation-array",
        "extra-operation",
        "missing-required-operation",
        "empty-required-operation",
        "wrong-display",
        "wrong-reason",
        "non-json",
    ],
)
def test_incomplete_or_loose_protocol_does_not_impose_supplier_capability(mutation):
    values = protocol_values()
    payload = json.loads(values["supplier_data"])
    data = payload["data"]
    if mutation == "boolean-version":
        payload["format_version"] = True
    elif mutation == "string-version":
        payload["format_version"] = "1"
    elif mutation == "wrong-version":
        payload["format_version"] = 2
    elif mutation == "wrong-protocol":
        payload["protocol"] += " "
    elif mutation == "extra-envelope":
        payload["approved"] = True
    elif mutation == "missing-envelope":
        payload.pop("fact_refs")
    elif mutation == "empty-roots":
        payload["record_ids"] = []
    elif mutation == "bad-record-ref":
        payload["record_ids"] = [[]]
    elif mutation == "duplicate-record":
        payload["record_ids"] *= 2
    elif mutation == "bad-fact-ref":
        payload["fact_refs"] = [{"kind": "enterprise_units"}]
    elif mutation == "bad-fact-kind":
        payload["fact_refs"] = [{"kind": "file://notes", "id": "item"}]
    elif mutation == "bad-fact-id":
        payload["fact_refs"] = [{"kind": "enterprise_units", "id": []}]
    elif mutation == "extra-data":
        data["approved"] = True
    elif mutation == "missing-type":
        data.pop("payload_type")
    elif mutation == "wrong-type":
        data["payload_type"] = "qualification_v1"
    elif mutation == "loose-type":
        data["payload_type"] += " "
    elif mutation == "empty-request":
        data["request"] = {}
    elif mutation == "extra-request":
        data["request"]["approved"] = True
    elif mutation == "boolean-anchor-version":
        data["request"].update(anchor_id="item", version=True)
    elif mutation == "unpaired-anchor":
        data["request"]["anchor_id"] = "item"
    elif mutation == "bad-operation":
        data["request"]["data"]["operation"] = "admin_approve"
    elif mutation == "operation-array":
        data["request"]["data"]["operation"] = []
    elif mutation == "extra-operation":
        data["request"]["data"]["approved"] = True
    elif mutation == "missing-required-operation":
        data["request"]["data"].pop("organization_unit_id")
    elif mutation == "empty-required-operation":
        data["request"]["data"]["organization_unit_id"] = ""
    elif mutation == "wrong-display":
        data["display"] = []
    elif mutation == "wrong-reason":
        data["request"]["reason"] = "other request"
    values["supplier_data"] = "not JSON" if mutation == "non-json" else json.dumps(payload)
    assert not gate.supplier_governance_protocol(values)


@pytest.mark.parametrize(
    "kind,data",
    [
        (
            "enterprise_records",
            {"object_key": "ordinary_note", "values": {"supplier_data": "supplier_governance_v1"}},
        ),
        (
            "enterprise_processes",
            {
                "snapshot": {"notes": protocol_values()},
                "metadata": {"object_key": "supplier_category_source"},
            },
        ),
        (
            "enterprise_record_revisions",
            {"description": "supplier_exit_source", "values": {"protocol": PROTOCOL}},
        ),
    ],
)
def test_user_prose_and_arbitrary_metadata_do_not_force_supplier_runtime(decimal_case, tmp_path, kind, data):
    store, user, _ = decimal_case
    old, _ = manifests(tmp_path / "release")
    store.create(kind, data, user)
    assert (
        CAPABILITY
        not in gate.check_compatibility(old, store.data_dir, getattr(store, "database_url", None))[
            "required_capabilities"
        ]
    )


def test_actual_generated_approved_supplier_source_and_fact_are_detected_without_model_calls(
    supplier_context, tmp_path, monkeypatch
):
    from hive.provider import ModelProvider

    def forbidden(*args, **kwargs):
        raise AssertionError("release scanner must never invoke a model")

    monkeypatch.setattr(ModelProvider, "request", forbidden)
    c = supplier_context
    applied = c.gov_applied(
        {
            "operation": "category_define",
            "organization_unit_id": c.unit["id"],
            "code": "real-category",
            "label": "真实来源品类",
            "rule_version": "manual-v1",
        }
    )
    source = c.records.get(c.user, applied.source["id"])
    assert source["status"] == "approved"
    assert gate.supplier_governance_protocol(source["values"])
    assert gate.supplier_governance_source(source)
    old, new = manifests(tmp_path / "release")
    with pytest.raises(ValueError, match=CAPABILITY):
        gate.check_compatibility(old, c.store.data_dir, getattr(c.store, "database_url", None))
    result = gate.check_compatibility(new, c.store.data_dir, getattr(c.store, "database_url", None))
    assert CAPABILITY in result["required_capabilities"]


def test_actual_generated_duplicate_aliases_remain_typed_after_identity_loss(supplier_context):
    c = supplier_context
    result = c.gov_applied(
        {
            "operation": "registration",
            "supplier_id": c.supplier["id"],
            "jurisdiction": "declared-local",
            "identity_value": "ACTUAL-DUPLICATE-ALIASES",
            "legal_name": c.supplier["values"]["company_name"],
            "aliases": ["同一真实声明别名", "同一真实声明别名"],
            "submitted_date": c.today,
            "responsible_user_id": c.user.user_id,
        }
    )
    source = c.records.get(c.user, result.source["id"])
    request = json.loads(source["values"]["supplier_data"])["data"]["request"]
    assert request["data"]["aliases"] == ["同一真实声明别名", "同一真实声明别名"]
    assert gate.supplier_governance_protocol(source["values"])
    assert gate.supplier_governance_history({"values": source["values"]})


def issue_basis(purchase_ids=("original-purchase",), governed=True):
    from hive.enterprise.supplier_issue_basis import SupplierIssueBasis

    scope = {"scope_key": "scope", "policy_id": "policy", "admission_id": "admission"}
    basis = {
        "format_version": 1,
        "protocol": "supplier_governance_issue_basis_v1",
        "supplier_id": "supplier",
        "scopes": [scope] if governed else [],
        "origin_mappings": [
            {
                "purchase_id": identifier,
                "mapping_id": "mapping" if governed else None,
                **(scope if governed else {key: None for key in scope}),
            }
            for identifier in purchase_ids
        ],
    }
    return SupplierIssueBasis.model_validate(basis).model_dump()


@pytest.mark.parametrize("kind", [ISSUES, ORDER_ISSUES])
def test_standalone_issue_carrier_without_governance_source_history_fences_old_runtime(
    decimal_case, tmp_path, kind
):
    store, user, _ = decimal_case
    old, new = manifests(tmp_path / "release")
    row = {"supplier_id": "supplier", "supplier_governance_basis": issue_basis()}
    row.update(
        {"purchase_id": "original-purchase"}
        if kind == ISSUES
        else {"lines": [{"purchase_id": "original-purchase"}]}
    )
    store.create(kind, row, user)  # Explicit protocol marker, not an issued business order.
    assert_history_fenced(
        store,
        old,
        new,
        {
            CAPABILITY,
            "enterprise-procurement-sourcing-v1" if kind == ISSUES else "enterprise-procurement-planning-v1",
        },
    )


@pytest.mark.parametrize("source", ["purchase_order_source", "procurement_lot_order_source"])
def test_standalone_typed_source_marker_fences_even_when_stamp_is_missing(decimal_case, tmp_path, source):
    store, user, _ = decimal_case
    old, new = manifests(tmp_path / "release")
    store.create(
        "enterprise_records",
        {
            "object_key": source,
            "domain_locks": {
                "supplier_governance_issue_basis": {
                    "required": True,
                    "issue_id": "historical-issue",
                    "basis_digest": stable_id(issue_basis()),
                }
            },
        },
        user,
    )
    assert_history_fenced(
        store,
        old,
        new,
        {
            CAPABILITY,
            "enterprise-procurement-sourcing-v1"
            if source == "purchase_order_source"
            else "enterprise-procurement-planning-v1",
        },
    )


@pytest.mark.parametrize("governed", [False, True])
def test_standalone_basis_recognizer_matches_real_strict_schema(governed):
    value = issue_basis(("first-original", "second-original"), governed)
    assert gate.supplier_issue_basis(value, "supplier", ["second-original", "first-original"])
    if governed:
        mixed = deepcopy(value)
        mixed["origin_mappings"][1].update(
            {key: None for key in ("mapping_id", "scope_key", "policy_id", "admission_id")}
        )
        assert gate.supplier_issue_basis(mixed, "supplier", ["first-original", "second-original"])


@pytest.mark.parametrize(
    "mutation",
    [
        "boolean-version",
        "string-version",
        "version",
        "protocol",
        "extra",
        "missing",
        "supplier",
        "empty-origins",
        "duplicate-origin",
        "duplicate-scope",
        "extra-origin",
        "partial-null",
        "empty-id",
        "space-id",
        "array-id",
        "missing-origin",
        "dangling-scope",
        "wrong-scope",
        "scope-array",
        "origins-array",
    ],
)
def test_invalid_issue_basis_is_not_a_typed_carrier(mutation):
    from hive.enterprise.supplier_issue_basis import checked_issue_basis
    from hive.store import ConflictError

    basis = issue_basis()
    if mutation == "boolean-version":
        basis["format_version"] = True
    elif mutation == "string-version":
        basis["format_version"] = "1"
    elif mutation == "version":
        basis["format_version"] = 2
    elif mutation == "protocol":
        basis["protocol"] += " "
    elif mutation == "extra":
        basis["approved"] = True
    elif mutation == "missing":
        basis.pop("scopes")
    elif mutation == "supplier":
        basis["supplier_id"] = "other-supplier"
    elif mutation == "empty-origins":
        basis["origin_mappings"] = []
    elif mutation == "duplicate-origin":
        basis["origin_mappings"] *= 2
    elif mutation == "duplicate-scope":
        basis["scopes"] *= 2
    elif mutation == "extra-origin":
        basis["origin_mappings"][0]["approved"] = True
    elif mutation == "partial-null":
        basis["origin_mappings"][0]["admission_id"] = None
    elif mutation == "empty-id":
        basis["origin_mappings"][0]["mapping_id"] = ""
    elif mutation == "space-id":
        basis["origin_mappings"][0]["purchase_id"] += " "
    elif mutation == "array-id":
        basis["origin_mappings"][0]["purchase_id"] = []
    elif mutation == "missing-origin":
        basis["origin_mappings"][0]["purchase_id"] = "other-origin"
    elif mutation == "dangling-scope":
        basis["scopes"] = []
    elif mutation == "wrong-scope":
        basis["scopes"][0]["policy_id"] = "other-policy"
    elif mutation == "scope-array":
        basis["scopes"] = {}
    else:
        basis["origin_mappings"] = {}
    assert not gate.supplier_issue_basis(basis, "supplier", ["original-purchase"])
    with pytest.raises(ConflictError):
        checked_issue_basis(basis, "supplier", ["original-purchase"])


@pytest.mark.parametrize(
    "mutation",
    ["boolean-integer", "not-required", "missing-digest", "bad-digest", "array-id", "extra", "similar-key"],
)
def test_source_marker_requires_exact_server_metadata_shape(mutation):
    marker = {"required": True, "issue_id": "actual-issue", "basis_digest": stable_id(issue_basis())}
    key = "supplier_governance_issue_basis"
    if mutation == "boolean-integer":
        marker["required"] = 1
    elif mutation == "not-required":
        marker["required"] = False
    elif mutation == "missing-digest":
        marker.pop("basis_digest")
    elif mutation == "bad-digest":
        marker["basis_digest"] = "human prose"
    elif mutation == "array-id":
        marker["issue_id"] = []
    elif mutation == "extra":
        marker["approved"] = True
    else:
        key += "_similar"
    assert not gate.supplier_issue_source_marker({"domain_locks": {key: marker}})


@pytest.mark.parametrize(
    "kind,data",
    [
        (
            "enterprise_records",
            {"object_key": "ordinary_note", "values": {"supplier_governance_basis": issue_basis()}},
        ),
        (
            "enterprise_records",
            {
                "object_key": "ordinary_note",
                "values": {
                    "domain_locks": {
                        "supplier_governance_issue_basis": {
                            "required": True,
                            "issue_id": "issue",
                            "basis_digest": stable_id(issue_basis()),
                        }
                    }
                },
            },
        ),
        (
            "unrelated_document",
            {
                "supplier_id": "supplier",
                "purchase_id": "original-purchase",
                "supplier_governance_basis": issue_basis(),
            },
        ),
    ],
)
def test_issue_protocol_and_marker_in_user_values_or_unrelated_kinds_are_not_carriers(
    decimal_case, tmp_path, kind, data
):
    store, user, _ = decimal_case
    old, _ = manifests(tmp_path / "release")
    store.create(kind, data, user)
    assert (
        CAPABILITY
        not in gate.check_compatibility(old, store.data_dir, getattr(store, "database_url", None))[
            "required_capabilities"
        ]
    )


def assert_actual_writer_carriers(c, issue, kind, tmp_path):
    from hive.enterprise.supplier_issue_basis import checked_issue_basis

    purchases = [issue["purchase_id"]] if kind == ISSUES else [line["purchase_id"] for line in issue["lines"]]
    basis = checked_issue_basis(issue["supplier_governance_basis"], issue["supplier_id"], purchases)
    assert gate.supplier_issue_carrier(issue, kind)
    source = c.current({"id": issue["source_id"]})
    marker = source["domain_locks"]["supplier_governance_issue_basis"]
    assert marker == {"required": True, "issue_id": issue["id"], "basis_digest": stable_id(basis)}
    assert gate.supplier_issue_source_marker(source)
    old, new = manifests(tmp_path / "release")
    with pytest.raises(ValueError, match=CAPABILITY):
        gate.check_compatibility(old, c.store.data_dir, getattr(c.store, "database_url", None))
    result = gate.check_compatibility(new, c.store.data_dir, getattr(c.store, "database_url", None))
    assert CAPABILITY in result["required_capabilities"]


def test_actual_L_writer_persists_issue_basis_and_typed_source_marker(sourcing, tmp_path):
    c = sourcing
    setup = c.setup()
    prepared = c.ready(setup)
    issue = c.issue(setup, prepared)[0]["order"]
    assert_actual_writer_carriers(c, issue, ISSUES, tmp_path)


def test_actual_M_writer_persists_issue_basis_and_typed_source_marker(lots, tmp_path):
    c = lots
    setup = c.setup()
    assert_actual_writer_carriers(c, setup.issued["order"], ORDER_ISSUES, tmp_path)
