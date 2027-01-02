"""Server-generated immutable issue scope authority, independent of today's gate."""

from typing import Annotated, Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StrictInt,
    StringConstraints,
    ValidationError,
    model_validator,
)

from hive.enterprise.supplier_governance_contract import ORDER_BASIS_PROTOCOL
from hive.store import ConflictError

BasisID = Annotated[str, StringConstraints(min_length=1, max_length=160, pattern=r"^\S+$")]


class BasisContract(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class SupplierOriginBasis(BasisContract):
    purchase_id: BasisID
    mapping_id: BasisID | None
    scope_key: BasisID | None
    policy_id: BasisID | None
    admission_id: BasisID | None

    @model_validator(mode="after")
    def complete_authority(self):
        values = (self.mapping_id, self.scope_key, self.policy_id, self.admission_id)
        if any(value is None for value in values) and not all(value is None for value in values):
            raise ValueError("Original scope authority must be complete or explicitly unassigned")
        return self


class SupplierScopeBasis(BasisContract):
    scope_key: BasisID
    policy_id: BasisID
    admission_id: BasisID


class SupplierIssueBasis(BasisContract):
    format_version: StrictInt
    protocol: Literal[ORDER_BASIS_PROTOCOL]
    supplier_id: BasisID
    scopes: list[SupplierScopeBasis] = Field(max_length=1000)
    origin_mappings: list[SupplierOriginBasis] = Field(min_length=1, max_length=1000)

    @model_validator(mode="after")
    def exact_scope_closure(self):
        if self.format_version != 1:
            raise ValueError("Unsupported supplier issue authority version")
        if len({row.purchase_id for row in self.origin_mappings}) != len(self.origin_mappings):
            raise ValueError("Each original demand must occur once")
        if len({row.scope_key for row in self.scopes}) != len(self.scopes):
            raise ValueError("Each governed scope must occur once")
        declared = {(row.scope_key, row.policy_id, row.admission_id) for row in self.scopes}
        actual = {
            (row.scope_key, row.policy_id, row.admission_id)
            for row in self.origin_mappings
            if row.mapping_id is not None
        }
        if declared != actual:
            raise ValueError("Scope heads must exactly cover the original demand authority")
        return self


def checked_issue_basis(value, supplier_id, purchase_ids):
    """Validate stored authority; identifiers cannot be trimmed or inferred."""
    try:
        basis = SupplierIssueBasis.model_validate(value)
    except (ValidationError, TypeError, ValueError) as error:
        raise ConflictError("订单原治理范围协议不完整或逐行依据不一致。") from error
    if basis.supplier_id != supplier_id or {row.purchase_id for row in basis.origin_mappings} != set(
        purchase_ids
    ):
        raise ConflictError("订单治理范围须完整对应实际供应商与全部原需求。")
    return basis.model_dump()


def gate_origin_mappings(purchase_ids, scopes):
    """Read-only gate explanation. Blocked rows are never issue authority."""
    rows = {
        identifier: {
            "purchase_id": identifier,
            "mapping_id": None,
            "scope_key": None,
            "policy_id": None,
            "admission_id": None,
        }
        for identifier in purchase_ids
    }
    seen = set()
    for scope in scopes:
        for mapping in scope["origin_mappings"]:
            identifier = mapping["purchase_id"]
            if identifier not in rows or identifier in seen:
                raise ConflictError("新增承诺的实际原需求治理映射不唯一。")
            seen.add(identifier)
            rows[identifier] = {
                "purchase_id": identifier,
                "mapping_id": mapping["mapping_id"],
                "scope_key": scope["scope_key"],
                "policy_id": scope["policy_id"],
                "admission_id": scope.get("admission_id"),
            }
    return [rows[identifier] for identifier in sorted(rows)]


def issue_basis(supplier_id, purchase_ids, scopes):
    value = {
        "format_version": 1,
        "protocol": ORDER_BASIS_PROTOCOL,
        "supplier_id": supplier_id,
        "scopes": [
            {key: scope[key] for key in ("scope_key", "policy_id", "admission_id")}
            for scope in sorted(scopes, key=lambda row: row["scope_key"])
        ],
        "origin_mappings": gate_origin_mappings(purchase_ids, scopes),
    }
    return checked_issue_basis(value, supplier_id, purchase_ids)
