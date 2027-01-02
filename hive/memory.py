"""Scoped retrieval and evidence-gated, reversible experience promotion."""

import hashlib
import json

from hive import experience
from hive.retrieval import terms


class Memory:
    def __init__(self, store):
        self.store = store

    def retrieve(self, principal, query, limit=6, task=None):
        if (isinstance(task, dict) and task.get("is_verifier")
                and not task.get("enterprise_delegation_id") and not task.get("security_project_id")):
            return []
        return self.store.search_memories(principal, terms(query), limit, task=task)

    def distill(self, principal, task, artifact):
        from hive.enterprise.tool_read_access import require_task_read
        from hive.security_workbench.integration import _namespace, bound_root
        security_root = bound_root(self.store, principal, task)
        security_namespace = None
        if security_root:
            # A model's lesson alone cannot mint inherited security knowledge.
            task = self.store.get("tasks", task["id"], principal)
            artifact = self.store.get("artifacts", artifact["id"], principal)
            if artifact.get("task_id") != task["id"] or artifact.get("status") != "verified":
                raise ValueError("安全经验必须来自当前可读任务的已验证产物。")
            project = self.store._security_service.project(principal, task["security_project_id"])
            security_namespace = _namespace(project)
        with self.store._read_snapshot() as connection:
            protection = require_task_read(self.store,connection,principal,task["id"])
        if not protection and not security_root:
            return experience.distill(self.store, principal, task["id"], artifact["id"])
        if protection:
            from hive.enterprise.proposal_tasks import PROPOSAL_TASK_FIELDS
            root = protection["root"]
            if (any(key in root for key in PROPOSAL_TASK_FIELDS)
                    or root.get("enterprise_proposal_state") is not None
                    or root.get("enterprise_proposal_adoption_id") is not None):
                # Classification is not proof. The prepared branch re-reads
                # every fact under its own single write transaction and fence.
                return self._distill_proposal(principal,task,artifact)
        if protection:
            current = self.store.get("tasks",task["id"],principal)
            actual = self.store.get("artifacts",artifact["id"],principal)
            if actual.get("status") != "verified" or actual.get("task_id") != current["id"]:
                raise ValueError("受保护经验须来自同一任务的真实验证产物。")
            task, artifact = current, actual
        namespace = ({"root_task_id": protection["root_task_id"], "delegation_id": protection["delegation_id"]}
                     if protection else {})
        if security_namespace is not None:
            namespace["security_namespace"] = security_namespace
        fingerprint = hashlib.sha256(
            json.dumps(
                {"goal": task["goal"].strip().casefold(), "schema": task.get("output_schema", {}), **namespace},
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
            task_id=task["id"] if protection or security_root else None,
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

    def _distill_proposal(self, principal, task, artifact):
        """Private success learning, not another business or model admission.

        Keep the existing fingerprint/key formula. One original root success
        counts once; independent cross-root abstraction is a separate protocol.
        No public create_once/mutate call may open a second transaction here.
        """
        from hive.enterprise.proposal_worker import applied_memory_basis
        from hive.transaction_primitives import ReadProjection, lock_key, stable_id
        from hive.enterprise.tool_read_access import authority_admission_guard
        from hive.identity import active_principal
        from hive.store import AccessError, ConflictError

        with self.store._transaction() as connection:
            authority_admission_guard(self.store,connection,principal.tenant_id)
            principal = active_principal(self.store,connection,principal)
            try:
                facts = applied_memory_basis(self.store,ReadProjection(connection),principal,task,artifact)
                current, actual, proof = facts["task"],facts["artifact"],facts["proof"]
                adoption, proposal = facts["adoption"],facts["proposal"]
                namespace = {"root_task_id":current["id"],"delegation_id":adoption["delegation_id"]}
                fingerprint = hashlib.sha256(json.dumps({"goal":current["goal"].strip().casefold(),
                    "schema":current.get("output_schema",{}),**namespace},sort_keys=True,ensure_ascii=False).encode()).hexdigest()
                identifier = hashlib.sha256(self.store._json([principal.tenant_id,principal.user_id,"memories",
                    f"experience:{fingerprint}"]).encode()).hexdigest()
                # Acquire the canonical memory key before a card row lock.
                # All task/domain validation above used read projections.
                lock_key(self.store,connection,identifier)
                lessons = actual.get("lessons",[])
                solution = "\n".join(item["solution"] for item in lessons) if lessons else actual.get("summary","")
                basis = {"root_task_id":current["id"],"delegation_id":adoption["delegation_id"],
                    "owner_identity_version":principal.identity_version,"adoption_id":adoption["id"],
                    "artifact_id":actual["id"],"publication_id":proof.publication_id,
                    "publication_digest":proof.publication_digest,"proposal_id":proposal["id"],
                    "source_id":facts["source"]["id"],"apply_operation_id":facts["apply_operation"]["id"],
                    "apply_intent_id":facts["apply_intent"]["id"],"result_kind":proposal["result_kind"],
                    "result_id":facts["result"]["id"]}
                payload = {"problem":current["goal"],"solution":solution,"lessons":lessons,
                    "fingerprint":fingerprint,"source_task_id":current["id"],"evidence":[actual["id"]],
                    "source_task_ids":[current["id"]],"status":"candidate","successes":1,"failures":0,
                    "applicability":current.get("acceptance",[]),"evaluations":[],
                    "success_protocol":"enterprise_proposal_success_memory_v1","success_basis":basis}
                exists = ReadProjection(connection).execute("SELECT id FROM documents WHERE kind='memories' AND id=?",
                    (identifier,)).fetchone()
                if not exists:
                    # Current same-connection success/read proof above is the
                    # authority. Avoid incidental parent FOR UPDATE after the
                    # canonical memory key; server creation_tags still apply.
                    return self.store._create(connection,"memories",payload,principal,"private",current["id"],
                                              identifier,trusted=True)
                card = self.store._get(connection,"memories",identifier,principal,write=True)
                if (card["owner_id"] != principal.user_id or card["scope"] != "private"
                        or card["task_id"] != current["id"] or card.get("fingerprint") != fingerprint
                        or card.get("source_task_id") != current["id"]):
                    raise AccessError("原经验不属于此正式成功任务的私有分区。")
                if card.get("status") == "revoked":
                    return card
                if (card.get("success_protocol") != payload["success_protocol"]
                        or any(stable_id(card.get(key)) != stable_id(payload[key]) for key in
                            ("success_basis","problem","solution","lessons","evidence","source_task_ids","applicability"))):
                    raise ConflictError("原经验缺少一致的正式成功依据，不能自动迁移或扩大经验。")
                # Do not add a success, evidence entry or even a version merely
                # because maintenance retried the same original source.
                return card
            except (KeyError,TypeError) as error:
                raise ConflictError("正式成功经验的来源证明当前不完整。") from error

    def evaluate(self, principal, card_id, passed, evidence, note=""):
        if not evidence:
            raise ValueError("An evaluation requires artifact evidence")
        from hive.enterprise.tool_read_access import require_task_read
        card = self.store.get("memories",card_id,principal)
        if card.get("success_protocol") == experience.PROTOCOL:
            return experience.evaluate(self.store, principal, card_id, passed, evidence, note)
        with self.store._read_snapshot() as connection:
            card_protection = require_task_read(self.store,connection,principal,card["task_id"]) if card.get("task_id") else None
        for artifact_id in evidence:
            artifact = self.store.get("artifacts", artifact_id, principal)
            if artifact.get("status") != "verified":
                raise ValueError("Evidence must be an independently verified artifact")
            with self.store._read_snapshot() as connection:
                source = require_task_read(self.store,connection,principal,artifact["task_id"]) if artifact.get("task_id") else None
            if bool(card_protection) != bool(source) or (source and (
                    source["root_task_id"],source["delegation_id"]) != (
                    card_protection["root_task_id"],card_protection["delegation_id"])):
                raise ValueError("经验验证不能跨任务保护分区。")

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
