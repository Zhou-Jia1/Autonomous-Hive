"""Re-evaluate recorded outcomes without running a model, tool or replayed side effect."""

from __future__ import annotations

import json
from collections import Counter
from decimal import Decimal, localcontext

from pydantic import Field, model_validator

from hive.mission_replay import mission_replay
from hive.models import Contract
from hive.run_budget import amount_string, summary
from hive.store import ConflictError, NotFoundError


class ReplayCheck(Contract):
    baseline_id: str | None = Field(default=None, min_length=1, max_length=160)
    max_tokens: int | None = Field(default=None, ge=0, strict=True)
    max_steps: int | None = Field(default=None, ge=0, strict=True)
    min_evidence: int = Field(default=0, ge=0, strict=True)
    max_refutations: int | None = Field(default=None, ge=0, strict=True)
    expected: dict[str, str | int | float | bool | None] = Field(default_factory=dict, max_length=64)
    fail_on_token_increase: bool = False

    @model_validator(mode="after")
    def bounded_expectations(self):
        if self.fail_on_token_increase and not self.baseline_id:
            raise ValueError("A baseline is required for the token regression gate")
        if len(json.dumps(self.expected, allow_nan=False).encode()) > 8192:
            raise ValueError("Expected field values are too large")
        return self


def _replay(store, user, identifier):
    """Follow one pinned event boundary. Don't derive consensus from tentative votes."""
    counts = Counter()
    params = {}
    while True:
        page = mission_replay(store, user, identifier, limit=100, **params)
        counts["skipped"] += page["skipped"]
        for frame in page["frames"]:
            counts["frames"] += 1
            if frame["kind"] == "critique":
                counts["reviews"] += 1
                if frame["stance"] == "refute":
                    counts["refutations"] += 1
            if frame["kind"] == "decision":
                counts[frame["outcome"]] += 1
        if page["next_after"] is None:
            break
        params = {"through": page["through"], "snapshot": page["snapshot"], "after": page["next_after"]}
    return {
        key: counts[key] for key in ("frames", "skipped", "reviews", "refutations", "approved", "rejected")
    }


def _run(store, user, identifier, check, proof_reader):
    initial = store.get("tasks", identifier, user)
    if initial.get("parent_id") or initial.get("execution_engine") or initial.get("chat_phase") == "dialog":
        raise ValueError("Evaluate a native root run with an independently verified deliverable")
    replay = _replay(store, user, identifier) if initial["mode"] == "colony" else None
    with store._read_snapshot() as c:
        task = store._get(c, "tasks", identifier, user)
        if task["version"] != initial["version"]:
            raise ConflictError("Run changed during evaluation. Try again.")
        proof, evidence = None, []
        if task["status"] == "completed" and task.get("verified_artifact"):
            try:
                proof = proof_reader(store, c, user, identifier, task["verified_artifact"])
                evidence = store._get(c, "artifacts", proof.artifact_id, user).get("evidence", [])
            except (ConflictError, NotFoundError):
                proof = None
        budget = summary(task)
        output = proof.output if proof else {}
        tests = {
            "verified_delivery": proof is not None,
            "evidence": len(set(evidence)) >= check.min_evidence,
            "reservations_settled": budget["tokens"]["reserved"] == 0,
        }
        if budget["cost"]:
            tests["cost_within_limit"] = budget["cost"]["overrun"] == "0"
        if budget["tokens"]["limit"] is not None:
            tests["tokens_within_limit"] = budget["tokens"]["used"] <= budget["tokens"]["limit"]
        if replay is not None:
            tests["replay_intact"] = replay["skipped"] == 0 and replay["approved"] == 1
        if check.max_refutations is not None:
            tests["refutations"] = replay is not None and replay["refutations"] <= check.max_refutations
        if check.max_tokens is not None:
            tests["tokens"] = budget["tokens"]["used"] <= check.max_tokens
        steps = task.get("total_steps_used", 0)
        if check.max_steps is not None:
            tests["steps"] = steps <= check.max_steps
        if check.expected:
            tests["expected_fields"] = isinstance(output, dict) and all(
                key in output and type(output[key]) is type(value) and output[key] == value
                for key, value in check.expected.items()
            )
        # Compare the same goal and acceptance contract, without returning their contents.
        materials = []
        rows = c.execute(
            "SELECT id FROM documents WHERE kind='materials' AND tenant_id=? AND task_id=?",
            (user.tenant_id, identifier),
        )
        for row in list(rows):
            item = store._get(c, "materials", row["id"], user)
            materials.append((item.get("name", ""), item.get("sha256") or item["id"]))
        # JSON keeps boolean, number and string constraints distinct. An attachment
        # revision is part of the input, even when the goal text stays the same.
        contract = json.dumps(
            [
                task.get("goal"),
                task.get("acceptance", []),
                task.get("output_schema", {}),
                task.get("knowledge_source_ids"),
                task.get("workflow_id"),
                sorted(materials),
            ],
            sort_keys=True,
            allow_nan=False,
        )
        return (
            {
                "id": identifier,
                "version": task["version"],
                "status": task["status"],
                "mode": task["mode"],
                "passed": all(tests.values()),
                "checks": tests,
                "metrics": {
                    "tokens": budget["tokens"]["used"],
                    "steps": steps,
                    "evidence": len(set(evidence)),
                    "specialist_handoffs": len(task.get("handoff_fingerprints", [])),
                },
                "cost": budget["cost"],
                "replay": replay,
            },
            contract,
            proof.output_digest if proof else None,
        )


def evaluate(store, user, identifier, check, proof_reader):
    if identifier == check.baseline_id:
        raise ValueError("Select a different baseline run")
    run, contract, digest = _run(store, user, identifier, check, proof_reader)
    result = {"schema": "hive.eval.v1", "run": run, "passed": run["passed"]}
    if check.baseline_id:
        baseline, previous, prior_digest = _run(store, user, check.baseline_id, check, proof_reader)
        comparable = contract == previous
        delta = (
            {key: value - baseline["metrics"][key] for key, value in run["metrics"].items()}
            if comparable
            else None
        )
        result.update(
            baseline=baseline,
            comparable=comparable,
            delta=delta,
            same_output=digest == prior_digest if comparable and digest and prior_digest else None,
        )
        result["passed"] &= comparable and baseline["checks"]["verified_delivery"]
        result["cost_delta"] = None
        if (
            comparable
            and digest
            and prior_digest
            and run["cost"]
            and baseline["cost"]
            and run["cost"]["currency"] == baseline["cost"]["currency"]
            and run["checks"]["reservations_settled"]
            and baseline["checks"]["reservations_settled"]
        ):
            with localcontext() as ctx:
                ctx.prec = 56
                result["cost_delta"] = {
                    "currency": run["cost"]["currency"],
                    "basis": "configured_rates",
                    "amount": amount_string(Decimal(run["cost"]["used"]) - Decimal(baseline["cost"]["used"])),
                }
        if check.fail_on_token_increase:
            result["passed"] &= bool(
                comparable and baseline["checks"]["verified_delivery"] and delta["tokens"] <= 0
            )
    # Cross-run checks must not leak a stale projection after a revocation.
    with store._read_snapshot() as c:
        for row in (run, result.get("baseline")):
            if row and store._get(c, "tasks", row["id"], user)["version"] != row["version"]:
                raise ConflictError("Run changed during evaluation. Try again.")
    return result
