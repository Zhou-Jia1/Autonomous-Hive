"""Strict project scheduling and human execution commands."""
import re
from datetime import date
from decimal import Decimal
from typing import Annotated, Literal
from zoneinfo import ZoneInfo

from pydantic import Field, field_validator, model_validator

from hive.enterprise.records import Contract

Identifier = Annotated[str, Field(strict=True, min_length=1, max_length=100, pattern=r"\S")]
Version = Annotated[int, Field(strict=True, ge=1)]
Text = Annotated[str, Field(strict=True, min_length=1, max_length=20000, pattern=r"\S")]
Day = Annotated[str, Field(strict=True, min_length=10, max_length=10)]
Hours = Annotated[str, Field(strict=True, min_length=1, max_length=40)]


def valid_day(value):
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
        raise ValueError("日期须为YYYY-MM-DD。")
    if date.fromisoformat(value).year >= 9999:
        raise ValueError("日期超出支持范围。")
    return value


def valid_timezone(value):
    try:
        ZoneInfo(value)
    except (KeyError, ValueError) as error:
        raise ValueError("时区须为有效IANA时区。") from error
    return value


def valid_hours(value):
    if not re.fullmatch(r"(?:0|[1-9]\d*)(?:\.\d{1,12})?", value):
        raise ValueError("工时须为非负十进制字符串，最多12位小数。")
    if Decimal(value) > 24:
        raise ValueError("单日工时不能超过24。")
    return value


class Command(Contract):
    idempotency_key: Annotated[str, Field(strict=True, min_length=1, max_length=160, pattern=r"\S")]


class WorkPackage(Contract):
    key: Annotated[str, Field(strict=True, pattern=r"^[a-zA-Z0-9][a-zA-Z0-9_.-]{0,63}$")]
    title: Annotated[str, Field(strict=True, min_length=1, max_length=200, pattern=r"\S")]
    deliverable_id: Identifier
    assignee_id: Identifier
    start_date: Day
    end_date: Day
    daily_hours: Hours
    predecessors: list[Identifier] = Field(default_factory=list, max_length=200)
    description: Annotated[str, Field(strict=True, max_length=20000)] = ""

    _dates = field_validator("start_date", "end_date")(valid_day)
    _hours = field_validator("daily_hours")(valid_hours)

    @model_validator(mode="after")
    def consistent(self):
        if self.end_date < self.start_date:
            raise ValueError("工作包结束日期不能早于开始日期。")
        if (date.fromisoformat(self.end_date) - date.fromisoformat(self.start_date)).days > 730:
            raise ValueError("单个工作包排期不能超过731日。")
        if Decimal(self.daily_hours) <= 0:
            raise ValueError("工作包每日工时须大于零。")
        if len(self.predecessors) != len(set(self.predecessors)) or self.key in self.predecessors:
            raise ValueError("前置工作包不能重复或引用自身。")
        return self


class CreatePlan(Command):
    project_id: Identifier
    version: Version
    title: Annotated[str, Field(strict=True, min_length=1, max_length=200, pattern=r"\S")]
    scope_statement: Text
    timezone: Annotated[str, Field(strict=True, min_length=1, max_length=100)] = "Asia/Shanghai"
    packages: list[WorkPackage] = Field(min_length=1, max_length=200)
    change_reason: Text

    _timezone = field_validator("timezone")(valid_timezone)

    @model_validator(mode="after")
    def graph(self):
        keys = {p.key for p in self.packages}
        if len(keys) != len(self.packages):
            raise ValueError("工作包标识不能重复。")
        if len({p.deliverable_id for p in self.packages}) != len(self.packages):
            raise ValueError("同一真实交付不能重复映射到多个工作包。")
        nodes = {p.key: p for p in self.packages}
        visiting, visited = set(), set()

        def visit(key):
            if key in visiting:
                raise ValueError("工作包依赖不能形成环。")
            if key in visited:
                return
            visiting.add(key)
            for predecessor in nodes[key].predecessors:
                if predecessor not in keys:
                    raise ValueError("前置工作包须属于本计划。")
                visit(predecessor)
                if nodes[predecessor].end_date >= nodes[key].start_date:
                    raise ValueError("FS依赖要求前置结束日在后继开始日之前。")
            visiting.remove(key)
            visited.add(key)

        for key in nodes:
            visit(key)
        return self


class PublishPlan(Command):
    version: Version
    project_version: Version
    expected_plan_id: Identifier | None = None
    change_id: Identifier | None = None
    approval_version: Version | None = None


class CapacityDay(Contract):
    date: Day
    available_hours: Hours
    version: Annotated[int, Field(strict=True, ge=0)]

    _date = field_validator("date")(valid_day)
    _hours = field_validator("available_hours")(valid_hours)


class SetCapacity(Command):
    member_id: Identifier
    timezone: Annotated[str, Field(strict=True, min_length=1, max_length=100)]
    days: list[CapacityDay] = Field(min_length=1, max_length=731)
    reason: Text

    _timezone = field_validator("timezone")(valid_timezone)

    @model_validator(mode="after")
    def distinct(self):
        if len({d.date for d in self.days}) != len(self.days):
            raise ValueError("容量日期不能重复。")
        if (date.fromisoformat(max(d.date for d in self.days)) - date.fromisoformat(min(d.date for d in self.days))).days > 730:
            raise ValueError("单次容量配置的日期跨度不能超过731日。")
        return self


class WorkAction(Command):
    version: Version
    action: Literal["start", "complete", "cancel"]
    evidence: Annotated[str, Field(strict=True, max_length=20000)] = ""
    material_id: Identifier | None = None
    result_record_id: Identifier | None = None

    @model_validator(mode="after")
    def consistent(self):
        if self.action in {"complete", "cancel"} and not self.evidence.strip():
            raise ValueError("完成或取消工作须填写真实依据。")
        if (self.action == "complete") != (self.material_id is not None):
            raise ValueError("仅完成工作须指定真实交付文件。")
        if self.result_record_id is not None and self.action != "complete":
            raise ValueError("仅完成工作可以绑定实际成果交付版本。")
        return self
