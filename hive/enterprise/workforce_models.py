"""Strict local workforce privacy commands; no medical or attendance conclusions.

Time fields retain their submitted text for command fingerprints. Comparisons
use explicit UTC instants, while business dates and IANA zones stay separate.
"""

import re
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Annotated, Literal
from zoneinfo import ZoneInfo

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from hive.enterprise.work_item_models import Identifier

PositiveVersion = Annotated[int, Field(strict=True, ge=1)]
Instant = Annotated[str, Field(strict=True, min_length=20, max_length=40)]
BusinessDate = Annotated[str, Field(strict=True, min_length=10, max_length=10)]
Zone = Annotated[str, Field(strict=True, min_length=1, max_length=100)]


def instant_utc(value: str) -> str:
    """Validate an unambiguous ISO instant and return its canonical UTC form."""
    if not isinstance(value, str) or not re.fullmatch(
        r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}"
        r"(?:\.[0-9]{1,6})?(?:Z|[+-][0-9]{2}:[0-9]{2})",
        value,
    ):
        raise ValueError("时间须含秒及明确偏移，不接受模糊的本地时间。")
    try:
        instant = datetime.fromisoformat(value)
        if instant.utcoffset() is None:
            raise ValueError("时间须含明确时区偏移。")
        return instant.astimezone(UTC).isoformat()
    except (ValueError, OverflowError) as error:
        raise ValueError("时间不是有效的带偏移 ISO 时刻。") from error


def _date(value: str) -> date:
    if not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value):
        raise ValueError("业务日期须为 YYYY-MM-DD。")
    try:
        return date.fromisoformat(value)
    except ValueError as error:
        raise ValueError("业务日期无效。") from error


def _zone(value: str) -> str:
    try:
        ZoneInfo(value)
    except (KeyError, ValueError) as error:
        raise ValueError("请使用有效 IANA 时区。") from error
    return value


def _instant(value: str) -> str:
    instant_utc(value)
    return value


def _after(start: str, end: str) -> bool:
    return datetime.fromisoformat(instant_utc(end)) > datetime.fromisoformat(instant_utc(start))


class Contract(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)


class Command(Contract):
    version: Annotated[int, Field(strict=True, ge=0)]
    idempotency_key: Identifier


class EmployeeCreate(Command):
    employee_code: Annotated[str, Field(strict=True, min_length=1, max_length=64)]
    display_name: Annotated[str, Field(strict=True, min_length=1, max_length=100)]
    unit_id: Identifier

    @field_validator("employee_code", "display_name")
    @classmethod
    def nonblank(cls, value):
        if not value.strip():
            raise ValueError("员工编号和显示名称不能为空。")
        return value.strip()


class BindingPropose(Command):
    account_id: Identifier
    start_date: BusinessDate
    end_date: BusinessDate | None = None
    timezone: Zone

    @field_validator("start_date", "end_date")
    @classmethod
    def business_date(cls, value):
        if value is not None:
            _date(value)
        return value

    @field_validator("timezone")
    @classmethod
    def zone(cls, value):
        return _zone(value)

    @model_validator(mode="after")
    def ordered_dates(self):
        if self.end_date is not None and _date(self.end_date) < _date(self.start_date):
            raise ValueError("绑定结束日期不能早于开始日期。")
        return self


class BindingConfirm(Command):
    pass


class EvidenceRecordCreate(Command):
    employee_id: Identifier
    binding_id: Identifier
    employee_version: PositiveVersion
    binding_version: PositiveVersion
    title: Annotated[str, Field(min_length=1, max_length=160)]
    description: Annotated[str, Field(max_length=2000)] = ""


class EvidenceGrantCreate(Command):
    employee_id: Identifier
    binding_id: Identifier
    record_id: Identifier
    material_id: Identifier
    source_version: PositiveVersion
    material_version: PositiveVersion
    purpose: Literal["workforce.evidence.verify"]
    rule_version: Identifier
    verifier_user_id: Identifier
    starts_at: Instant
    expires_at: Instant

    @field_validator("starts_at", "expires_at")
    @classmethod
    def instant(cls, value):
        return _instant(value)

    @model_validator(mode="after")
    def ordered_instants(self):
        if not _after(self.starts_at, self.expires_at):
            raise ValueError("核验授权到期时刻须晚于开始时刻。")
        return self


class GrantRevoke(Command):
    pass


class VerificationCreate(Command):
    result: Literal["checked", "insufficient"]
    rule_version: Identifier


class SummaryCreate(Command):
    employee_id: Identifier
    binding_id: Identifier
    grant_id: Identifier
    receipt_id: Identifier
    start_at: Instant
    end_at: Instant
    timezone: Zone
    unit: Literal["hours", "days"]
    quantity: Annotated[str, Field(strict=True, min_length=1, max_length=80)]
    rule_version: Identifier
    approver_user_ids: list[Identifier] = Field(min_length=1, max_length=20)
    availability_user_ids: list[Identifier] = Field(default_factory=list, max_length=100)
    release_expires_at: Instant

    @field_validator("start_at", "end_at", "release_expires_at")
    @classmethod
    def instant(cls, value):
        return _instant(value)

    @field_validator("timezone")
    @classmethod
    def zone(cls, value):
        return _zone(value)

    @field_validator("quantity")
    @classmethod
    def positive_decimal(cls, value):
        if not re.fullmatch(r"(?:0|[1-9][0-9]*)(?:\.[0-9]+)?", value) or Decimal(value) <= 0:
            raise ValueError("数量须为正的普通十进制字符串，不接受指数、符号或前导零。")
        return value

    @field_validator("approver_user_ids", "availability_user_ids")
    @classmethod
    def distinct_people(cls, value):
        if len(value) != len(set(value)):
            raise ValueError("明确接收人不能重复。")
        return value

    @model_validator(mode="after")
    def ordered_instants(self):
        if not _after(self.start_at, self.end_at):
            raise ValueError("申请结束时刻须晚于开始时刻。")
        return self


class SummarySubmit(Command):
    definition_id: Identifier


class SummaryAction(Command):
    process_version: PositiveVersion
    action: Literal["approve", "reject", "transfer"]
    comment: Annotated[str, Field(strict=True, min_length=1, max_length=500)]
    target_user_id: Identifier | None = None

    @field_validator("comment")
    @classmethod
    def nonblank_comment(cls, value):
        if not value.strip():
            raise ValueError("人工审批须填写非空说明。")
        return value

    @model_validator(mode="after")
    def transfer_target(self):
        if (self.action == "transfer") != (self.target_user_id is not None):
            raise ValueError("仅转交动作须明确目标成员。")
        return self


class AvailabilityGrantRevoke(Command):
    pass
