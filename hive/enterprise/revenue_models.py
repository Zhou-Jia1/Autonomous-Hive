"""Strict, explicit local revenue commands; monetary input never uses floats."""

import re
from datetime import date
from decimal import Decimal
from typing import Annotated, Literal

from pydantic import Field, field_validator

from hive.enterprise.records import Contract

Currency = Literal["CNY", "USD", "EUR", "HKD", "JPY"]
Identifier = Annotated[str, Field(strict=True, min_length=1, max_length=100)]
Version = Annotated[int, Field(strict=True, ge=1)]
EntryType = Literal["acceptance", "recognition", "receipt", "match"]


class Command(Contract):
    version: Version
    idempotency_key: Annotated[str, Field(strict=True, min_length=1, max_length=160)]

    @field_validator("*", mode="after")
    @classmethod
    def nonblank(cls, value, info):
        if isinstance(value, str) and not value.strip():
            raise ValueError("字段不能为空白。")
        if info.field_name.endswith("_date"):
            if not isinstance(value, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
                raise ValueError("日期须为有效YYYY-MM-DD。")
            date.fromisoformat(value)
        return value


class AcceptDelivery(Command):
    contract_id: Identifier
    contract_version: Version
    obligation_id: Identifier
    obligation_version: Version
    project_id: Identifier
    project_version: Version
    customer_id: Identifier
    customer_version: Version
    material_id: Identifier
    accepted_date: Annotated[str, Field(strict=True, max_length=10)]
    confirmed_by: Annotated[str, Field(strict=True, min_length=1, max_length=200)]
    evidence: Annotated[str, Field(strict=True, min_length=1, max_length=20000)]


class Recognize(Command):
    acceptance_id: Identifier
    recognized_date: Annotated[str, Field(strict=True, max_length=10)]
    evidence: Annotated[str, Field(strict=True, min_length=1, max_length=20000)]


class RecordCollection(Command):
    recognition_id: Identifier
    source_system: Annotated[str, Field(strict=True, min_length=1, max_length=100)]
    source_reference: Annotated[str, Field(strict=True, min_length=1, max_length=200)]
    customer_id: Identifier
    amount: Annotated[str, Field(strict=True, min_length=1, max_length=80)]
    currency: Currency
    received_date: Annotated[str, Field(strict=True, max_length=10)]
    evidence: Annotated[str, Field(strict=True, min_length=1, max_length=20000)]
    replaces_receipt_id: Identifier | None = None

    @field_validator("amount")
    @classmethod
    def decimal_amount(cls, value):
        strict_amount(value)
        return value


class Reconcile(Command):
    pass


class Reverse(Command):
    reason: Annotated[str, Field(strict=True, min_length=1, max_length=2000)]


def strict_amount(value, currency=None):
    if (not isinstance(value, str) or len(value) > 80
            or not re.fullmatch(r"(?:0|[1-9][0-9]*)(?:\.[0-9]+)?", value)):
        raise ValueError("金额须为不含符号或指数的严格十进制字符串。")
    amount = Decimal(value)
    if not amount.is_finite() or amount <= 0:
        raise ValueError("金额须为有限正数。")
    scale = 0 if currency == "JPY" else 2
    if currency is not None and amount.as_tuple().exponent < -scale:
        raise ValueError(f"金额在{currency}下最多允许{scale}位小数。")
    return amount
