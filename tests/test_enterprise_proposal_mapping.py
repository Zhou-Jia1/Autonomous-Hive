"""Pure mapping contracts against the real 15 SUP DTOs, no business mocks."""

import importlib
import importlib.util
from copy import deepcopy
from pathlib import Path

import pytest

from hive.enterprise.tool_models import SourceRequest

DIGEST = "a" * 64
REVIEWERS = ["actual-host-reviewer"]
DAY = "2026-11-11"
UNTIL = "2027-11-11"
DATED = {"valid_from": DAY, "valid_until": UNTIL}
DATA = {
    "category_define": {
        "organization_unit_id": "unit",
        "code": "equipment",
        "label": "设备",
        "rule_version": "manual-v1",
    },
    "scope_policy": {
        **DATED,
        "organization_unit_id": "unit",
        "category_id": "category",
        "region": "甲区域",
        "policy_version": "v1",
        "enabled": True,
        "enforcement": "selected_origins",
        "allowed_grades": ["A"],
    },
    "origin_mapping": {"purchase_id": "purchase", "policy_id": "policy"},
    "registration": {
        "supplier_id": "supplier",
        "jurisdiction": "LOCAL",
        "identity_value": "DECLARED",
        "legal_name": "声明主体",
        "submitted_date": DAY,
        "responsible_user_id": "explicit-business-owner",
    },
    "identity_resolution": {
        "candidate_id": "candidate",
        "decision": "link_existing",
        "review_basis": "逐份原件核对",
    },
    "qualification": {
        **DATED,
        "supplier_id": "supplier",
        "policy_ids": ["policy"],
        "qualification_type": "manual_quality",
        "rule_version": "v1",
        "certificate_reference": "DECLARED-REF",
        "declared_issuer": "声明颁发方",
        "information_date": DAY,
    },
    "qualification_withdrawal": {"qualification_id": "qualification", "withdrawal_date": DAY},
    "admission": {
        **DATED,
        "supplier_id": "supplier",
        "policy_id": "policy",
        "decision": "admitted",
        "grade": "A",
        "rule_version": "v1",
        "review_basis": "人工逐证",
        "review_due": UNTIL,
    },
    "capability": {
        **DATED,
        "supplier_id": "supplier",
        "policy_ids": ["policy"],
        "capacity": "7.50",
        "capacity_unit": "台/月",
        "period_start": DAY,
        "period_end": UNTIL,
        "delivery_regions": ["甲区域"],
        "information_date": DAY,
        "declared_by": "内部声明",
    },
    "contact_change": {
        **DATED,
        "supplier_id": "supplier",
        "purpose": "business",
        "name": "声明联系人",
        "channel_type": "email",
        "channel": "local@example.test",
        "visibility": "private",
    },
    "performance": {
        "supplier_id": "supplier",
        "order_kind": "legacy",
        "issue_id": "issue",
        "evaluation_date": DAY,
        "dimension": "internal",
        "score": "90",
        "opinion": "主观意见，与实际指标分开",
    },
    "performance_review": {
        "performance_id": "performance",
        "review_type": "internal_objection",
        "opinion": "内部异议",
        "dimension": "internal",
        "score": "80",
    },
    "risk": {
        **DATED,
        "supplier_id": "supplier",
        "policy_id": "policy",
        "decision": "report",
        "category": "manual",
        "evidence_date": DAY,
        "description": "声明依据",
    },
    "exit": {
        "supplier_id": "supplier",
        "policy_ids": ["policy"],
        "exit_date": DAY,
        "handling_owner_id": "explicit-owner",
        "handling_due": UNTIL,
    },
    "exit_close": {"exit_id": "exit", "closure_basis": "仅实际本地清单，不证明外部结清"},
}


def api():
    # A missing feature is a test assertion, not a collection/import error.
    for name in ("proposal_models", "proposal_mapping"):
        assert importlib.util.find_spec("hive.enterprise." + name) is not None, (
            "Pure proposal mapping is not implemented"
        )
    return (
        importlib.import_module("hive.enterprise.proposal_models"),
        importlib.import_module("hive.enterprise.proposal_mapping"),
    )


def config(operation="capability", **changes):
    result = {
        "source_node_id": "actual-ai-node",
        "expected_output_schema_digest": DIGEST,
        "target_adapter": "supplier_governance_v1",
        "target_operation": operation,
        "field_map": [],
        "fixed_fields": {
            "/reason": "明确的内部提案",
            **{"/data/" + key: deepcopy(value) for key, value in DATA[operation].items()},
        },
    }
    result.update(changes)
    return result


