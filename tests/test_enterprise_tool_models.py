import pytest
from pydantic import TypeAdapter, ValidationError

from hive.enterprise.supplier_governance_contract import OPERATION_SOURCE
from hive.enterprise.tool_models import (
    TOOL_INPUTS,
    TOOL_NAMES,
    DelegationCreate,
    DelegationNarrow,
    MaterialAttach,
    MaterialOrigin,
    ResourceBindings,
    ReviewStatus,
    SourceRequest,
)


def test_closed_tool_names_and_domain_union():
    assert len(TOOL_NAMES) == len(set(TOOL_NAMES)) == 15
    assert not any("approve" in name or "execute" in name for name in TOOL_NAMES)
    schema = SourceRequest.model_json_schema()
    assert set(schema["properties"]["data"]["discriminator"]["mapping"]) == set(OPERATION_SOURCE)
    from jsonschema import Draft202012Validator
    assert tuple(TOOL_INPUTS) == TOOL_NAMES
    for model in TOOL_INPUTS.values():
        Draft202012Validator.check_schema(model.model_json_schema())
        assert model.model_json_schema()["additionalProperties"] is False


@pytest.mark.parametrize("mutation", [
    {"tool_names": ["enterprise.*"]}, {"tool_names": [TOOL_NAMES[0], TOOL_NAMES[0]]},
    {"actor_kind": "human"}, {"tenant_id": "other"}, {"allow_descendants": 1},
    {"supplier_operations": ["pay"]}, {"supplier_operations": ["risk", "risk"]},
    {"resource_bindings": {"supplier_ids": ["*"]}}, {"resource_bindings": {"source_ids": ["x", "x"]}},
    {"tool_names": ["enterprise.review.submit"]},
])
def test_delegation_rejects_authority_injection(mutation):
    with pytest.raises(ValidationError):
        DelegationCreate.model_validate({"root_task_id": "root", "reason": "实际范围", "idempotency_key": "one",
                                         **mutation})


def test_empty_sets_never_mean_wildcard_and_scope_needs_unit():
    assert ResourceBindings().model_dump() == {key: [] for key in ResourceBindings.model_fields}
    with pytest.raises(ValidationError):
        ResourceBindings(unit_root_operations=["category_define"])


@pytest.mark.parametrize("value", [True, "4", 0, -1])
def test_material_version_is_strict(value):
    with pytest.raises(ValidationError):
        MaterialAttach.model_validate({"intent_id": "i", "source_id": "s", "source_version": value,
            "origin": {"kind": "task_input", "material_id": "m", "expected_sha256": "a"*64,
                       "expected_bytes": 12, "display_name": "真实资料.txt"}})


@pytest.mark.parametrize("path", ["../x", "C:\\secret.txt", "/root/x", "a/.receipts/x", "a//b", "./a",
                                  "a/.Receipts/x", "a/.receipts /x", "a./b"])
def test_material_path_rejects_lexical_escape(path):
    with pytest.raises(ValidationError):
        TypeAdapter(MaterialOrigin).validate_python({"kind": "workspace_generated", "relative_path": path,
            "expected_sha256": "a"*64, "expected_bytes": 1, "display_name": "真实资料.txt"})


def test_request_cannot_supply_domain_key_or_raw_payload():
    data = {"operation": "category_define", "organization_unit_id": "unit", "code": "c", "label": "l",
            "rule_version": "v1"}
    assert SourceRequest(data=data, reason="核验").data.operation == "category_define"
    for change in ({"extra_values": {}}, {"idempotency_key": "raw"}, {"actor_id": "owner"}, {"version": True}):
        with pytest.raises(ValidationError):
            SourceRequest.model_validate({"data": data, "reason": "核验", **change})


def test_narrow_contract_is_strict():
    with pytest.raises(ValidationError):
        DelegationNarrow(version=True, tool_names=[], supplier_operations=[], resource_bindings={},
                         allow_descendants=False, expires_at=None, reason="实际收窄")


def test_model_intent_names_have_contract_limit_not_persistent_doc_id_limit():
    assert ReviewStatus(intent_id="a"*100).intent_id == "a"*100
    with pytest.raises(ValidationError):
        ReviewStatus(intent_id="a"*101)
