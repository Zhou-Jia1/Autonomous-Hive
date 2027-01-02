"""Project impacts, accepted handovers and evidence-bound operational closeout."""
from typing import Literal

from pydantic import Field, field_validator

from hive.enterprise.project_cost_models import Command, Identifier, Version
from hive.enterprise.records import Contract


class ProjectCommand(Command):
    project_id: Identifier


class CreateIssue(ProjectCommand):
    kind: Literal["risk", "issue"]
    title: str = Field(min_length=1, max_length=300)
    assignee_id: Identifier
    due_date: str
    scope_impact: str = Field(min_length=1, max_length=10000)
    cost_impact: str
    currency: str
    schedule_impact: str = Field(min_length=1, max_length=10000)
    evidence: str = Field(min_length=1, max_length=20000)


class IssueAction(Command):
    action: Literal["start", "comment", "assign", "resolve", "reopen"]
    evidence: str = Field(min_length=1, max_length=20000)
    assignee_id: Identifier | None = None


class CreateChange(ProjectCommand):
    from_plan_id: Identifier
    to_plan_record_id: Identifier
    scope_impact: str = Field(min_length=1, max_length=10000)
    cost_delta: str
    currency: str
    due_date_before: str
    due_date_after: str
    baseline_from_id: Identifier | None = None
    baseline_to_id: Identifier | None = None
    reason: str = Field(min_length=1, max_length=20000)


class Remaining(Contract):
    kind: Literal["work", "issue"]
    id: Identifier
    assignee_id: Identifier
    description: str = Field(min_length=1, max_length=10000)
    due_date: str


class CreateCloseout(ProjectCommand):
    plan_id: Identifier
    close_type: Literal["complete", "handover"]
    acceptance_ids: list[Identifier] = Field(default_factory=list, max_length=2000)
    remaining: list[Remaining] = Field(default_factory=list, max_length=2000)
    lessons: str = Field(min_length=1, max_length=20000)
    summary: str = Field(min_length=1, max_length=20000)

    @field_validator("acceptance_ids")
    @classmethod
    def unique(cls, value):
        if len(value) != len(set(value)):
            raise ValueError("验收依据不能重复。")
        return value

    @field_validator("remaining")
    @classmethod
    def distinct_remaining(cls, value):
        if len({(item.kind, item.id) for item in value}) != len(value):
            raise ValueError("剩余事项不能重复。")
        return value


class AcceptHandoff(Command):
    item_id: Identifier
    evidence: str = Field(min_length=1, max_length=20000)


class CloseProject(Command):
    project_version: Version
    evidence: str = Field(min_length=1, max_length=20000)


class HandoffAction(Command):
    action: Literal["complete"]
    evidence: str = Field(min_length=1, max_length=20000)
    material_id: Identifier | None = None
    result_record_id: Identifier | None = None