def assemble(mapping, output=None, reviewers=None):
    models, mapper = api()
    return mapper.assemble(
        models.MappingCreate.model_validate(mapping),
        output or {},
        schema_digest=DIGEST,
        reviewer_user_ids=REVIEWERS if reviewers is None else reviewers,
    )


@pytest.mark.parametrize("operation", DATA)
def test_each_actual_operation_assembles_a_strong_source_request_without_side_effects(operation):
    m = config(operation)
    original = deepcopy(m)
    result = assemble(m, {"unmapped": "must not be copied", "scope": "team", "verified": True})
    assert result.status == "ready" and isinstance(result.request, SourceRequest)
    assert result.request.data.operation == operation
    assert result.material_origin is None and not result.missing_fields and not result.issues
    assert "unmapped" not in result.request.model_dump()["data"]
    assert m == original


@pytest.mark.parametrize(
    "target",
    [
        "/data",
        "/request",
        "/request/data",
        "/data/operation",
        "/operation",
        "/tenant_id",
        "/actor_id",
        "/scope",
        "/idempotency_key",
        "/review_definition_id",
        "/data/reviewer_user_ids",
        "/data/metrics",
        "/data/financial_floor",
        "/data/current",
        "/data/limits/1000000/maximum_amount",
    ],
)
def test_mapping_cannot_inject_authority_whole_requests_or_computed_values(target):
    models, _ = api()
    with pytest.raises(ValueError):
        models.MappingCreate.model_validate(
            config("admission", field_map=[{"output_json_pointer": "/x", "target_dto_field": target}])
        )
    with pytest.raises(ValueError):
        models.MappingCreate.model_validate(config("admission", fixed_fields={target: "x"}))


@pytest.mark.parametrize(
    "target", ["/data/responsible_user_id", "/data/handling_owner_id", "/data/visibility"]
)
def test_business_responsibility_and_contact_visibility_are_fixed_only(target):
    operation = {
        "/data/responsible_user_id": "registration",
        "/data/handling_owner_id": "exit",
        "/data/visibility": "contact_change",
    }[target]
    models, _ = api()
    with pytest.raises(ValueError):
        models.MappingCreate.model_validate(
            config(operation, field_map=[{"output_json_pointer": "/owner", "target_dto_field": target}])
        )


def test_missing_business_owner_is_not_guessed_from_host_reviewers():
    m = config("registration")
    del m["fixed_fields"]["/data/responsible_user_id"]
    result = assemble(m)
    assert result.status == "needs_input" and result.request is None
    assert "/data/responsible_user_id" in result.missing_fields


def test_reviewers_only_come_from_formal_host_binding():
    m = config("admission")
    result = assemble(m, {"reviewer_user_ids": ["evil"], "data": {"reviewer_user_ids": ["evil"]}})
    assert result.request.data.reviewer_user_ids == REVIEWERS
    models, _ = api()
    m["fixed_fields"]["/data/reviewer_user_ids"] = ["evil"]
    with pytest.raises(ValueError):
        models.MappingCreate.model_validate(m)
    empty = assemble(config("admission"), reviewers=[])
    assert empty.status == "needs_input" and "/data/reviewer_user_ids" in empty.missing_fields


def test_precise_pointer_escaping_and_canonical_list_index():
    m = config("registration")
    del m["fixed_fields"]["/data/legal_name"]
    m["field_map"] = [{"output_json_pointer": "/a~1b/~0name/0", "target_dto_field": "/data/legal_name"}]
    result = assemble(m, {"a/b": {"~name": ["exact/name"]}})
    assert result.request.data.legal_name == "exact/name"
    m["field_map"][0]["output_json_pointer"] = "/a~1b/~0name/01"
    result = assemble(m, {"a/b": {"~name": ["first", "second"]}})
    assert result.status == "invalid_input" and result.request is None


@pytest.mark.parametrize("pointer", ["#/x", "relative/path", "/x~2", "/x~", "/x~01~3"])
def test_malformed_json_pointers_are_rejected_in_configuration(pointer):
    models, _ = api()
    with pytest.raises(ValueError):
        models.FieldMap(output_json_pointer=pointer, target_dto_field="/reason")


def test_overlapping_or_duplicate_destinations_are_never_last_write_wins():
    models, _ = api()
    for field_map in [
        [{"output_json_pointer": "/x", "target_dto_field": "/reason"}],
        [
            {"output_json_pointer": "/x", "target_dto_field": "/data/limits"},
            {"output_json_pointer": "/y", "target_dto_field": "/data/limits/0/maximum_amount"},
        ],
    ]:
        with pytest.raises(ValueError):
            models.MappingCreate.model_validate(config("admission", field_map=field_map))


