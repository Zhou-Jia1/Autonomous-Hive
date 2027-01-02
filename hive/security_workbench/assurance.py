"""Project-local graph projections, evidence gates and offline regression receipts.

Levels describe provenance, not vulnerability severity or successful exploitation.
L3 is limited to reverified deterministic payment samples; L4 is unavailable.
"""

from __future__ import annotations

from typing import Literal
from urllib.parse import urlsplit

from pydantic import Field, StrictInt, model_validator

from hive.store import AccessError, ConflictError

from .contracts import Contract
from .evidence import redact
from .repository import ASSETS, CHECKS, EVIDENCE, FINDINGS, RUNS, rows, stable
from .service import validated

GOALS = "security_goals"
SNAPSHOTS = "security_regression_snapshots"
COMPARISONS = "security_regression_comparisons"
VERIFICATIONS = "security_verification_results"
LEVELS = {"L1": 1, "L2": 2, "L3": 3, "L4": 4}
LIMITATIONS = [
    "离线投影只覆盖已记录资产、回执与证据，不代表完整攻击面或在线复测。",
    "主机仅按已录URL主机名归组，不进行DNS/IP探测或机器身份推断。",
    "L1为人工归档，L2为有原始证据的检查回执，L3仅限可重复核验的离线样本控制证明。",
    "未提供L4或真实利用证明；缺失记录不能解释为安全或修复。",
]


class Criterion(Contract):
    id: str = Field(min_length=1, max_length=100)
    description: str = Field(default="", max_length=2000)
    kind: Literal["evidence_present", "check_completed", "verification_proved"]
    asset_id: str | None = Field(default=None, min_length=1, max_length=200)
    check_id: str | None = Field(default=None, min_length=1, max_length=100)
    minimum_level: Literal["L1", "L2", "L3", "L4"] = "L1"

    @model_validator(mode="after")
    def executable(self):
        if self.kind != "evidence_present" and not self.check_id:
            raise ValueError("检查和验证条件必须指定check_id。")
        return self


class GoalCreate(Contract):
    title: str = Field(min_length=1, max_length=300)
    criteria: list[Criterion] = Field(min_length=1, max_length=100)
    run_id: str | None = Field(default=None, min_length=1, max_length=200)
    proof_ids: list[str] = Field(default_factory=list, max_length=200)

    @model_validator(mode="after")
    def unique_ids(self):
        if len({item.id for item in self.criteria}) != len(self.criteria):
            raise ValueError("目标条件id不能重复。")
        if any(not item or len(item) > 200 for item in self.proof_ids):
            raise ValueError("证明引用无效。")
        return self


class GoalPatch(Contract):
    version: StrictInt = Field(ge=1)
    title: str | None = Field(default=None, min_length=1, max_length=300)
    criteria: list[Criterion] | None = Field(default=None, min_length=1, max_length=100)
    proof_ids: list[str] | None = Field(default=None, max_length=200)


class Evaluate(Contract):
    version: StrictInt = Field(ge=1)


class SnapshotCreate(Contract):
    title: str = Field(default="离线回归基线", min_length=1, max_length=300)
    run_id: str | None = Field(default=None, min_length=1, max_length=200)


class SnapshotCompare(Contract):
    run_id: str | None = Field(default=None, min_length=1, max_length=200)


def _state(results):
    if all(row["status"] == "proved" for row in results):
        return "proved"
    return "blocked" if any(row["status"] == "blocked" for row in results) else "pending"


def _pick(item, names):
    return {name: item[name] for name in names if name in item}


