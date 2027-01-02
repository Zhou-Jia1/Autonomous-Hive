"""Strict inputs and a dependency-free five-field timezone-aware cron parser."""

from __future__ import annotations

import re
from datetime import UTC, datetime, timedelta
from typing import Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import BaseModel, ConfigDict, Field, field_validator


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class Source(Input):
    kind: Literal["manual", "message", "task", "document"] = "manual"
    session_id: str | None = None
    message_id: str | None = None
    task_id: str | None = None
    uri: str | None = Field(default=None, max_length=2000)


class MemoryCreate(Input):
    assistant_id: str
    session_id: str | None = None
    content: str = Field(min_length=1, max_length=32000)
    source: Source = Field(default_factory=Source)
    confidence: float = Field(default=1.0, ge=0, le=1)
    expires_at: str | None = None

    @field_validator("expires_at")
    @classmethod
    def expiry(cls, value):
        if value is not None:
            aware(value)
        return value


class MemoryUpdate(Input):
    version: int = Field(ge=1)
    content: str | None = Field(default=None, min_length=1, max_length=32000)
    confidence: float | None = Field(default=None, ge=0, le=1)
    expires_at: str | None = None
    source: Source | None = None

    @field_validator("expires_at")
    @classmethod
    def expiry(cls, value):
        if value is not None:
            aware(value)
        return value


class Evaluation(Input):
    passed: bool
    evidence: str = Field(min_length=1, max_length=8000)


class SkillCreate(Input):
    assistant_id: str
    name: str = Field(min_length=1, max_length=200)
    content: str = Field(min_length=1, max_length=64000)


class SkillVersion(Input):
    version: int = Field(ge=1)
    content: str = Field(min_length=1, max_length=64000)
    evaluation: Evaluation | None = None


class SkillPublish(Input):
    version: int = Field(ge=1)
    target_version_id: str
    scope: Literal["private", "team"] = "private"
    assignment_id: str | None = None
    reviewed_for_team: bool = False


class SkillRollback(Input):
    version: int = Field(ge=1)
    target_version_id: str


class RoutineCreate(Input):
    session_id: str
    name: str = Field(min_length=1, max_length=200)
    content: str = Field(min_length=1, max_length=32000)
    cron: str
    timezone: str = "Asia/Shanghai"
    enabled: bool = True
    misfire_policy: Literal["catch_up_once", "skip"] = "catch_up_once"


class RoutineUpdate(Input):
    version: int = Field(ge=1)
    name: str | None = Field(default=None, min_length=1, max_length=200)
    content: str | None = Field(default=None, min_length=1, max_length=32000)
    cron: str | None = None
    timezone: str | None = None
    enabled: bool | None = None
    misfire_policy: Literal["catch_up_once", "skip"] | None = None


class CanvasCreate(Input):
    assistant_id: str
    session_id: str
    title: str = Field(min_length=1, max_length=200)
    html: str = Field(max_length=1_000_000)


class CanvasUpdate(Input):
    version: int = Field(ge=1)
    title: str | None = Field(default=None, min_length=1, max_length=200)
    html: str | None = Field(default=None, max_length=1_000_000)


def aware(value: str | datetime) -> datetime:
    parsed = value if isinstance(value, datetime) else datetime.fromisoformat(value)
    if parsed.tzinfo is None:
        raise ValueError("Timestamp must include a timezone")
    return parsed.astimezone(UTC)


class Cron:
    """Numeric cron, supporting lists, ranges and steps; DOM/DOW use cron OR.

    Iterate UTC minutes so a repeated DST wall minute represents distinct instants
    and a skipped wall minute is naturally absent. Candidate days/hours are skipped.
    """

    def __init__(self, expression: str, timezone: str):
        if not isinstance(expression, str) or len(expression) > 160:
            raise ValueError("Provide a five-field numeric cron expression")
        self.fields = expression.split()
        if len(self.fields) != 5:
            raise ValueError("Cron requires minute hour day-of-month month day-of-week")
        try:
            self.zone = ZoneInfo(timezone)
        except (ZoneInfoNotFoundError, TypeError) as error:
            raise ValueError("Unknown IANA timezone") from error
        self.values = [
            self._field(value, lower, upper)
            for value, lower, upper in zip(self.fields, (0, 0, 1, 1, 0), (59, 23, 31, 12, 7))
        ]
        self.values[4] = {v % 7 for v in self.values[4]}

    @staticmethod
    def _field(value, lower, upper):
        result = set()
        for part in value.split(","):
            if not re.fullmatch(r"(?:\*|\d+(?:-\d+)?)(?:/\d+)?", part):
                raise ValueError("Cron fields allow numeric lists, ranges and positive steps")
            base, _, step_text = part.partition("/")
            step = int(step_text or 1)
            if not 1 <= step <= upper - lower + 1:
                raise ValueError("Cron step is out of range")
            if base == "*":
                start, end = lower, upper
            elif "-" in base:
                start, end = map(int, base.split("-"))
            else:
                start = int(base)
                end = upper if step_text else start
            if not lower <= start <= end <= upper:
                raise ValueError("Cron value is out of range")
            result.update(range(start, end + 1, step))
        return result

    def _day(self, value):
        dom = value.day in self.values[2]
        dow = (value.weekday() + 1) % 7 in self.values[4]
        if self.fields[2].startswith("*"):
            return dow
        if self.fields[4].startswith("*"):
            return dom
        return dom or dow

    def next(self, after: datetime) -> datetime:
        value = aware(after).replace(second=0, microsecond=0) + timedelta(minutes=1)
        end = value + timedelta(days=366 * 8)
        while value < end:
            wall = value.astimezone(self.zone)
            if wall.month not in self.values[3] or not self._day(wall) or wall.hour not in self.values[1]:
                value += timedelta(minutes=60 - wall.minute)
            elif wall.minute not in self.values[0]:
                value += timedelta(minutes=1)
            else:
                return value
        raise ValueError("Cron has no matching time in the next eight years")
