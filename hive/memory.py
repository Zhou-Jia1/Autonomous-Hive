"""Scoped retrieval and evidence-gated, reversible experience promotion."""

from hive import experience
from hive.retrieval import terms


class Memory:
    def __init__(self, store):
        self.store = store

    def retrieve(self, principal, query, limit=6, task=None):
        if isinstance(task, dict) and task.get("is_verifier"):
            return []
        return self.store.search_memories(principal, terms(query), limit, task=task)

    def distill(self, principal, task, artifact):
        return experience.distill(self.store, principal, task["id"], artifact["id"])
    def evaluate(self, principal, card_id, passed, evidence, note=""):
        if not evidence:
            raise ValueError("An evaluation requires artifact evidence")
        card = self.store.get("memories",card_id,principal)
        if card.get("success_protocol") == experience.PROTOCOL:
            return experience.evaluate(self.store, principal, card_id, passed, evidence, note)
        for artifact_id in evidence:
            artifact = self.store.get("artifacts", artifact_id, principal)
            if artifact.get("status") != "verified":
                raise ValueError("Evidence must be an independently verified artifact")
            if card.get("task_id") and card["task_id"] != artifact.get("task_id"):
                raise ValueError("Experience verification cannot cross task access boundaries.")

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
