from typing import Literal

from pydantic import Field, model_validator

from hive.models import Contract


class CodingRunCreate(Contract):
    repository_id: str
    goal: str = Field(min_length=1, max_length=30000)
    grant_id: str
    provider_id: str
    phase: Literal["plan", "run"] = "run"
    plan: dict | None = None
    setup_commands: list[str] = Field(default_factory=list, max_length=10)
    max_concurrency: int | None = Field(default=None, ge=1)
    max_turns: int = Field(default=60, ge=1, le=100000)
    timeout_seconds: int = Field(default=3600, ge=30, le=86400)
    token_budget: int | None = Field(default=None, ge=100)

    @model_validator(mode="after")
    def acceptance(self):
        if self.plan is not None and not self.plan.get("globalAcceptance"):
            raise ValueError("The coding plan must specify a final acceptance command.")
        if any(not command.strip() or len(command) > 2000 for command in self.setup_commands):
            raise ValueError("Invalid dependency setup command.")
        return self


class CodingResume(Contract):
    reason: str = Field(min_length=1, max_length=1000)


class CodingCancel(Contract):
    reason: str = Field(default="User stopped the coding task", min_length=1, max_length=1000)


DEFINITIONS = [
    {"name": "coding.run", "title": "Hive parallel coding", "category": "development",
     "description": "Snapshot a relative repository directory from this task workspace and start a durable isolated Swarm coding run. Returns a job ID immediately. Poll coding.status and wait between polls. Model calls use the task's existing provider and grant. Candidate changes require real acceptance commands and are delivered as a ZIP and patch.",
     "input_schema": {"type": "object", "properties": {
         "repository": {"type": "string", "minLength": 1, "maxLength": 500},
         "goal": {"type": "string", "minLength": 1, "maxLength": 30000},
         "plan": {"type": "object"},
         "phase": {"enum": ["plan", "run"]},
         "setup_commands": {"type": "array", "maxItems": 10, "items": {"type": "string", "maxLength": 2000}},
     }, "required": ["repository", "goal"], "additionalProperties": False}},
    {"name": "coding.status", "title": "Coding progress and deliverables", "category": "development", "read_only": True,
     "description": "Read an authorized coding job's actual state, acceptance summary and deliverable references. Job must belong to the current task. Use artifacts.read for archived detailed receipts.",
     "input_schema": {"type": "object", "properties": {"run_id": {"type": "string", "minLength": 1}},
                      "required": ["run_id"], "additionalProperties": False}},
    {"name": "coding.cancel", "title": "Stop coding", "category": "development",
     "description": "Request cancellation of this task's coding job. Stops its owned execution container and preserves existing candidate files.",
     "input_schema": {"type": "object", "properties": {
         "run_id": {"type": "string", "minLength": 1}, "reason": {"type": "string", "maxLength": 1000}},
         "required": ["run_id"], "additionalProperties": False}},
]