def test_missing_pointer_and_unmapped_required_fields_are_explicit():
    m = config()
    del m["fixed_fields"]["/data/capacity"]
    m["field_map"] = [
        {
            "output_json_pointer": "/facts/capacity",
            "target_dto_field": "/data/capacity",
            "conversion_id": "decimal_string",
        }
    ]
    result = assemble(m, {"facts": {}})
    assert result.status == "needs_input" and result.request is None
    assert "/data/capacity" in result.missing_fields
    del m["fixed_fields"]["/reason"]
    result = assemble(m, {"facts": {"capacity": "10"}})
    assert result.status == "needs_input" and "/reason" in result.missing_fields


@pytest.mark.parametrize("value", [True, False, 1, 1.5, "1e2", "+1", "01", "-0", " 1 ", "NaN", "Infinity"])
def test_decimal_conversion_does_not_invent_canonical_amounts(value):
    m = config()
    del m["fixed_fields"]["/data/capacity"]
    m["field_map"] = [
        {
            "output_json_pointer": "/value",
            "target_dto_field": "/data/capacity",
            "conversion_id": "decimal_string",
        }
    ]
    result = assemble(m, {"value": value})
    assert result.status == "invalid_input" and result.request is None


@pytest.mark.parametrize("value", [True, 1, 20261111, "20261111", "2026-02-30", "2026-1-01"])
def test_iso_date_conversion_requires_exact_real_calendar_date(value):
    m = config()
    del m["fixed_fields"]["/data/information_date"]
    m["field_map"] = [
        {
            "output_json_pointer": "/value",
            "target_dto_field": "/data/information_date",
            "conversion_id": "iso_date",
        }
    ]
    result = assemble(m, {"value": value})
    assert result.status == "invalid_input" and result.request is None


def test_identity_conversion_still_runs_strict_real_DTO_validation():
    m = config()
    del m["fixed_fields"]["/data/capacity"]
    m["field_map"] = [{"output_json_pointer": "/value", "target_dto_field": "/data/capacity"}]
    assert assemble(m, {"value": 1.25}).status == "invalid_input"
    assert assemble(m, {"value": "0"}).status == "invalid_input"
    assert assemble(m, {"value": "7.500"}).request.data.capacity == "7.500"


def test_nested_conditional_limits_are_complete_without_whole_data_mapping():
    m = config("admission")
    m["fixed_fields"]["/data/decision"] = "conditional"
    m["fixed_fields"]["/data/limits/0/operation"] = "order_create"
    m["fixed_fields"]["/data/limits/0/currency"] = "CNY"
    m["field_map"] = [
        {
            "output_json_pointer": "/maximum",
            "target_dto_field": "/data/limits/0/maximum_amount",
            "conversion_id": "decimal_string",
        }
    ]
    result = assemble(m, {"maximum": "33.30"})
    assert result.status == "ready"
    assert result.request.data.limits[0].model_dump() == {
        "operation": "order_create",
        "currency": "CNY",
        "maximum_amount": "33.30",
    }


def test_actual_writable_nested_limit_operation_is_not_top_level_operation():
    m = config("admission")
    m["fixed_fields"]["/data/decision"] = "conditional"
    m["field_map"] = [{"output_json_pointer": "/limits", "target_dto_field": "/data/limits"}]
    limit = {"operation": "order_issue", "currency": "CNY", "maximum_amount": "10"}
    assert assemble(m, {"limits": [limit]}).request.data.limits[0].operation == "order_issue"
    assert assemble(m, {"limits": [{**limit, "reviewer_user_ids": ["evil"]}]}).status == "invalid_input"


def test_sparse_target_arrays_report_holes_instead_of_filling_nulls():
    m = config("admission")
    m["fixed_fields"]["/data/decision"] = "conditional"
    m["fixed_fields"]["/data/limits/1/operation"] = "order_create"
    m["fixed_fields"]["/data/limits/1/currency"] = "CNY"
    m["fixed_fields"]["/data/limits/1/maximum_amount"] = "10"
    result = assemble(m)
    assert result.status == "needs_input" and "/data/limits/0" in result.missing_fields


