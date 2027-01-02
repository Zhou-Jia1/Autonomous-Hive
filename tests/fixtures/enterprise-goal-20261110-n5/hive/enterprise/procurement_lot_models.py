"""Strict public commands for allocation-aware local orders and actual receipts."""
from datetime import date
from typing import Any

from pydantic import Field, field_validator, model_validator

from hive.enterprise.decimal_values import decimal_value
from hive.enterprise.records import Contract


def meaningful(value):
    if not isinstance(value, str) or not value.strip():
        raise ValueError('必须填写明确内容。')
    return value.strip()


class OrderLine(Contract):
    allocation_id: str = Field(min_length=1, max_length=100)
    quote_id: str = Field(min_length=1, max_length=100)


class CreateLotOrder(Contract):
    version: int = Field(ge=1, strict=True)
    lot_id: str = Field(min_length=1, max_length=100)
    lines: list[OrderLine] = Field(min_length=1, max_length=100)
    selection_reason: str = Field(min_length=1, max_length=10000)
    single_source_reason: str = Field(default='', max_length=10000)
    previous_issue_id: str | None = Field(default=None, min_length=1, max_length=100)
    idempotency_key: str = Field(min_length=1, max_length=160)

    @field_validator('selection_reason')
    @classmethod
    def actual_reason(cls, value):
        return meaningful(value)

    @model_validator(mode='after')
    def unique_allocations(self):
        if len({line.allocation_id for line in self.lines}) != len(self.lines):
            raise ValueError('同一订单不能重复选择同一份需求分配。')
        return self


class IssueLotOrder(Contract):
    version: int = Field(ge=1, strict=True)
    origin_versions: dict[str, int]
    order_number: str = Field(min_length=1, max_length=200)
    issue_date: str
    material_id: str = Field(min_length=1, max_length=100)
    idempotency_key: str = Field(min_length=1, max_length=160)

    @field_validator('order_number')
    @classmethod
    def actual_number(cls, value):
        return meaningful(value)

    @field_validator('issue_date')
    @classmethod
    def actual_date(cls, value):
        if date.fromisoformat(value).isoformat() != value:
            raise ValueError('日期须为YYYY-MM-DD。')
        return value

    @field_validator('origin_versions', mode='before')
    @classmethod
    def versions(cls, value):
        if not isinstance(value, dict) or not value or any(not isinstance(key, str) or not key or type(version) is not int or version < 1 for key, version in value.items()):
            raise ValueError('须指定全部原需求的当前版本。')
        return value


class ReceiptLine(Contract):
    order_line_id: str = Field(min_length=1, max_length=100)
    accepted_quantity: str = Field(min_length=1, max_length=80)
    rejected_quantity: str = Field(default='0', min_length=1, max_length=80)
    received_date: str
    evidence: str = Field(min_length=1, max_length=10000)
    extra_values: dict[str, Any] = Field(default_factory=dict)

    @field_validator('accepted_quantity', 'rejected_quantity')
    @classmethod
    def positive_or_zero(cls, value):
        if decimal_value(value) < 0:
            raise ValueError('合格与拒收数量须为非负精确十进制。')
        return value

    @field_validator('received_date')
    @classmethod
    def actual_date(cls, value):
        if date.fromisoformat(value).isoformat() != value:
            raise ValueError('验收日期须为YYYY-MM-DD。')
        return value

    @field_validator('evidence')
    @classmethod
    def actual_evidence(cls, value):
        return meaningful(value)

    @model_validator(mode='after')
    def nonempty_receipt(self):
        if decimal_value(self.accepted_quantity) == decimal_value(self.rejected_quantity) == 0:
            raise ValueError('实际验收不能合格和拒收都为零。')
        reserved = {'request_id', 'accepted_quantity', 'rejected_quantity', 'received_date', 'evidence'}
        if reserved & set(self.extra_values):
            raise ValueError('附加字段不能改写已固定的原采购和验收数量。')
        return self


class PrepareReceiptBatch(Contract):
    version: int = Field(ge=1, strict=True)
    order_id: str = Field(min_length=1, max_length=100)
    origin_versions: dict[str, int]
    lines: list[ReceiptLine] = Field(min_length=1, max_length=100)
    idempotency_key: str = Field(min_length=1, max_length=160)

    @field_validator('origin_versions', mode='before')
    @classmethod
    def actual_versions(cls, value):
        return IssueLotOrder.versions(value)

    @model_validator(mode='after')
    def unique_lines(self):
        if len({line.order_line_id for line in self.lines}) != len(self.lines):
            raise ValueError('同一批次不能重复登记同一订单行。')
        if not self.origin_versions or any(type(v) is not int or v < 1 for v in self.origin_versions.values()):
            raise ValueError('须指定全部原需求的当前版本。')
        return self


class PostReceiptBatch(Contract):
    version: int = Field(ge=1, strict=True)
    receipt_versions: dict[str, int]
    idempotency_key: str = Field(min_length=1, max_length=160)

    @field_validator('receipt_versions', mode='before')
    @classmethod
    def actual_versions(cls, value):
        if not isinstance(value, dict) or not value or any(not isinstance(k, str) or not k or type(v) is not int or v < 1 for k, v in value.items()):
            raise ValueError('须指定全部原验收当前版本。')
        return value