class AssuranceService:
    def __init__(self, service):
        self.service, self.repo, self.store = service, service.repo, service.store

    def _resource(self, c, actor, kind, identifier, project_id=None):
        return self.service._resource(c, actor, kind, identifier, project_id)

    def _goal_refs(self, c, actor, project, data):
        run = self._resource(c, actor, RUNS, data["run_id"], project["id"]) if data.get("run_id") else None
        for criterion in data["criteria"]:
            if criterion.get("asset_id"):
                self._resource(c, actor, ASSETS, criterion["asset_id"], project["id"])
                if run and criterion["asset_id"] not in run["assets"]:
                    raise AccessError("目标条件资产不属于绑定运行。")
            if criterion["kind"] == "check_completed" and criterion["check_id"] not in (
                run["checks"] if run else project["allowed_checks"]
            ):
                raise AccessError("目标检查不属于项目或绑定运行。")
        for identifier in data["proof_ids"]:
            proof = self._resource(c, actor, EVIDENCE, identifier, project["id"])
            if run and proof.get("run_id") != run["id"]:
                raise AccessError("目标证明必须属于绑定运行。")

    def goals(self, actor, project_id):
        with self.repo.read() as c:
            self.service.project(actor, project_id, c=c)
            return rows(self.store, c, actor, GOALS, project_id)

    def create_goal(self, actor, project_id, body, key):
        data = validated(GoalCreate, body)
        with self.repo.transaction() as c:
            actor = self.repo.admit(c, actor)
            self.repo.lock(c, actor, "project:" + project_id)
            project = self.service.project(actor, project_id, c=c)
            command_id, replay = self.repo.command(c, actor, "goal.create", project_id, data, key)
            if replay:
                return self.service._replayed(c, actor, replay)
            self._goal_refs(c, actor, project, data)
            item = self.store._create(
                c,
                GOALS,
                {
                    **data,
                    "project_id": project_id,
                    "status": "pending",
                    "level": None,
                    "criterion_results": [],
                    "limitations": LIMITATIONS,
                },
                actor,
                "private",
                None,
            )
            self.repo.event(c, actor, project_id, "goal.created", {"goal_id": item["id"]})
            return self.service._done(c, actor, command_id, data, item, project_id)

    def update_goal(self, actor, goal_id, body, key):
        data = validated(GoalPatch, body)
        patch = GoalPatch.model_validate(body).model_dump(
            mode="json", exclude_unset=True, exclude={"version"}
        )
        if not patch or any(value is None for value in patch.values()):
            raise ValueError("请提供有效的目标变更。")
        with self.repo.transaction() as c:
            actor = self.repo.admit(c, actor)
            old = self._resource(c, actor, GOALS, goal_id)
            self.repo.lock(c, actor, "project:" + old["project_id"])
            self.repo.lock(c, actor, "goal:" + goal_id)
            old = self._resource(c, actor, GOALS, goal_id)
            command_id, replay = self.repo.command(c, actor, "goal.update", goal_id, data, key)
            if replay:
                return self.service._replayed(c, actor, replay)
            candidate = validated(GoalCreate, {**_pick(old, GoalCreate.model_fields), **patch})
            project = self.service.project(actor, old["project_id"], c=c)
            self._goal_refs(c, actor, project, candidate)
            item = self.store._update(
                c,
                old,
                actor,
                {
                    **candidate,
                    "status": "pending",
                    "level": None,
                    "criterion_results": [],
                },
                data["version"],
            )
            self.repo.event(
                c,
                actor,
                item["project_id"],
                "goal.updated",
                {
                    "goal_id": goal_id,
                    "version": item["version"],
                },
            )
            return self.service._done(c, actor, command_id, data, item, item["project_id"])

    def _current_receipts(self, c, actor, project_id, run=None):
        runs = {r["id"]: r for r in rows(self.store, c, actor, RUNS, project_id)}
        result = {}
        for receipt in rows(self.store, c, actor, CHECKS, project_id):
            source = runs.get(receipt.get("run_id"))
            if not source or (run and source["id"] != run["id"]):
                continue
            if (
                type(receipt.get("generation")) is not int
                or not 1 <= receipt["generation"] <= source.get("generation", 0)
                or receipt.get("asset_id") not in source["assets"]
                or receipt.get("check_id") not in source["checks"]
            ):
                continue
            result[receipt["asset_id"], receipt["check_id"]] = receipt
        return result

    def _artifact(self, c, actor, project_id, identifier, run=None, asset_id=None, check_id=None):
        proof = self._resource(c, actor, EVIDENCE, identifier, project_id)
        if (
            (run and proof.get("run_id") != run["id"])
            or (asset_id and proof.get("asset_id") != asset_id)
            or (check_id and proof.get("check_id") != check_id)
        ):
            return None
        # The archive verifies decryption and content digest, never a user-supplied level.
        self.service.archive.read(actor, proof["sha256"])
        return proof

    def _criterion(self, c, actor, goal, criterion, run):
        project_id = goal["project_id"]
        result = {
            "id": criterion["id"],
            "status": "pending",
            "level": None,
            "reason": "missing_recorded_evidence",
            "evidence_ids": [],
            "receipt_ids": [],
            "proof_scope": "recorded_evidence_only",
        }
        if criterion["minimum_level"] == "L4":
            return {**result, "status": "blocked", "reason": "L4_not_supported"}
        if criterion["minimum_level"] == "L3" and not (
            criterion["kind"] == "verification_proved" and criterion["check_id"] == "payment.hmac"
        ):
            return {**result, "status": "blocked", "reason": "L3_requires_reverified_offline_control"}
        receipts = self._current_receipts(c, actor, project_id, run)
        try:
            if criterion["kind"] == "evidence_present":
                levels = []
                for identifier in goal["proof_ids"]:
                    proof = self._artifact(
                        c,
                        actor,
                        project_id,
                        identifier,
                        run,
                        criterion.get("asset_id"),
                        criterion.get("check_id"),
                    )
                    if proof is None:
                        continue
                    linked = [
                        row
                        for row in receipts.values()
                        if identifier in row.get("evidence_ids", [])
                        and row["status"] in {"passed", "observed"}
                        and row["run_id"] == proof.get("run_id")
                        and row["asset_id"] == proof.get("asset_id")
                        and row["check_id"] == proof.get("check_id")
                    ]
                    levels.append(2 if linked else 1)
                    result["evidence_ids"].append(identifier)
                    result["receipt_ids"].extend(row["id"] for row in linked)
                achieved = max(levels, default=0)
            elif criterion["kind"] == "check_completed":
                assets = (
                    [criterion["asset_id"]]
                    if criterion.get("asset_id")
                    else run["assets"]
                    if run
                    else [a["id"] for a in rows(self.store, c, actor, ASSETS, project_id)]
                )
                checked = [receipts.get((identifier, criterion["check_id"])) for identifier in assets]
                if not assets:
                    return result
                if any(row and row["status"] in {"failed", "blocked"} for row in checked):
                    return {**result, "status": "blocked", "reason": "recorded_check_failed_or_blocked"}
                complete = True
                for receipt in checked:
                    if not receipt or receipt["status"] not in {"passed", "observed"}:
                        complete = False
                        continue
                    result["receipt_ids"].append(receipt["id"])
                    proofs = [
                        self._artifact(
                            c, actor, project_id, identifier, run, receipt["asset_id"], receipt["check_id"]
                        )
                        for identifier in receipt.get("evidence_ids", [])
                    ]
                    if not proofs or any(
                        proof is None or proof.get("run_id") != receipt["run_id"] for proof in proofs
                    ):
                        complete = False
                    result["evidence_ids"].extend(proof["id"] for proof in proofs if proof)
                achieved = 2 if complete else 0
            else:
                achieved = self._verification_level(c, actor, goal, criterion, run, result)
        except (ConflictError, OSError, ValueError, ImportError):
            return {**result, "status": "blocked", "reason": "evidence_archive_or_verification_unavailable"}
        result["evidence_ids"] = sorted(set(result["evidence_ids"]))
        result["receipt_ids"] = sorted(set(result["receipt_ids"]))
        result["level"] = f"L{achieved}" if achieved else None
        if achieved >= LEVELS[criterion["minimum_level"]]:
            result.update(status="proved", reason="recorded_criterion_satisfied")
        elif achieved:
            result["reason"] = "recorded_provenance_below_required_level"
        return result

    def _verification_level(self, c, actor, goal, criterion, run, result):
        receipts = rows(self.store, c, actor, VERIFICATIONS, goal["project_id"])
        if not receipts:
            return 0
        from .verification import VerificationService

        verifier = VerificationService(self.service)
        achieved = 0
        for receipt in receipts:
            if receipt.get("check_id") != criterion["check_id"]:
                continue
            if (
                receipt.get("origin") != "deterministic_offline_verification"
                or receipt.get("mode") != "offline"
                or not receipt.get("immutable")
                or receipt.get("status") != "verified_control"
            ):
                continue
            identifiers = receipt.get("evidence_ids", [])
            if not identifiers or (goal["proof_ids"] and not set(identifiers) <= set(goal["proof_ids"])):
                continue
            proofs = [
                self._artifact(c, actor, goal["project_id"], identifier, run, criterion.get("asset_id"))
                for identifier in identifiers
            ]
            if any(proof is None for proof in proofs) or not verifier.verify_receipt(c, actor, receipt):
                continue
            result["evidence_ids"].extend(identifiers)
            result["receipt_ids"].append(receipt["id"])
            level = 3 if criterion["check_id"] == "payment.hmac" else 2
            achieved = max(achieved, level)
            result["proof_scope"] = "offline_supplied_sample_only"
        return achieved

    def _evaluate(self, c, actor, goal, run=None):
        self.service.project(actor, goal["project_id"], c=c)
        if goal.get("run_id"):
            run = self._resource(c, actor, RUNS, goal["run_id"], goal["project_id"])
        elif run:
            run = self._resource(c, actor, RUNS, run["id"], goal["project_id"])
        criteria = [self._criterion(c, actor, goal, criterion, run) for criterion in goal["criteria"]]
        status = _state(criteria)
        return {
            "goal_id": goal["id"],
            "status": status,
            "level": min((row["level"] for row in criteria), key=lambda level: LEVELS[level])
            if status == "proved"
            else None,
            "criterion_results": criteria,
        }

    def evaluate_goal(self, actor, goal_id, body, key):
        data = validated(Evaluate, body)
        with self.repo.transaction() as c:
            actor = self.repo.admit(c, actor)
            goal = self._resource(c, actor, GOALS, goal_id)
            self.repo.lock(c, actor, "project:" + goal["project_id"])
            self.repo.lock(c, actor, "goal:" + goal_id)
            goal = self._resource(c, actor, GOALS, goal_id)
            command_id, replay = self.repo.command(c, actor, "goal.evaluate", goal_id, data, key)
            if replay:
                return self.service._replayed(c, actor, replay)
            if goal["version"] != data["version"]:
                raise ConflictError("目标版本已变化，请刷新后再验收。")
            result = self._evaluate(c, actor, goal)
            item = self.store._update(
                c, goal, actor, _pick(result, ("status", "level", "criterion_results")), data["version"]
            )
            self.repo.event(
                c,
                actor,
                goal["project_id"],
                "goal.evaluated",
                {
                    "goal_id": goal_id,
                    "status": item["status"],
                    "version": item["version"],
                },
            )
            return self.service._done(c, actor, command_id, data, item, goal["project_id"])

    def evaluate_run(self, c, actor, run):
        """Fresh read-only gate inside the worker's existing completion transaction."""
        current = self._resource(c, actor, RUNS, run["id"], run["project_id"])
        goals = [
            goal
            for goal in rows(self.store, c, actor, GOALS, current["project_id"])
            if not goal.get("run_id") or goal["run_id"] == current["id"]
        ]
        results = [self._evaluate(c, actor, goal, current) for goal in goals]
        return {"status": _state(results), "goals": results}

    def evaluate_project(self, c, actor, project_id):
        """Aggregate current project goals for a report with no selected run."""
        self.service.project(actor, project_id, c=c)
        results = [self._evaluate(c, actor, goal) for goal in rows(self.store, c, actor, GOALS, project_id)]
        return {"status": _state(results), "goals": results}

    def graph(self, actor, project_id):
        with self.repo.read() as c:
            project = self.service.project(actor, project_id, c=c)
            assets = rows(self.store, c, actor, ASSETS, project_id)
            runs = rows(self.store, c, actor, RUNS, project_id)
            checks = rows(self.store, c, actor, CHECKS, project_id)
            evidence = rows(self.store, c, actor, EVIDENCE, project_id)
            findings = rows(self.store, c, actor, FINDINGS, project_id)
            goals = rows(self.store, c, actor, GOALS, project_id)
            verifications = rows(self.store, c, actor, VERIFICATIONS, project_id)
            current = self._current_receipts(c, actor, project_id)
            checked_evidence = {
                identifier
                for row in current.values()
                if row["status"] in {"passed", "observed"}
                for identifier in row.get("evidence_ids", [])
            }
            asset_nodes = []
            for kind, documents, names in [
                ("asset", assets, ("asset_type", "label", "url", "source_id", "fixture_id")),
                ("check", checks, ("asset_id", "check_id", "run_id", "status", "generation")),
                (
                    "evidence",
                    evidence,
                    ("asset_id", "check_id", "run_id", "sha256", "size_bytes", "evidence_type"),
                ),
                (
                    "finding",
                    findings,
                    ("asset_id", "run_id", "classification", "severity", "status", "title"),
                ),
                ("verification", verifications, ("check_id", "status", "mode", "proof_scope", "origin")),
            ]:
                for doc in documents:
                    node = {"id": doc["id"], "type": kind, **redact(_pick(doc, names))}
                    if kind == "evidence":
                        node["level"] = "L2" if doc["id"] in checked_evidence else "L1"
                    asset_nodes.append(node)
            asset_ids = {node["id"] for node in asset_nodes}
            asset_edges = []

            def edge(edges, identifiers, source, target, kind):
                if source in identifiers and target in identifiers:
                    edges.append({"source": source, "target": target, "type": kind})

            for row in checks:
                edge(asset_edges, asset_ids, row.get("asset_id"), row["id"], "checked")
                for identifier in row.get("evidence_ids", []):
                    edge(asset_edges, asset_ids, row["id"], identifier, "evidence")
                for identifier in row.get("finding_ids", []):
                    edge(asset_edges, asset_ids, row["id"], identifier, "finding")
            for row in findings:
                for identifier in row.get("evidence_ids", []):
                    edge(asset_edges, asset_ids, row["id"], identifier, "supported_by")
            for row in verifications:
                for identifier in row.get("evidence_ids", []):
                    edge(asset_edges, asset_ids, row["id"], identifier, "verified_sample")
            for row in evidence:
                edge(asset_edges, asset_ids, row.get("asset_id"), row["id"], "captured_evidence")
            hosts = {}
            for row in assets:
                if row.get("asset_type") != "url":
                    continue
                parsed = urlsplit(row["url"])
                hostname = parsed.hostname.rstrip(".").lower()
                host = hosts.setdefault(
                    hostname,
                    {
                        "id": stable(project_id, "host", hostname),
                        "hostname": hostname,
                        "asset_ids": [],
                        "origins": set(),
                    },
                )
                host["asset_ids"].append(row["id"])
                host["origins"].add(f"{parsed.scheme}://{parsed.netloc}")
            for host in hosts.values():
                host["asset_ids"] = sorted(host["asset_ids"])
                host["origins"] = sorted(host["origins"])
                host["asset_count"] = len(host["asset_ids"])
            run_ids = {row["id"] for row in runs}
            tasks = [
                row
                for row in rows(self.store, c, actor, "tasks")
                if row.get("security_project_id") == project_id and row.get("security_run_id") in run_ids
            ]
            task_nodes = [
                {"id": row["id"], "type": "run", **_pick(row, ("status", "generation", "execution"))}
                for row in runs
            ]
            task_nodes += [
                {
                    "id": row["id"],
                    "type": "task",
                    **redact(
                        _pick(
                            row,
                            (
                                "status",
                                "title",
                                "parent_id",
                                "root_id",
                                "security_run_id",
                                "security_generation",
                            ),
                        )
                    ),
                }
                for row in tasks
            ]
            task_nodes += [
                {"id": row["id"], "type": "goal", **redact(_pick(row, ("title", "status", "level")))}
                for row in goals
            ]
            task_nodes += [
                node for node in asset_nodes if node["type"] in {"check", "evidence", "verification"}
            ]
            task_ids = {row["id"] for row in task_nodes}
            task_edges = []
            for row in runs:
                edge(task_edges, task_ids, row["id"], row["task_id"], "native_root")
                edge(task_edges, task_ids, row.get("retest_of"), row["id"], "retest")
            for row in tasks:
                edge(task_edges, task_ids, row.get("parent_id"), row["id"], "child")
            for row in checks:
                edge(task_edges, task_ids, row.get("run_id"), row["id"], "receipt")
                for identifier in row.get("evidence_ids", []):
                    edge(task_edges, task_ids, row["id"], identifier, "evidence")
            for row in goals:
                edge(task_edges, task_ids, row.get("run_id"), row["id"], "criterion")
                for identifier in row.get("proof_ids", []):
                    edge(task_edges, task_ids, row["id"], identifier, "proof_reference")
            for row in evidence:
                edge(task_edges, task_ids, row.get("run_id"), row["id"], "captured_evidence")
            for row in verifications:
                for identifier in row.get("evidence_ids", []):
                    edge(task_edges, task_ids, row["id"], identifier, "verified_sample")
            ordered = lambda nodes, edges: {
                "nodes": sorted(nodes, key=lambda row: (row["type"], row["id"])),
                "edges": sorted(edges, key=lambda row: (row["type"], row["source"], row["target"])),
            }
            return {
                "project_id": project_id,
                "asset_graph": ordered(asset_nodes, asset_edges),
                "task_graph": ordered(task_nodes, task_edges),
                "hosts": [hosts[name] for name in sorted(hosts)],
                "coverage": self.service._coverage(c, actor, project),
                "limitations": LIMITATIONS,
            }

    def _snapshot(self, c, actor, project_id, run_id):
        run = self._resource(c, actor, RUNS, run_id, project_id) if run_id else None
        checks = self._current_receipts(c, actor, project_id, run)
        saved = []
        for key, receipt in sorted(checks.items()):
            proofs = []
            for identifier in receipt.get("evidence_ids", []):
                proof = self._resource(c, actor, EVIDENCE, identifier, project_id)
                try:
                    self.service.archive.read(actor, proof["sha256"])
                    available = True
                except (ConflictError, OSError, ValueError):
                    available = False
                proofs.append({**_pick(proof, ("id", "sha256", "size_bytes")), "available": available})
            saved.append(
                {
                    **_pick(
                        receipt,
                        (
                            "id",
                            "run_id",
                            "generation",
                            "asset_id",
                            "check_id",
                            "status",
                            "evidence_ids",
                            "finding_ids",
                        ),
                    ),
                    "evidence": proofs,
                }
            )
        findings = [
            redact(
                _pick(
                    row,
                    (
                        "id",
                        "version",
                        "fingerprint",
                        "run_id",
                        "asset_id",
                        "check_id",
                        "title",
                        "classification",
                        "severity",
                        "status",
                        "evidence_ids",
                        "origin",
                    ),
                )
            )
            for row in rows(self.store, c, actor, FINDINGS, project_id)
            if not run or row.get("run_id") == run["id"]
        ]
        return {
            "project_id": project_id,
            "run_id": run_id,
            "checks": saved,
            "findings": sorted(findings, key=lambda row: row["id"]),
        }

    def create_regression(self, actor, project_id, body, key):
        data = validated(SnapshotCreate, body)
        with self.repo.transaction() as c:
            actor = self.repo.admit(c, actor)
            self.repo.lock(c, actor, "project:" + project_id)
            self.service.project(actor, project_id, c=c)
            command_id, replay = self.repo.command(c, actor, "regression.create", project_id, data, key)
            if replay:
                return self.service._replayed(c, actor, replay)
            snapshot = self._snapshot(c, actor, project_id, data["run_id"])
            item = self.store._create(
                c,
                SNAPSHOTS,
                {
                    **data,
                    "project_id": project_id,
                    "snapshot": snapshot,
                    "sha256": stable(snapshot),
                    "immutable": True,
                    "offline": True,
                    "limitations": LIMITATIONS,
                },
                actor,
                "private",
                None,
            )
            self.repo.event(c, actor, project_id, "regression.created", {"snapshot_id": item["id"]})
            return self.service._done(c, actor, command_id, data, item, project_id)

    def compare_regression(self, actor, snapshot_id, body, key):
        data = validated(SnapshotCompare, body)
        with self.repo.transaction() as c:
            actor = self.repo.admit(c, actor)
            baseline = self._resource(c, actor, SNAPSHOTS, snapshot_id)
            project_id = baseline["project_id"]
            self.repo.lock(c, actor, "project:" + project_id)
            self.service.project(actor, project_id, c=c)
            command_id, replay = self.repo.command(c, actor, "regression.compare", snapshot_id, data, key)
            if replay:
                return self.service._replayed(c, actor, replay)
            if stable(baseline["snapshot"]) != baseline["sha256"]:
                raise ConflictError("回归基线摘要不匹配。")
            current = self._snapshot(c, actor, project_id, data["run_id"])
            pair = lambda row: (row["asset_id"], row["check_id"])
            before = {pair(row): row for row in baseline["snapshot"]["checks"]}
            after = {pair(row): row for row in current["checks"]}
            check_changes = []
            for target in sorted(before.keys() | after.keys()):
                old, new = before.get(target), after.get(target)
                if (
                    not old
                    or not new
                    or any(
                        not row["evidence"]
                        or row["status"] not in {"passed", "observed", "failed"}
                        or any(not proof["available"] for proof in row["evidence"])
                        for row in (old, new)
                    )
                ):
                    status = "unknown" if old else "new_record"
                elif old["status"] != new["status"]:
                    status = "status_changed"
                elif [p["sha256"] for p in old["evidence"]] != [p["sha256"] for p in new["evidence"]]:
                    status = "evidence_changed"
                else:
                    status = "unchanged"
                check_changes.append(
                    {
                        "asset_id": target[0],
                        "check_id": target[1],
                        "status": status,
                        "baseline": old,
                        "current": new,
                    }
                )
            before = {row["id"]: row for row in baseline["snapshot"]["findings"]}
            after = {row["id"]: row for row in current["findings"]}
            finding_changes = []
            for identifier in sorted(before.keys() | after.keys()):
                old, new = before.get(identifier), after.get(identifier)
                status = (
                    "unknown"
                    if not new
                    else "new_record"
                    if not old
                    else "unchanged"
                    if old == new
                    else "metadata_changed"
                )
                finding_changes.append(
                    {
                        "finding_id": identifier,
                        "status": status,
                        "baseline": old,
                        "current": new,
                        "verified_fixed": False,
                    }
                )
            summary = {
                name: sum(row["status"] == name for row in check_changes + finding_changes)
                for name in (
                    "unchanged",
                    "unknown",
                    "new_record",
                    "metadata_changed",
                    "status_changed",
                    "evidence_changed",
                )
            }
            fields = {
                "project_id": project_id,
                "baseline_id": snapshot_id,
                "run_id": data["run_id"],
                "current_snapshot": current,
                "check_changes": check_changes,
                "finding_changes": finding_changes,
                "summary": summary,
                "offline": True,
                "immutable": True,
                "limitations": LIMITATIONS,
            }
            item = self.store._create(
                c, COMPARISONS, {**fields, "sha256": stable(fields)}, actor, "private", None
            )
            self.repo.event(
                c,
                actor,
                project_id,
                "regression.compared",
                {
                    "snapshot_id": snapshot_id,
                    "comparison_id": item["id"],
                    "summary": summary,
                },
            )
            return self.service._done(c, actor, command_id, data, item, project_id)
