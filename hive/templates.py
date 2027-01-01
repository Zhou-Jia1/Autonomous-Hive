"""User-defined task recipes with versioned prompts and typed parameters."""

import json
import re

from jsonschema import validate
from jsonschema.exceptions import ValidationError
from referencing.exceptions import Unresolvable

from hive.models import TaskCreate, TaskTemplateCreate
from hive.store import ConflictError

PLACEHOLDER = re.compile(r"\{\{\s*([a-zA-Z0-9_.-]+)\s*\}\}")


def expand(text, parameters, schema):
    def replace(match):
        current, contract = parameters, schema
        for key in match.group(1).split("."):
            contract = contract.get("properties", {}).get(key, {})
            if isinstance(current, dict) and key in current:
                current = current[key]
            elif "default" in contract:
                current = contract["default"]
            else:
                raise ValueError(f"Missing template parameter: {match.group(1)}")
        return current if isinstance(current, str) else json.dumps(current, ensure_ascii=False)

    return PLACEHOLDER.sub(replace, text)


class Templates:
    def __init__(self, store, runtime):
        self.store, self.runtime = store, runtime

    def preview(self, principal, template_id, parameters):
        template = self.store.get("task_templates", template_id, principal)
        if len(json.dumps(parameters, ensure_ascii=False).encode()) > 50000:
            raise ValueError("Template parameters exceed 50 KB")
        try:
            validate(parameters, template["input_schema"])
        except (ValidationError, Unresolvable) as error:
            raise ValueError(
                f"Template parameters do not satisfy the contract: {str(error).splitlines()[0][:500]}"
            ) from error
        goal = expand(template["prompt"], parameters, template["input_schema"])
        acceptance = [
            expand(value, parameters, template["input_schema"]) for value in template.get("acceptance", [])
        ]
        draft = TaskCreate(
            title=template["name"],
            goal=goal,
            acceptance=acceptance,
            mode=template["mode"],
            output_schema=template["output_schema"],
        )
        return {
            "draft": draft.model_dump(),
            "template": {"id": template["id"], "version": template["version"], "name": template["name"]},
        }

    def launch(self, principal, template_id, parameters, settings, expected_version=None):
        preview = self.preview(principal, template_id, parameters)
        if expected_version is not None and preview["template"]["version"] != expected_version:
            raise ConflictError("Template changed; reload and preview its current version before running")
        allowed = {
            "grant_id",
            "provider_id",
            "knowledge_source_ids",
            "token_budget",
            "cost_budget",
            "max_steps",
            "scope",
            "start_paused",
        }
        if set(settings) - allowed:
            raise ValueError(
                "Template run settings support model, authorization, sources, budgets, scope and deferred start"
            )
        if not settings.get("grant_id"):
            raise ValueError("Select an authorization before running this template")
        task = TaskCreate.model_validate({**preview["draft"], **settings})
        return self.runtime.create_task(
            principal, task, template_source=preview["template"], template_parameters=parameters
        )

    def from_task(self, principal, task_id, name):
        task = self.store.get("tasks", task_id, principal)
        body = TaskTemplateCreate(
            name=name or task["title"],
            prompt=task["goal"],
            description="Saved from a task. Edit this template to add parameters.",
            mode=task["mode"],
            output_schema=task.get("output_schema", {"type": "object"}),
            acceptance=task.get("acceptance", []),
        )
        return self.store.create(
            "task_templates", body.model_dump(exclude={"scope"}), principal, scope="private"
        )
