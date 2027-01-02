"""Exact, human-control contracts for the internal work centre."""
from datetime import datetime
from typing import Annotated, Literal
from zoneinfo import ZoneInfo

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

Identifier = Annotated[str, Field(strict=True, min_length=1, max_length=160, pattern=r"^\S+$")]
Source = Literal["process", "fulfillment", "reconciliation", "task"]


class Contract(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class Versioned(Contract):
    version: Annotated[int, Field(strict=True, ge=1)]
    idempotency_key: Identifier


class NotificationRead(Versioned):
    pass


class WorkSchedule(Versioned):
    source_version: Annotated[int, Field(strict=True, ge=1)]
    due_at: str | None
    timezone: str = "Asia/Shanghai"
    remind_before_minutes: Annotated[int, Field(strict=True, ge=0, le=525600)] = 60
    repeat_minutes: Annotated[int, Field(strict=True, ge=15, le=525600)] = 1440
    escalate_after_minutes: Annotated[int, Field(strict=True, ge=0, le=525600)] | None = None
    escalate_user_ids: list[Identifier] = Field(default_factory=list, max_length=100)
    reason: Annotated[str, Field(min_length=1, max_length=2000)]

    @field_validator("timezone")
    @classmethod
    def zone(cls, value):
        try:
            ZoneInfo(value)
        except (KeyError, ValueError) as error:
            raise ValueError("期限时区无效。") from error
        return value

    @field_validator("reason")
    @classmethod
    def reason_text(cls, value):
        if not value.strip():
            raise ValueError("期限设置须填写原因。")
        return value

    @model_validator(mode="after")
    def time(self):
        if self.due_at is not None:
            value = datetime.fromisoformat(self.due_at)
            if value.tzinfo is None or value.utcoffset() is None:
                raise ValueError("截止时间须含明确时区。")
        if len(set(self.escalate_user_ids)) != len(self.escalate_user_ids):
            raise ValueError("升级接收人不能重复。")
        if bool(self.escalate_user_ids) != (self.escalate_after_minutes is not None):
            raise ValueError("升级阈值与明确接收人须同时设置或同时关闭。")
        if self.escalate_user_ids and self.due_at is None:
            raise ValueError("启用超时升级须明确本站截止时间。")
        return self
