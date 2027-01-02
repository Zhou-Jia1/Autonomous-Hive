"""Strict personal work-centre query and mutation contracts."""

import re
from datetime import UTC, datetime
from typing import Annotated, Literal
from zoneinfo import ZoneInfo

from pydantic import Field, field_validator, model_validator

from hive.enterprise.work_item_models import Contract, Identifier, Source


def utc_instant(value: str) -> str:
    if not re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d{1,6})?(?:Z|[+-]\d\d:\d\d)", value):
        raise ValueError("期限须为含明确偏移的 ISO 时间，不接受本地模糊时间。")
    instant = datetime.fromisoformat(value)
    if instant.utcoffset() is None:
        raise ValueError("期限须含明确时区。")
    return instant.astimezone(UTC).isoformat()


class WorkQuery(Contract):
    sources: list[Source] = Field(default_factory=list, max_length=4)
    state: Literal["open", "closed", "all"] = "open"
    responsible_user_ids: list[Identifier] = Field(default_factory=list, max_length=100)
    due_from: str | None = None
    due_before: str | None = None
    due_field: Literal["station_due", "source_due"] = "station_due"
    undated: Literal["include", "exclude", "only"] = "include"
    sort: Literal["station_due", "source_due", "personal_priority"] = "station_due"
    timezone: str = "Asia/Shanghai"

    @field_validator("due_from", "due_before")
    @classmethod
    def instant(cls, value):
        if value is not None:
            utc_instant(value)
        # Preserve the request's exact textual offset for idempotency fingerprints.
        return value

    @field_validator("timezone")
    @classmethod
    def zone(cls, value):
        try:
            ZoneInfo(value)
        except (KeyError, ValueError) as error:
            raise ValueError("请使用有效 IANA 时区。") from error
        return value

    @model_validator(mode="after")
    def consistent(self):
        if len(set(self.sources)) != len(self.sources) or len(set(self.responsible_user_ids)) != len(
            self.responsible_user_ids
        ):
            raise ValueError("筛选条件不能重复。")
        if self.due_from and self.due_before and utc_instant(self.due_from) >= utc_instant(self.due_before):
            raise ValueError("期限起点须早于终点。")
        if self.undated == "only" and (self.due_from or self.due_before):
            raise ValueError("仅无期限不能同时指定期限区间。")
        return self


class PrivateVersioned(Contract):
    version: Annotated[int, Field(strict=True, ge=0)]
    idempotency_key: Identifier


class ViewCreate(PrivateVersioned):
    name: Annotated[str, Field(min_length=1, max_length=100)]
    query: WorkQuery = Field(default_factory=WorkQuery)

    @field_validator("name")
    @classmethod
    def named(cls, value):
        if not value.strip() or value != value.strip():
            raise ValueError("视图名称须为非空且首尾无空格。")
        return value


class ViewEdit(PrivateVersioned):
    name: Annotated[str, Field(min_length=1, max_length=100)] | None = None
    query: WorkQuery | None = None

    @field_validator("name")
    @classmethod
    def named(cls, value):
        return ViewCreate.named(value) if value is not None else value

    @model_validator(mode="after")
    def edited(self):
        if self.name is None and self.query is None:
            raise ValueError("请明确要修改的名称或条件。")
        return self


class ViewDefault(PrivateVersioned):
    view_id: Identifier | None


class PersonalPriority(PrivateVersioned):
    priority: Literal["none", "low", "normal", "high", "urgent"]


class QueryCreate(Contract):
    query: WorkQuery | None = None
    view_id: Identifier | None = None
    limit: Annotated[int, Field(strict=True, ge=1, le=100)] = 30

    @model_validator(mode="after")
    def exclusive(self):
        if self.query is not None and self.view_id is not None:
            raise ValueError("明确条件和已保存视图只能选择一种。")
        return self
