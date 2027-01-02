"""Explicit local reconciliation commands; no bank or accounting write is implied."""

from datetime import date
from typing import Annotated, Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import Field, field_validator

from hive.enterprise.records import Contract
from hive.enterprise.revenue_models import Identifier, Version

Key = Annotated[str, Field(strict=True, min_length=1, max_length=160)]
Evidence = Annotated[str, Field(strict=True, min_length=1, max_length=20000)]


class Scan(Contract):
    record_id: Identifier
    as_of: Annotated[str, Field(strict=True, pattern=r"^\d{4}-\d{2}-\d{2}$")]
    timezone: Annotated[str, Field(strict=True, min_length=1, max_length=100)]
    idempotency_key: Key

    @field_validator("idempotency_key")
    @classmethod
    def nonblank(cls, value):
        if not value.strip():
            raise ValueError("幂等键不能为空白。")
        return value

    @field_validator("as_of")
    @classmethod
    def valid_date(cls, value):
        date.fromisoformat(value)
        return value

    @field_validator("timezone")
    @classmethod
    def valid_zone(cls, value):
        try:
            ZoneInfo(value)
        except (ZoneInfoNotFoundError, ValueError) as error:
            raise ValueError("须明确有效IANA时区。") from error
        return value


class CaseAction(Contract):
    version: Version
    idempotency_key: Key
    action: Literal["start", "comment", "assign", "resolve", "reopen"]
    evidence: Evidence
    assignee_id: Identifier | None = None
    disposition: Literal["corrected", "documented_not_duplicate"] | None = None

    @field_validator("idempotency_key", "evidence", "assignee_id")
    @classmethod
    def nonblank(cls, value):
        if value is not None and not value.strip():
            raise ValueError("字段不能为空白。")
        return value