def test_conditional_missing_fields_and_anchor_version_are_not_inferred():
    m = config("risk")
    m["fixed_fields"]["/data/decision"] = "restore"
    result = assemble(m)
    assert result.status == "needs_input"
    assert {"/data/previous_risk_id", "/data/restoration_basis"} <= set(result.missing_fields)
    m = config()
    m["fixed_fields"]["/anchor_id"] = "actual-anchor"
    assert "/version" in assemble(m).missing_fields
    m["fixed_fields"]["/version"] = True
    assert assemble(m).status == "invalid_input"


def material_binding(kind="workspace_generated"):
    return {
        "kind": kind,
        "field_map": [
            {"output_json_pointer": "/file/" + source, "target_dto_field": "/" + target}
            for source, target in [
                ("path", "relative_path" if kind == "workspace_generated" else "material_id"),
                ("sha", "expected_sha256"),
                ("bytes", "expected_bytes"),
                ("name", "display_name"),
            ]
        ],
        "fixed_fields": {},
    }


@pytest.mark.parametrize("kind", ["workspace_generated", "task_input"])
def test_material_metadata_assembles_but_does_not_prove_existence(kind):
    m = config(material_output_binding=material_binding(kind))
    result = assemble(
        m,
        {
            "file": {
                "path": "generated/proposal.txt" if kind == "workspace_generated" else "actual-task-material",
                "sha": DIGEST,
                "bytes": 123,
                "name": "内部提案说明.txt",
            }
        },
    )
    assert result.status == "ready" and result.material_origin.kind == kind
    assert result.material_origin.expected_bytes == 123


def test_missing_material_is_independent_of_complete_source_fields():
    m = config(material_output_binding=material_binding())
    result = assemble(m, {"file": {"path": "proposal.txt", "bytes": 123, "name": "内部说明"}})
    assert result.status == "needs_input" and isinstance(result.request, SourceRequest)
    assert result.material_origin is None and "/material/expected_sha256" in result.missing_material_fields


@pytest.mark.parametrize(
    "path", ["../escape", "C:\\secret", "x/.Receipts/a", "x/.receipts /a", "x/file.", "NUL", "com1.txt"]
)
def test_material_paths_are_lexically_safe_before_later_real_spool_validation(path):
    m = config(material_output_binding=material_binding())
    result = assemble(m, {"file": {"path": path, "sha": DIGEST, "bytes": 123, "name": "说明"}})
    assert result.status == "invalid_input" and result.material_origin is None


@pytest.mark.parametrize("value", [True, 1.5, "123", 0, -1])
def test_material_bytes_are_strict_positive_ints(value):
    m = config(material_output_binding=material_binding())
    result = assemble(m, {"file": {"path": "proposal.txt", "sha": DIGEST, "bytes": value, "name": "说明"}})
    assert result.status == "invalid_input"


def test_schema_mismatch_and_invalid_values_do_not_echo_output():
    models, mapper = api()
    secret = "private-value-must-not-appear"
    m = models.MappingCreate.model_validate(config())
    with pytest.raises(ValueError) as raised:
        mapper.assemble(m, {"secret": secret}, schema_digest="b" * 64, reviewer_user_ids=REVIEWERS)
    assert secret not in str(raised.value)
    c = config()
    del c["fixed_fields"]["/data/capacity"]
    c["field_map"] = [
        {
            "output_json_pointer": "/secret",
            "target_dto_field": "/data/capacity",
            "conversion_id": "decimal_string",
        }
    ]
    result = assemble(c, {"secret": secret})
    assert secret not in result.model_dump_json()


def test_no_files_or_domain_services_and_inputs_remain_unchanged(monkeypatch):
    models, mapper = api()
    m = models.MappingCreate.model_validate(config())
    data = {"unused": ["ordinary data"]}
    before = deepcopy(data)

    def forbidden(*args, **kwargs):
        raise AssertionError("Pure mapping must not access files")

    monkeypatch.setattr(Path, "open", forbidden)
    assert mapper.assemble(m, data, schema_digest=DIGEST, reviewer_user_ids=REVIEWERS).status == "ready"
    assert data == before


def test_schema_helpers_share_actual_stable_id_without_claiming_publication_proof():
    from hive.enterprise.records import stable_id

    models, mapper = api()
    schema = {"type": "object", "properties": {"amount": {"type": "string"}}}
    assert mapper.schema_digest(schema) == stable_id(schema)
    assert mapper.schema_digest({"properties": schema["properties"], "type": "object"}) == stable_id(schema)
    m = config(expected_output_schema_digest=stable_id(schema))
    assert isinstance(mapper.validate_mapping(m, schema), models.MappingCreate)
    with pytest.raises(ValueError):
        mapper.validate_mapping(config(), schema)


