"""Explicit approved-source project funding and cost commands."""
from typing import Annotated

from pydantic import Field, field_validator

from hive.enterprise.records import Contract

Identifier = Annotated[str, Field(strict=True, min_length=1, max_length=100)]
Version = Annotated[int, Field(strict=True, ge=1)]


class Command(Contract):
    version: Version
    idempotency_key: Annotated[str, Field(strict=True, min_length=1, max_length=160)]

    @field_validator("*", mode="after")
    @classmethod
    def nonblank(cls, value):
        if isinstance(value, str) and not value.strip():
            raise ValueError("字段不能为空白。")
        return value


class ActivateBaseline(Command):
    project_version: Version
    budget_version: Version
    previous_baseline_id: Identifier | None = None
    absorb_purchase_ids: list[Identifier] = Field(default_factory=list, max_length=200)

    @field_validator("absorb_purchase_ids")
    @classmethod
    def distinct(cls, value):
        if len(value) != len(set(value)):
            raise ValueError("采购占用不能重复选择。")
        return value


class PostCost(Command):
    source_version: Version
    baseline_id: Identifier
    material_id: Identifier
    evidence: Annotated[str, Field(strict=True, min_length=1, max_length=20000)]
    source_system: Annotated[str, Field(strict=True, min_length=1, max_length=100)]
    source_reference: Annotated[str, Field(strict=True, min_length=1, max_length=200)]
    purchase_receipt_id: Identifier | None = None


class ReverseCost(Command):
    reason: Annotated[str, Field(strict=True, min_length=1, max_length=2000)]
