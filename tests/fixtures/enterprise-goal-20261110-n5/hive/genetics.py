"""Compile short-lived worker instructions from the current task and inherited experience."""

import hashlib
import json


class GeneCompiler:
    @staticmethod
    def allowed_actions(task):
        if task.get("is_verifier") or (task["mode"] == "orchestrated" and task.get("is_workflow_step")):
            return ["tool", "complete", "wait", "help"]
        if task["mode"] == "orchestrated":
            if not task.get("workflow_started"):
                return ["plan", "wait", "help"]
            return ["complete", "tool", "wait", "help"]
        return ["tool", "spawn", "plan", "complete", "wait", "help", "revise"]

    def compile(self, task, context, base):
        inheritance = [
            {
                "id": card["id"],
                "version": card["version"],
                "solution": card.get("solution", "")[:1800],
                "conditions": card.get("applicability", []),
            }
            for card in context.get("inherited_experience", [])
        ]
        microkernel = {
            "task_id": task["id"],
            "goal_version": task.get("goal_version", 1),
            "policy_version": task["policy_version"],
            "goal": task["goal"][:12000],
            "parent_goal": task.get("parent_goal"),
            "acceptance": task.get("acceptance", []),
            "allowed_actions": self.allowed_actions(task),
            "available_tools": [item["name"] for item in context.get("tools", [])],
            "remaining_step_budget": min(
                max(0, task["max_steps"] - task["step"]),
                context.get("remaining_root_steps", task["max_steps"]),
            ),
            "remaining_token_budget": context.get("remaining_root_tokens"),
            "prior_experience": inheritance,
        }
        instructions = (
            base + "\nCurrent worker contract follows as JSON. Inherit relevant experience "
            "under its applicability conditions and verify it against current observations.\n"
            + json.dumps(microkernel, ensure_ascii=False)
        )
        return instructions, hashlib.sha256(instructions.encode()).hexdigest()