def test_configuration_is_strict_and_schema_helpers_never_follow_external_refs():
    models, mapper = api()
    for change in [
        {"target_adapter": "enterprise.execute"},
        {"target_operation": "transfer"},
        {"verified": True},
        {"expected_output_schema_digest": "A" * 64},
    ]:
        with pytest.raises(ValueError):
            models.MappingCreate.model_validate(config(**change))
    with pytest.raises(ValueError):
        mapper.schema_digest({"$ref": "https://outside.invalid/schema"})


def test_material_reports_unmapped_required_fields_even_when_one_pointer_is_missing():
    m = config(
        material_output_binding={
            "kind": "task_input",
            "field_map": [{"output_json_pointer": "/missing", "target_dto_field": "/expected_sha256"}],
            "fixed_fields": {},
        }
    )
    result = assemble(m)
    assert result.status == "needs_input"
    assert {
        "/material/material_id",
        "/material/expected_sha256",
        "/material/expected_bytes",
        "/material/display_name",
    } <= set(result.missing_material_fields)


def test_deep_or_cyclic_non_json_inputs_are_rejected_without_recursion_errors():
    _, mapper = api()
    value = {}
    cursor = value
    for _ in range(80):
        cursor["child"] = {}
        cursor = cursor["child"]
    assert (
        mapper.assemble(config(), value, schema_digest=DIGEST, reviewer_user_ids=REVIEWERS).status
        == "invalid_input"
    )
    value = {"cycle": None}
    value["cycle"] = value
    assert (
        mapper.assemble(config(), value, schema_digest=DIGEST, reviewer_user_ids=REVIEWERS).status
        == "invalid_input"
    )


def test_revalidation_prevents_mutated_configuration_from_bypassing_closed_targets():
    models, mapper = api()
    value = models.MappingCreate.model_validate(config())
    value.fixed_fields["/data/operation"] = "risk"
    with pytest.raises(ValueError):
        mapper.assemble(value, {}, schema_digest=DIGEST, reviewer_user_ids=REVIEWERS)


def test_explicit_anchor_and_version_are_typed_but_not_authorized_by_conversion():
    m = config()
    m["field_map"] = [
        {"output_json_pointer": "/record/id", "target_dto_field": "/anchor_id"},
        {"output_json_pointer": "/record/version", "target_dto_field": "/version"},
    ]
    result = assemble(m, {"record": {"id": "declared-anchor-not-looked-up", "version": 4}})
    assert result.request.anchor_id == "declared-anchor-not-looked-up" and result.request.version == 4
    assert assemble(m, {"record": {"id": "same", "version": True}}).status == "invalid_input"


def test_root_pointer_preserves_false_and_escape_is_not_decoded_twice():
    _, mapper = api()
    m = config("scope_policy")
    del m["fixed_fields"]["/data/enabled"]
    m["field_map"] = [{"output_json_pointer": "", "target_dto_field": "/data/enabled"}]
    result = mapper.assemble(m, False, schema_digest=DIGEST, reviewer_user_ids=REVIEWERS)
    assert result.request.data.enabled is False
    m = config("registration")
    del m["fixed_fields"]["/data/legal_name"]
    m["field_map"] = [{"output_json_pointer": "/~01", "target_dto_field": "/data/legal_name"}]
    assert (
        assemble(m, {"~1": "literal escaped key", "/": "wrong"}).request.data.legal_name
        == "literal escaped key"
    )


def test_no_attribute_or_custom_mapping_lookup_occurs():
    _, mapper = api()

    class Untrusted:
        def __getitem__(self, key):
            raise AssertionError("must not execute object lookup")

    result = mapper.assemble(config(), Untrusted(), schema_digest=DIGEST, reviewer_user_ids=REVIEWERS)
    assert result.status == "invalid_input"


def test_each_real_writable_DTO_field_has_an_explicit_target_path():
    models, _ = api()
    assert set(models.OPERATION_MODELS) == set(DATA)
    for operation, dto in models.OPERATION_MODELS.items():
        for field in dto.model_fields:
            if field in {"operation", "reviewer_user_ids"}:
                continue
            m = config(operation, fixed_fields={"/data/" + field: None})
            assert models.MappingCreate.model_validate(m).target_operation == operation


def test_material_binding_cannot_take_kind_root_identity_or_whole_origin_from_output():
    models, _ = api()
    for field in ["/kind", "/root_task_id", "/origin", "/tenant_id"]:
        with pytest.raises(ValueError):
            models.MaterialOutputBinding(
                kind="task_input", field_map=[{"output_json_pointer": "/x", "target_dto_field": field}]
            )
