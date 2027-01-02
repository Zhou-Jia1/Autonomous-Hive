"""Scoped retrieval and evidence-gated, reversible experience promotion."""

import hashlib
import json

from hive.retrieval import terms


class Memory:
    def __init__(self, store):
        self.store = store

    def retrieve(self, principal, query, limit=6):
        return self.store.search_memories(principal, terms(query), limit)

    def distill(self, principal, task, artifact):
        fingerprint = hashlib.sha256(
            json.dumps(
                {"goal": task["goal"].strip().casefold(), "schema": task.get("output_schema", {})},
                sort_keys=True,
                ensure_ascii=False,
            ).encode()
        ).hexdigest()
        lessons = artifact.get("lessons", [])
        solution = "\n".join(item["solution"] for item in lessons) if lessons else artifact.get("summary", "")
        card, created = self.store.create_once(
            "memories",
            {
                "problem": task["goal"],
                "solution": solution,
                "lessons": lessons,
                "fingerprint": fingerprint,
                "source_task_id": task["id"],
                "evidence": [artifact["id"]],
                "source_task_ids": [task["id"]],
                "status": "candidate",
                "successes": 1,
                "failures": 0,
                "applicability": task.get("acceptance", []),
                "evaluations": [],
            },
            principal,
            f"experience:{fingerprint}",
        )
        if created:
            return card

        def reinforce(current):
            if current.get("status") == "revoked":
                return {}
            sources = current.get("source_task_ids", [current["source_task_id"]])
            if task["id"] in sources:
                return {}
            sources.append(task["id"])
            successes = current.get("successes", 0) + 1
            failures = current.get("failures", 0)
            return {
                "source_task_ids": sources,
                "successes": successes,
                "status": "active" if successes >= 2 and successes > failures * 2 else "candidate",
                "evidence": current.get("evidence", []) + [artifact["id"]],
            }

        return self.store.mutate("memories", card["id"], principal, reinforce)

    def evaluate(self, principal, card_id, passed, evidence, note=""):
        if not evidence:
            raise ValueError("An evaluation requires artifact evidence")
        for artifact_id in evidence:
            artifact = self.store.get("artifacts", artifact_id, principal)
            if artifact.get("status") != "verified":
                raise ValueError("Evidence must be an independently verified artifact")

        def apply(card):
            if card.get("status") == "revoked":
                raise ValueError("This experience has been revoked")
            evaluations = card.get("evaluations", [])
            if any(set(item["evidence"]) == set(evidence) for item in evaluations):
                raise ValueError("These artifacts have already been used for this evaluation")
            evaluations.append({"passed": passed, "evidence": evidence, "note": note})
            successes = card.get("successes", 0) + int(passed)
            failures = card.get("failures", 0) + int(not passed)
            status = "active" if successes >= 2 and successes > failures * 2 else "candidate"
            if failures >= 2:
                status = "revoked"
            return {
                "evaluations": evaluations,
                "successes": successes,
                "failures": failures,
                "status": status,
            }

        return self.store.mutate("memories", card_id, principal, apply)
