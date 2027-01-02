"""Private receipt learning; bounded method facts and real fixed safety tests.

Cards contain method names, never raw values. Evaluation proves permission and
receipt recovery contracts only, and does not establish future business success.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import sys
from pathlib import Path

from hive.platform_v1.contracts import PlatformError
from hive.store import AccessError, ConflictError, NotFoundError, utc_now

from .service import canonical, stable

FACTS = "assistant_learning"
OBSERVATIONS = "assistant_learning_observations"
PROOFS = "assistant_learning_proofs"
EVALUATIONS = "assistant_learning_evaluations"
CORRECTIONS = "assistant_learning_corrections"
_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_.:-]{0,127}\Z")
_ARGUMENT = re.compile(r"[A-Za-z_][A-Za-z0-9_.-]{0,79}\Z")


def validate_skill_sources(service, actor, skill):
    """Shared hook for skill reads and readmission of previously injected text."""
    if not skill.get("learning_id"):
        return
    fact = service.store.get(FACTS, skill["learning_id"], actor)
    if fact.get("status") in {"degraded", "disabled"}:
        raise AccessError("此方法经验已降权或停用，不能继续复用。")
    service.features.validate_context_sources(actor, skill.get("source_refs", []))


class AssistantLearning:
    def __init__(self, service):
        self.service, self.store = service, service.store

    @staticmethod
    def _id(actor, kind, key):
        return stable(actor.tenant_id, actor.user_id, kind, key)

    def _row(self, c, actor, kind, identifier):
        row = c.execute(
            "SELECT id FROM documents WHERE kind=? AND id=? AND tenant_id=?",
            (kind, identifier, actor.tenant_id),
        ).fetchone()
        if not row:
            return None
        document = self.store._get(c, kind, identifier, actor)
        if document["owner_id"] != actor.user_id:
            raise AccessError("方法经验只属于原用户。")
        return document

    def _source(self, actor, fact, *, c=None):
        self.service.get_session(actor, fact["session_id"], **({"c": c} if c is not None else {}))
        return (
            self.store._get(c, "tasks", fact["source_task_id"], actor)
            if c is not None
            else self.store.get("tasks", fact["source_task_id"], actor)
        )

    def list(self, actor, assistant_id=None):
        if assistant_id:
            self.service.get_assistant(actor, assistant_id)
        result = []
        for fact in self.store.list(FACTS, actor):
            if fact["owner_id"] != actor.user_id or (assistant_id and fact["assistant_id"] != assistant_id):
                continue
            try:
                self._source(actor, fact)
            except (AccessError, NotFoundError, PlatformError):
                continue
            result.append(fact)
        return result

    def _operations(self, c, actor, task):
        root = self.store._json_text_field("root_id")
        rows = c.execute(
            "SELECT id FROM documents WHERE kind='operations' AND tenant_id=? AND owner_id=? "
            "AND (task_id=? OR task_id IN (SELECT id FROM documents WHERE kind='tasks' AND tenant_id=? "
            "AND owner_id=? AND " + root + "=?)) ORDER BY created_at,id",
            (actor.tenant_id, actor.user_id, task["id"], actor.tenant_id, actor.user_id, task["id"]),
        )
        result = {}
        for row in rows:
            op = self.store._get(c, "operations", row["id"], actor)
            name, arguments = op.get("name"), op.get("arguments")
            if not isinstance(name, str) or not _NAME.fullmatch(name) or not isinstance(arguments, dict):
                continue
            keys = sorted(arguments)
            if len(keys) > 64 or any(
                not isinstance(key, str) or not _ARGUMENT.fullmatch(key) for key in keys
            ):
                continue
            signature = canonical({"tool": name, "argument_names": keys})
            record = result.setdefault(
                signature,
                {"tool": name, "argument_names": keys, "completed": 0, "failed": 0, "receipt_ids": []},
            )
            if op.get("status") == "completed" and op.get("receipt"):
                record["completed"] += 1
            elif op.get("status") in {"failed", "interrupted", "unknown"}:
                record["failed"] += 1
            else:
                continue
            if len(record["receipt_ids"]) < 3:
                record["receipt_ids"].append(op["id"])
        return [item for item in result.values() if item["completed"] or item["failed"]]

    def _verified(self, c, actor, task):
        if task.get("status") != "completed" or not task.get("verified_artifact"):
            return False
        from hive.enterprise.artifact_proofs import read_verified_artifact

        try:
            read_verified_artifact(self.store, c, actor, task["id"], task["verified_artifact"])
            return True
        except ConflictError:
            return False  # Self-reported verified status is never sufficient.

    @staticmethod
    def _card(method):
        return {
            "protocol": "assistant_method_card_v1",
            "tool": method["tool"],
            "argument_names": method["argument_names"],
            "policy": {
                "current_authorization": True,
                "new_parameters_required": True,
                "lookup_receipt_before_effect": True,
                "uncertain_receipt_holds": True,
            },
        }

    @staticmethod
    def _content(card):
        return (
            "私有工作方法卡：" + card["tool"] + "(" + ",".join(card["argument_names"]) + ")\n"
            "仅记录真实成功回执中的工具及参数名称，不包含参数值。参数必须根据新任务重新确定。\n"
            "每次操作重新检查当前授权；先核对正式回执；已完成的操作复用结果；状态不明的副作用停止自动重放。\n"
            "固定用例只验证本卡片的权限与回执恢复契约，不证明业务有效、正确率或未来任务一定成功。\n"
            "结构化方法卡：" + canonical(card)
        )

    def observe(self, actor, turn):
        current = self.service.get_turn(actor, turn["id"])
        if current.get("generation") != turn.get("generation") or current.get("status") not in {
            "completed",
            "failed",
            "interrupted",
        }:
            return {"items": []}
        task_id = current.get("delegated_task_id") or current["task_id"]
        with self.store._read_snapshot() as c:
            task = self.store._get(c, "tasks", task_id, actor)
            if current["status"] == "interrupted":
                if task.get("status") != "failed":
                    return {"items": []}  # Cancellation and recoverable waits are not failed evidence.
                current = {**current, "status": "failed"}
            methods, verified = self._operations(c, actor, task), self._verified(c, actor, task)
        facts, changed = [], False
        for method in methods:
            fact, created = self._record(actor, current, task, method, verified)
            changed = changed or created
            facts.append(self._synchronize(actor, fact))
        return {"items": facts, "changed": changed}

    def _record(self, actor, turn, task, method, verified):
        card = self._card(method)
        fact_id = self._id(actor, FACTS, [turn["assistant_id"], card])
        observation_id = self._id(
            actor, OBSERVATIONS, [fact_id, turn["id"], turn["generation"], turn["status"]]
        )
        with self.store._transaction() as c:
            self.service.lock(c, actor, "learning:" + fact_id)
            actor = self.store._admit(c, actor)
            self.service.get_session(actor, turn["session_id"], c=c)
            self.store._get(c, "tasks", task["id"], actor)
            fact = self._row(c, actor, FACTS, fact_id)
            if fact is None:
                fact = self.store._create(
                    c,
                    FACTS,
                    {
                        "assistant_id": turn["assistant_id"],
                        "session_id": turn["session_id"],
                        "source_task_id": task["id"],
                        "card": card,
                        "status": "observed",
                        "successes": 0,
                        "failures": 0,
                        "corrections": 0,
                        "verified_samples": 0,
                        "verified_task_ids": [],
                        "memory_id": None,
                        "skill_id": None,
                        "evaluation_id": None,
                    },
                    actor,
                    "private",
                    None,
                    fact_id,
                )
            self._source(actor, fact, c=c)
            if self._row(c, actor, OBSERVATIONS, observation_id):
                return fact, False
            success = bool(method["completed"] and turn["status"] == "completed")
            failure = bool(method["failed"] or turn["status"] == "failed")
            self.store._create(
                c,
                OBSERVATIONS,
                {
                    "learning_id": fact_id,
                    "assistant_id": turn["assistant_id"],
                    "source_task_id": task["id"],
                    "turn_id": turn["id"],
                    "generation": turn["generation"],
                    "success": success,
                    "failure": failure,
                    "completed_receipts": method["completed"],
                    "failed_receipts": method["failed"],
                    "receipt_ids": method["receipt_ids"],
                    "verified": bool(verified and success and not failure),
                },
                actor,
                "private",
                task["id"],
                observation_id,
            )
            proofs, samples = list(fact["verified_task_ids"]), fact["verified_samples"]
            if verified and success and not failure:
                proof_id = self._id(actor, PROOFS, [fact_id, task["id"]])
                if self._row(c, actor, PROOFS, proof_id) is None:
                    self.store._create(
                        c,
                        PROOFS,
                        {
                            "learning_id": fact_id,
                            "source_task_id": task["id"],
                            "artifact_id": task["verified_artifact"],
                        },
                        actor,
                        "private",
                        task["id"],
                        proof_id,
                    )
                    samples += 1
                    if len(proofs) < 3:
                        proofs.append(task["id"])
            fact = self.store._update(
                c,
                fact,
                actor,
                {
                    "successes": fact["successes"] + int(success),
                    "failures": fact["failures"] + int(failure),
                    "verified_samples": samples,
                    "verified_task_ids": proofs,
                    "status": "disabled"
                    if fact["status"] == "disabled"
                    else "degraded"
                    if failure or fact["status"] == "degraded"
                    else fact["status"],
                },
            )
            return fact, True

    def _synchronize(self, actor, fact):
        if fact["status"] in {"degraded", "disabled"}:
            return self._suspend(actor, fact)
        content = self._content(fact["card"])
        if fact["successes"] and not fact.get("memory_id"):
            memory = self.service.features.create_memory(
                actor,
                {
                    "assistant_id": fact["assistant_id"],
                    "session_id": fact["session_id"],
                    "content": content,
                    "confidence": 0.6,
                    "source": {
                        "kind": "task",
                        "task_id": fact["source_task_id"],
                        "session_id": fact["session_id"],
                    },
                },
                key="learning-memory:" + fact["id"],
            )
            with self.store._transaction() as c:
                self.service.lock(c, actor, "learning:" + fact["id"])
                saved = self.store._get(c, FACTS, fact["id"], actor, write=True)
                if saved["status"] not in {"degraded", "disabled"}:
                    fact = self.store._update(c, saved, actor, {"memory_id": memory["id"]})
                else:
                    self.store._update(
                        c,
                        self.store._get(c, "assistant_memories", memory["id"], actor),
                        actor,
                        {"confidence": 0.0, "expires_at": utc_now()},
                    )
                    fact = saved
        if fact["verified_samples"] < 3 or fact["status"] in {"degraded", "disabled"} or fact.get("skill_id"):
            return fact
        result = self.evaluate(fact["card"])
        with self.store._transaction() as c:
            self.service.lock(c, actor, "learning:" + fact["id"])
            fact = self.store._get(c, FACTS, fact["id"], actor, write=True)
            if fact["status"] in {"degraded", "disabled"} or fact.get("skill_id"):
                return fact
            self._source(actor, fact, c=c)
            for task_id in fact["verified_task_ids"]:
                if not self._verified(c, actor, self.store._get(c, "tasks", task_id, actor)):
                    raise ConflictError("方法经验的正式验收来源已变化。")
            evaluation_id = self._id(actor, EVALUATIONS, [fact["id"], result["card_hash"]])
            if self._row(c, actor, EVALUATIONS, evaluation_id) is None:
                self.store._create(
                    c,
                    EVALUATIONS,
                    {"learning_id": fact["id"], **result},
                    actor,
                    "private",
                    None,
                    evaluation_id,
                )
            if not result["passed"]:
                fact = self.store._update(
                    c, fact, actor, {"status": "degraded", "evaluation_id": evaluation_id}
                )
                self._suspend_in_transaction(c, actor, fact)
                return fact
            evidence = canonical(
                {
                    "evaluation_id": evaluation_id,
                    "protocol": result["protocol"],
                    "card_hash": result["card_hash"],
                    "cases": result["cases"],
                    "scope": result["evaluation_scope"],
                }
            )
            version = self.service.features._skill_version(content, 1, {"passed": True, "evidence": evidence})
            refs = [{"kind": "task", "id": identifier} for identifier in fact["verified_task_ids"]]
            refs.append({"kind": "assistant_session", "id": fact["session_id"]})
            skill = self.store._create(
                c,
                "assistant_skills",
                {
                    "assistant_id": fact["assistant_id"],
                    "session_id": fact["session_id"],
                    "name": "安全方法卡 " + fact["card"]["tool"],
                    "versions": [version],
                    "active_version_id": version["id"],
                    "published_version_id": version["id"],
                    "publication_scope": "private",
                    "publication_history": [
                        {
                            "target_version_id": version["id"],
                            "scope": "private",
                            "published_at": utc_now(),
                            "evaluation_id": evaluation_id,
                        }
                    ],
                    "learning_id": fact["id"],
                    "source_refs": refs,
                },
                actor,
                "private",
                None,
                self._id(actor, "assistant_skills", fact["id"]),
            )
            return self.store._update(
                c,
                fact,
                actor,
                {"skill_id": skill["id"], "evaluation_id": evaluation_id, "status": "published_private"},
            )

    @staticmethod
    def evaluate(card):
        """A pure child process, without user code or inherited provider secrets."""
        encoded = canonical(card)
        expected = hashlib.sha256(encoded.encode()).hexdigest()
        environment = {
            key: value
            for key, value in os.environ.items()
            if key.upper() in {"SYSTEMROOT", "WINDIR", "TEMP", "TMP"}
        }
        try:
            run = subprocess.run(
                [sys.executable, "-I", "-S", str(Path(__file__).with_name("learning_eval.py"))],
                input=encoded,
                text=True,
                encoding="utf-8",
                capture_output=True,
                check=True,
                timeout=5,
                env=environment,
                cwd=Path(__file__).parent,
            )
            result = json.loads(run.stdout)
            if (
                result.get("card_hash") != expected
                or result.get("protocol") != "assistant_method_safety_eval_v1"
                or not isinstance(result.get("cases"), list)
                or not result["cases"]
            ):
                raise ValueError("Evaluator output does not bind the candidate")
            result["passed"] = bool(
                result.get("passed") and all(case.get("passed") is True for case in result["cases"])
            )
            return result
        except (subprocess.SubprocessError, OSError, ValueError):
            return {
                "card_hash": expected,
                "protocol": "assistant_method_safety_eval_v1",
                "passed": False,
                "cases": [{"name": "isolated_evaluator_completed", "passed": False}],
                "evaluation_scope": "方法卡结构、当前权限与回执恢复契约；不评价业务成功率",
            }

    def _suspend(self, actor, fact):
        with self.store._transaction() as c:
            self.service.lock(c, actor, "learning:" + fact["id"])
            fact = self.store._get(c, FACTS, fact["id"], actor, write=True)
            self._suspend_in_transaction(c, actor, fact)
            return fact

    def _suspend_in_transaction(self, c, actor, fact):
        if fact.get("memory_id"):
            memory = self.store._get(c, "assistant_memories", fact["memory_id"], actor, write=True)
            if not memory.get("expires_at"):
                self.store._update(c, memory, actor, {"confidence": 0.0, "expires_at": utc_now()})
        if fact.get("skill_id"):
            # Public reads must already reject this degraded fact. Cleanup is a
            # narrower internal action: find only its exact private materialized
            # skill and remove publication without reopening any content path.
            row = c.execute(
                "SELECT * FROM documents WHERE kind='assistant_skills' AND id=? AND tenant_id=? AND owner_id=?",
                (fact["skill_id"], actor.tenant_id, actor.user_id),
            ).fetchone()
            if row is None:
                return
            skill = self.store._document(row)
            if (
                skill.get("learning_id") != fact["id"]
                or skill.get("assistant_id") != fact["assistant_id"]
                or skill.get("session_id") != fact["session_id"]
                or skill["scope"] != "private"
            ):
                raise AccessError("方法技能的内部收尾绑定不一致。")
            if skill.get("published_version_id"):
                self.store._update(c, skill, actor, {"published_version_id": None})
            # A later explicit, reviewed team projection must also stop being
            # advertised after its source owner withdraws this exact method.
            self.service.features._hide_public(c, actor, skill["id"])
            public_id = hashlib.sha256((actor.tenant_id + skill["id"]).encode()).hexdigest()
            projection_row = c.execute(
                "SELECT * FROM documents WHERE kind='assistant_skill_public' AND id=? AND tenant_id=? AND owner_id=?",
                (public_id, actor.tenant_id, actor.user_id),
            ).fetchone()
            if projection_row:
                projection = self.store._document(projection_row)
                if (
                    projection.get("skill_id") != skill["id"]
                    or projection.get("assistant_id") != fact["assistant_id"]
                ):
                    raise AccessError("方法技能的公开投影绑定不一致。")
                # Merely making it private still leaves it visible to its owner;
                # list_skills could otherwise reintroduce it as a read-only copy.
                self.store._update(
                    c, projection, actor, {"published_version_id": None, "content": "", "evaluation": None}
                )

    def correct(self, actor, identifier, body, key):
        if (
            not isinstance(body, dict)
            or set(body) != {"version", "action", "reason"}
            or type(body["version"]) is not int
            or body["version"] < 1
            or body["action"] not in {"downrank", "disable"}
            or not isinstance(body["reason"], str)
            or not 1 <= len(body["reason"].strip()) <= 1000
            or not isinstance(key, str)
            or not 1 <= len(key) <= 200
        ):
            raise ValueError("纠正需要当前版本、降权或停用操作、简要原因及请求键。")
        correction_id = self._id(actor, CORRECTIONS, [identifier, key])
        with self.store._transaction() as c:
            self.service.lock(c, actor, "learning:" + identifier)
            actor = self.store._admit(c, actor)
            fact = self.store._get(c, FACTS, identifier, actor, write=True)
            if fact["owner_id"] != actor.user_id:
                raise AccessError("方法经验只允许原用户纠正。")
            self._source(actor, fact, c=c)
            old = self._row(c, actor, CORRECTIONS, correction_id)
            if old:
                if old["fingerprint"] != stable(body):
                    raise ConflictError("同一纠正请求键已用于其他内容。")
                return fact
            if fact["version"] != body["version"]:
                raise ConflictError("方法经验版本已变化，请重新加载。")
            self.store._create(
                c,
                CORRECTIONS,
                {
                    "learning_id": identifier,
                    "fingerprint": stable(body),
                    "action": body["action"],
                    "reason": body["reason"].strip(),
                },
                actor,
                "private",
                None,
                correction_id,
            )
            fact = self.store._update(
                c,
                fact,
                actor,
                {
                    "status": "disabled"
                    if body["action"] == "disable" or fact["status"] == "disabled"
                    else "degraded",
                    "corrections": fact["corrections"] + 1,
                },
            )
            self._suspend_in_transaction(c, actor, fact)
            return fact

    def safe_observe(self, actor, turn):
        try:
            result = self.observe(actor, turn)
            if result["items"] and result.get("changed"):
                self.service.emit(
                    actor,
                    turn["session_id"],
                    "assistant.learning",
                    {
                        "assistant_id": turn["assistant_id"],
                        "turn_id": turn["id"],
                        "learning_ids": [item["id"] for item in result["items"]],
                    },
                )
            return result
        except (AccessError, NotFoundError, ConflictError, ValueError, PlatformError):
            return {"items": []}
