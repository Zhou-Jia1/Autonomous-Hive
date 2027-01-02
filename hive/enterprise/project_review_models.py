"""Explicit, approval-bound remedies for a frozen project closeout."""
from typing import Literal

from pydantic import Field, field_validator, model_validator

from hive.enterprise.project_execution_models import Command, Identifier, Text, Version, valid_day
from hive.enterprise.project_governance_models import Remaining
from hive.enterprise.records import Contract


class WorkDisposition(Contract):
    work_id: Identifier
    action: Literal["carry", "redo", "drop", "adopt_handoff"]
    target_key: Identifier | None = None
    handoff_id: Identifier | None = None
    reason: Text

    @model_validator(mode="after")
    def mapping(self):
        if (self.action == "drop") != (self.target_key is None):
            raise ValueError("停止工作不指定新工作，其他处置须明确新工作标识。")
        if (self.action == "adopt_handoff") != (self.handoff_id is not None):
            raise ValueError("仅继承交接成果须指定已完成交接。")
        return self


class HandoffDisposition(Contract):
    handoff_id: Identifier
    action: Literal["preserve", "transfer", "issue", "cancel"]
    target_key: Identifier | None = None
    issue_id: Identifier | None = None
    assignee_id: Identifier | None = None
    reason: Text


class IssueDisposition(Contract):
    issue_id: Identifier
    action: Literal["cancel"]
    reason: Text


class ReviewCloseout(Contract):
    close_type: Literal["complete", "handover"]
    acceptance_ids: list[Identifier] = Field(default_factory=list, max_length=2000)
    remaining: list[Remaining] = Field(default_factory=list, max_length=2000)
    lessons: Text
    summary: Text

    @model_validator(mode="after")
    def unique(self):
        if len(self.acceptance_ids) != len(set(self.acceptance_ids)):
            raise ValueError("验收依据不能重复。")
        if len({(item.kind, item.id) for item in self.remaining}) != len(self.remaining):
            raise ValueError("剩余接收事项不能重复。")
        return self


class ReviewProposal(Contract):
    scope_impact: Text
    cost_delta: str = Field(strict=True, min_length=1, max_length=80)
    currency: str = Field(strict=True, min_length=1, max_length=10)
    due_date_before: str
    due_date_after: str
    baseline_from_id: Identifier | None = None
    baseline_to_id: Identifier | None = None
    work_dispositions: list[WorkDisposition] = Field(default_factory=list, max_length=200)
    handoff_dispositions: list[HandoffDisposition] = Field(default_factory=list, max_length=2000)
    issue_dispositions: list[IssueDisposition] = Field(default_factory=list, max_length=2000)
    closeout: ReviewCloseout | None = None

    _dates = field_validator("due_date_before", "due_date_after")(valid_day)

    @model_validator(mode="after")
    def unique(self):
        for items, field in ((self.work_dispositions, "work_id"), (self.handoff_dispositions, "handoff_id"),
                             (self.issue_dispositions, "issue_id")):
            if len({getattr(item, field) for item in items}) != len(items):
                raise ValueError("每项原事实只能有一个明确批准处置。")
        targets = [item.target_key for item in self.work_dispositions if item.target_key]
        if len(targets) != len(set(targets)):
            raise ValueError("原工作不能重复映射至同一新工作。")
        return self


class CreateReview(Command):
    project_id: Identifier
    version: Version
    from_closeout_id: Identifier
    mode: Literal["reopen", "replace_closeout"]
    target_plan_record_id: Identifier | None = None
    proposal: ReviewProposal
    reason: Text

    @model_validator(mode="after")
    def mode_fields(self):
        if (self.mode == "reopen") != (self.target_plan_record_id is not None):
            raise ValueError("重开须指定新批准计划；替代结项沿用原执行计划。")
        if (self.mode == "replace_closeout") != (self.proposal.closeout is not None):
            raise ValueError("替代结项须明确新的验收、剩余事项及经验。")
        return self


class AcknowledgeReview(Command):
    version: Version
    target_id: Identifier
    evidence: Text


class ApplyReview(Command):
    version: Version
    project_version: Version
    plan_version: Version | None = None


# Explicit public aliases make integrations readable without changing the wire contract.
ReviewAcknowledgement = AcknowledgeReview
ReviewApply = ApplyReview
