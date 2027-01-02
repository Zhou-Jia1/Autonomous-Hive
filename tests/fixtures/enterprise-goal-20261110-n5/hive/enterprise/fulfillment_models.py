"""Strict human and optional AI fulfillment commands."""

import re
from datetime import date
from typing import Annotated, Literal
from zoneinfo import ZoneInfo

from pydantic import Field, field_validator, model_validator

from hive.enterprise.records import Contract

Identifier = Annotated[str, Field(strict=True, min_length=1, max_length=100, pattern=r"\S")]
Version = Annotated[int, Field(strict=True, ge=1)]


class Command(Contract):
    version: Version
    command_id: Annotated[str, Field(strict=True, min_length=1, max_length=160)]

    @field_validator("command_id", mode="after")
    @classmethod
    def nonblank(cls, value):
        if isinstance(value, str) and not value.strip():
            raise ValueError("字段不能为空白。")
        return value


class FulfillmentAI(Contract):
    grant_id: Identifier
    provider_id: Identifier
    task_goal: Annotated[str, Field(strict=True, min_length=1, max_length=30000)]

    @field_validator("*")
    @classmethod
    def nonblank(cls, value):
        if not value.strip():
            raise ValueError("AI配置不能为空白。")
        return value


class FulfillmentCreate(Command):
    title: Annotated[str, Field(strict=True, min_length=1, max_length=200)]
    due_date: Annotated[str, Field(strict=True, min_length=10, max_length=10)]
    timezone: Annotated[str, Field(strict=True, max_length=100)] = "Asia/Shanghai"
    assignee_id: Identifier
    milestone_ids: list[Identifier] = Field(min_length=1, max_length=200)
    ai: FulfillmentAI | None = None

    @field_validator("title")
    @classmethod
    def nonblank_title(cls, value):
        if not value.strip():
            raise ValueError("履约标题不能为空白。")
        return value

    @field_validator("due_date")
    @classmethod
    def valid_date(cls, value):
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
            raise ValueError("截止日期须为YYYY-MM-DD。")
        day = date.fromisoformat(value)
        if day.year >= 9999:
            raise ValueError("截止日期超出支持范围。")
        return value

    @field_validator("timezone")
    @classmethod
    def valid_timezone(cls, value):
        try:
            ZoneInfo(value)
        except (KeyError, ValueError) as error:
            raise ValueError("时区须为有效IANA时区。") from error
        return value

    @field_validator("milestone_ids")
    @classmethod
    def distinct(cls, value):
        if len(value) != len(set(value)):
            raise ValueError("交付里程碑不能重复。")
        return value


class FulfillmentAction(Command):
    action: Literal["start", "submit", "transfer", "cancel", "resume"]
    comment: Annotated[str, Field(strict=True, max_length=4000)] = ""
    target_user_id: Identifier | None = None
    generation: Version | None = None

    @model_validator(mode="after")
    def fields_for_action(self):
        if self.action in {"transfer", "cancel", "resume"} and not self.comment.strip():
            raise ValueError("转交、取消和恢复须填写明确原因。")
        if (self.action == "transfer") != (self.target_user_id is not None):
            raise ValueError("仅转交动作须指定目标成员。")
        if (self.action == "resume") != (self.generation is not None):
            raise ValueError("仅恢复动作须指定当前代际。")
        return self


class ReminderAck(Command):
    pass
