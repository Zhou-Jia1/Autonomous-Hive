"""Explicit decimal and version contracts for approved procurement operations."""
from datetime import date
from typing import Annotated, Literal

from pydantic import Field, field_validator, model_validator

from hive.enterprise.decimal_values import decimal_value
from hive.enterprise.records import Contract

Identifier = Annotated[str, Field(strict=True, min_length=1, max_length=100)]
Version = Annotated[int, Field(strict=True, ge=1)]
Key = Annotated[str, Field(strict=True, min_length=1, max_length=160)]
Text = Annotated[str, Field(strict=True, min_length=1, max_length=2000)]
DecimalText = Annotated[str, Field(strict=True, min_length=1, max_length=80)]
Currency = Literal["CNY", "USD", "EUR", "HKD", "JPY"]


class Operation(Contract):
    idempotency_key: Key

    @field_validator("idempotency_key", "reason", "evidence", "unit", "source_system", "source_reference", check_fields=False)
    @classmethod
    def meaningful(cls, value):
        if not value.strip():
            raise ValueError("字段不能为空白。")
        return value


class CreateReturn(Operation):
    purchase_id: Identifier
    version: Version
    posting_id: Identifier
    quantity: DecimalText
    unit: Annotated[str, Field(strict=True, min_length=1, max_length=100)]
    responsible_user_id: Identifier
    reason: Text

    @field_validator("quantity")
    @classmethod
    def positive(cls, value):
        if decimal_value(value) <= 0:
            raise ValueError("退货数量须为正数。")
        return value


class ConfirmReturn(Operation):
    version: Version
    purchase_version: Version
    material_id: Identifier
    returned_date: str
    evidence: Text

    @field_validator("returned_date")
    @classmethod
    def valid_date(cls, value):
        if len(value) != 10:
            raise ValueError("实际退货日期须为YYYY-MM-DD。")
        date.fromisoformat(value)
        return value


class CreateChange(Operation):
    purchase_id: Identifier
    version: Version
    expected_change_id: Identifier | None = None
    quantity: DecimalText
    budget: DecimalText
    currency: Currency
    unit: Annotated[str, Field(strict=True, min_length=1, max_length=100)]
    delivery_date: str | None = None
    change_type: Literal["amend", "terminate"] = "amend"
    reason: Text

    @model_validator(mode="after")
    def amounts(self):
        for value in (self.quantity, self.budget):
            if decimal_value(value) < 0:
                raise ValueError("数量和预算须为非负十进制字符串。")
        if decimal_value(self.budget).as_tuple().exponent < -(0 if self.currency == "JPY" else 2):
            raise ValueError("预算超出币种允许小数位。")
        if self.delivery_date is not None:
            if len(self.delivery_date) != 10:
                raise ValueError("交期须为YYYY-MM-DD。")
            date.fromisoformat(self.delivery_date)
        return self


class ApplyChange(Operation):
    version: Version
    purchase_version: Version


class CreateCostAdjustment(Operation):
    purchase_id: Identifier
    version: Version
    return_id: Identifier
    cost_entry_id: Identifier
    amount: DecimalText
    currency: Currency
    source_system: Annotated[str, Field(strict=True, min_length=1, max_length=100)]
    source_reference: Annotated[str, Field(strict=True, min_length=1, max_length=300)]
    reason: Text

    @model_validator(mode="after")
    def amount_valid(self):
        amount = decimal_value(self.amount)
        if amount <= 0 or amount.as_tuple().exponent < -(0 if self.currency == "JPY" else 2):
            raise ValueError("调整金额须为符合币种精度的正数。")
        return self


class ApplyCostAdjustment(Operation):
    version: Version
    project_version: Version
    purchase_version: Version
    material_id: Identifier
    evidence: Text


class ReverseCostAdjustment(Operation):
    version: Version
    purchase_version: Version
    reason: Text
