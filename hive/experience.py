"""Ordinary worker lessons. Count independent, still-valid evidence, never model votes."""

import hashlib
import json
import time

from hive.access import lock_key
from hive.access import ReadProjection
from hive.access import authority_admission_guard, require_task_read
from hive.identity import active_principal, member_state
from hive.models import Lesson
from hive.retrieval import terms
from hive.store import AccessError, ConflictError

PROTOCOL = "ordinary_verified_lesson_v2"


def _digest(data):
    return hashlib.sha256(json.dumps(
        data, sort_keys=True, ensure_ascii=False, allow_nan=False, separators=(",", ":")
    ).encode()).hexdigest()


def _problem(task, artifact):
    lessons = artifact.get("lessons") or []
    if not lessons:
        return task["goal"]
    return "\n".join(dict.fromkeys(lesson["problem"].strip() for lesson in lessons))


def _applicability(task, artifact):
    criteria = list(task.get("acceptance", []))
    for lesson in artifact.get("lessons") or []:
        criteria.extend(lesson.get("conditions", []))
    return list(dict.fromkeys(criteria))


def _contract(task, artifact):
    # A typed problem can generalize across different monthly jobs or records. A bare
    # free-text summary cannot establish a common problem across unrelated goals.
    return _digest([bool(artifact.get("lessons")), " ".join(_problem(task, artifact).split()),
                    task.get("output_schema", {"type": "object"}),
                    sorted(set(task.get("acceptance", [])))])


def _legacy_id(store, user, task):
    old = hashlib.sha256(json.dumps({
        "goal": task["goal"].strip().casefold(), "schema": task.get("output_schema", {}),
    }, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
    return hashlib.sha256(store._json(
        [user.tenant_id, user.user_id, "memories", f"experience:{old}"]
    ).encode()).hexdigest()


def _method(artifact):
    lessons = artifact.get("lessons") or []
    solution = "\n".join(item["solution"] for item in lessons) if lessons else artifact.get("summary", "")
    if not isinstance(solution, str) or not solution.strip():
        raise ValueError("The experience source lacks a reusable verified conclusion.")
    return solution.strip(), lessons


def _proof(task, artifact):
    for raw in artifact.get("lessons") or []:
        lesson = Lesson.model_validate(raw)
        if not lesson.problem.strip() or not lesson.solution.strip():
            raise ValueError("A verified experience needs both a problem and a solution.")
    if (artifact.get("task_id") != task["id"] or artifact.get("status") != "verified"
            or task.get("is_verifier") or task.get("status") in {"cancelled", "failed"}
            or ((task.get("verified_artifact") or task.get("status") == "completed")
                and task.get("verified_artifact") != artifact["id"])
            or any(artifact.get(k, task.get(k, 1)) != task.get(k, 1) for k in ("goal_version", "policy_version"))
            or artifact.get("schema", task.get("output_schema")) != task.get("output_schema")
            or artifact.get("acceptance", task.get("acceptance", [])) != task.get("acceptance", [])):
        raise ValueError("Experience requires an artifact verified for the current task version.")
    return {
        "task_id": task["id"], "root_id": task.get("root_id") or task["id"],
        "input_digest": _digest([task["goal"], task.get("parent_id"), task.get("tool_scope"), task.get("grant_id")]),
        "goal_version": task.get("goal_version", 1), "policy_version": task.get("policy_version", 1),
        "contract": _contract(task, artifact),
        "artifact_id": artifact["id"], "artifact_version": artifact["version"],
    }


def _require_grant(grant):
    if grant.get("revoked") or (grant.get("expires_at") and grant["expires_at"] <= time.time()):
        raise AccessError("The source grant was revoked or expired.")


def _source(store, c, user, artifact_id, task_id=None):
    c = ReadProjection(c)
    artifact = store._get(c, "artifacts", artifact_id, user)
    task = store._get(c, "tasks", task_id or artifact["task_id"], user)
    require_task_read(store, c, user, task["id"])
    if artifact["owner_id"] != user.user_id or task["owner_id"] != user.user_id:
        raise AccessError("Experience requires a verified result from the same account and workspace.")
    if task.get("grant_id"):
        _require_grant(store._get(c, "grants", task["grant_id"], user))
    if "publication" in artifact:
        from hive.artifact_proofs import read_verified_artifact

        read_verified_artifact(store, c, user, task["id"], artifact_id)
    return task, artifact, _proof(task, artifact)


def _status(successes, failures):
    if failures >= 2:
        return "revoked"
    return "active" if successes >= 2 and successes > failures * 2 else "candidate"


def _facts(card):
    proofs = list(card["support"])
    for entry in card.get("evaluations", []):
        proofs.extend(entry["support"])
    return proofs


def _source_pairs(store, c, card, facts):
    """Read support in bounded batches from this snapshot, including grants for legacy cards."""
    owner, tenant = card["owner_id"], card["tenant_id"]
    c = ReadProjection(c)

    def fetch(kind, ids):
        if not ids:
            return {}
        result = {}
        rows = c.execute(
            "SELECT * FROM documents WHERE kind=? AND tenant_id=? AND id IN ("
            + ",".join("?" for _ in ids) + ")",
            (kind, tenant, *ids),
        )
        for row in rows:
            if row["owner_id"] != owner and (kind != "grants" or row["scope"] != "team"):
                raise AccessError("Experience source no longer valid.")
            result[row["id"]] = store._document(row)
        if len(result) != len(ids):
            raise AccessError("Experience evidence missing.")
        return result

    for offset in range(0, len(facts), 128):
        batch = facts[offset:offset + 128]
        tasks = fetch("tasks", {item["task_id"] for item in batch})
        artifacts = fetch("artifacts", {item["artifact_id"] for item in batch})
        grants = fetch("grants", {task["grant_id"] for task in tasks.values() if task.get("grant_id")})
        for grant in grants.values():
            _require_grant(grant)
        for item in batch:
            yield item, tasks[item["task_id"]], artifacts[item["artifact_id"]]


def _valid(store, c, card):
    """Validate a shared card without impersonating its author or exposing private sources."""
    owner = card["owner_id"]
    tenant = card["tenant_id"]
    state = member_state(store, c, tenant, owner)
    if (not state["enabled"] or state["status_version"] != card["owner_identity_version"]
            or not c.execute("SELECT id FROM users WHERE tenant_id=? AND id=?", (tenant, owner)).fetchone()):
        return False
    if card["fingerprint"] != _digest([PROTOCOL, card["contract"], card["solution"], card["lessons"]]):
        return False
    if (not card["support"] or card["source_task_id"] != card["support"][0]["task_id"]
            or card["source_task_ids"] != [item["task_id"] for item in card["support"]]
            or card["evidence"] != [item["artifact_id"] for item in card["support"]]):
        return False
    evaluations = card["evaluations"]
    if any(type(entry["passed"]) is not bool or not entry["support"]
           or entry["evidence"] != [item["artifact_id"] for item in entry["support"]] for entry in evaluations):
        return False
    successes = len(card["support"]) + sum(entry["passed"] is True for entry in evaluations)
    failures = sum(entry["passed"] is False for entry in evaluations)
    if (successes, failures, _status(successes, failures)) != (
        card["successes"], card["failures"], card["status"]
    ):
        return False

    roots = set()
    supporting = set(card["evidence"])
    for evaluation in evaluations:
        if evaluation["passed"]:
            supporting.update(evaluation["evidence"])
    for fact, task, artifact in _source_pairs(store, c, card, _facts(card)):
        if fact["root_id"] in roots or fact["contract"] != card["contract"]:
            return False
        roots.add(fact["root_id"])
        if (fact != _proof(task, artifact) or task.get("security_project_id")
                or task.get("enterprise_protection_protocol") or task.get("enterprise_delegation_id")):
            return False
        if fact["artifact_id"] in supporting and _method(artifact) != (card["solution"], card["lessons"]):
            return False
        if fact["task_id"] == card["source_task_id"] and (
            _problem(task, artifact) != card["problem"] or _applicability(task, artifact) != card["applicability"]
        ):
            return False
    return True


def _legacy_compatible(store, c, card, task):
    """Keep manual and domain cards intact. Old auto-cards also need independent live roots."""
    if (card.get("task_id") or not card.get("fingerprint") or not card.get("source_task_id")
            or card.get("success_protocol") is not None):
        return True
    if task and task.get("is_verifier"):
        return False
    owner, tenant = card["owner_id"], card["tenant_id"]
    sources, evidence = card["source_task_ids"], card["evidence"]
    if len(sources) != len(evidence) or len(sources) < 2 or not member_state(store, c, tenant, owner)["enabled"]:
        return False
    roots = set()
    contract = None
    facts = [{"task_id": key, "artifact_id": value} for key, value in zip(sources, evidence, strict=True)]
    for _, source, artifact in _source_pairs(store, c, card, facts):
        proof = _proof(source, artifact)
        contract = contract or proof["contract"]
        if (proof["root_id"] in roots or proof["contract"] != contract
                or task and proof["root_id"] == (task.get("root_id") or task["id"])
                or _method(artifact) != (card["solution"].strip(), card.get("lessons", []))):
            return False
        roots.add(proof["root_id"])
    return True


def compatible(store, c, card, task, features):
    """Run before SQL pagination stops, in the original read snapshot."""
    if task and task.get("scope") == "team" and card["scope"] != "team":
        return False
    try:
        if card.get("success_protocol") != PROTOCOL:
            return _legacy_compatible(store, c, card, task)
        # A reviewer must independently test a candidate. Its own lineage is not prior evidence.
        if task and (task.get("is_verifier") or any(
            proof["root_id"] == (task.get("root_id") or task["id"]) for proof in _facts(card)
        )):
            return False
        if task:
            words = terms(card["problem"])
            overlap = words.intersection(features)
            if len(overlap) < min(2, len(words)) or 2 * len(overlap) < len(words):
                return False
        return _valid(store, c, card)
    except (KeyError, TypeError, ValueError):
        # Never inject a partial, inaccessible or stale card. Later matches may still be valid.
        return False


def distill(store, user, task_id, artifact_id):
    with store._transaction() as c:
        authority_admission_guard(store, c, user.tenant_id)
        user = active_principal(store, c, user)
        task, artifact, proof = _source(store, c, user, artifact_id, task_id)
        solution, lessons = _method(artifact)
        # The old ID covered the complete goal. Never reactivate an explicitly withdrawn
        # method just because its new identity now separates contradictory solutions.
        legacy = c.execute("SELECT * FROM documents WHERE kind='memories' AND tenant_id=? AND owner_id=? AND id=?",
                           (user.tenant_id, user.user_id, _legacy_id(store, user, task))).fetchone()
        if legacy:
            old = store._document(legacy)
            if old.get("status") == "revoked" and old.get("solution", "").strip() == solution:
                return old
        fingerprint = _digest([PROTOCOL, proof["contract"], solution, lessons])
        identifier = hashlib.sha256(store._json(
            [user.tenant_id, user.user_id, "memories", f"experience:{fingerprint}"]
        ).encode()).hexdigest()
        lock_key(store, c, identifier)
        if not c.execute("SELECT id FROM documents WHERE kind='memories' AND id=?", (identifier,)).fetchone():
            payload = {
                "success_protocol": PROTOCOL, "owner_identity_version": user.identity_version,
                "fingerprint": fingerprint, "contract": proof["contract"], "support": [proof],
                "problem": _problem(task, artifact), "solution": solution, "lessons": lessons,
                "source_task_id": task_id, "source_task_ids": [task_id], "evidence": [artifact_id],
                "applicability": _applicability(task, artifact), "evaluations": [],
                "successes": 1, "failures": 0, "status": "candidate",
            }
            return store._create(c, "memories", payload, user, "private", None, identifier)
        card = store._get(c, "memories", identifier, user, write=True)
        if card["owner_id"] != user.user_id or card.get("success_protocol") != PROTOCOL:
            raise AccessError("Experience partition mismatch.")
        # Sharing a card is not consent to publish future private evidence.
        if card["status"] == "revoked" or card["scope"] != "private":
            return card
        if not _valid(store, c, card):
            raise ConflictError("The supporting evidence changed. Automatic reinforcement stopped.")
        if any(old["root_id"] == proof["root_id"] for old in _facts(card)):
            return card
        successes = card["successes"] + 1
        return store._update(c, card, user, {
            "support": [*card["support"], proof], "source_task_ids": [*card["source_task_ids"], task_id],
            "evidence": [*card["evidence"], artifact_id], "successes": successes,
            "status": _status(successes, card["failures"]),
        }, card["version"])


def evaluate(store, user, card_id, passed, evidence, note):
    if (type(passed) is not bool or not isinstance(evidence, list) or not evidence
            or any(not isinstance(item, str) or not item for item in evidence) or not isinstance(note, str)):
        raise ValueError("Feedback requires a boolean verdict and a list of independent artifact IDs.")
    with store._transaction() as c:
        authority_admission_guard(store, c, user.tenant_id)
        user = active_principal(store, c, user)
        lock_key(store, c, card_id)
        card = store._get(c, "memories", card_id, user, write=True)
        if card["owner_id"] != user.user_id or card.get("success_protocol") != PROTOCOL:
            raise AccessError("Only the experience owner can record feedback.")
        if card["status"] == "revoked":
            raise ValueError("This experience has been revoked")
        if not _valid(store, c, card):
            raise ConflictError("The supporting evidence changed. Verify it again.")
        used = {proof["root_id"] for proof in _facts(card)}
        support = []
        for identifier in evidence:
            task, artifact, proof = _source(store, c, user, identifier)
            if proof["root_id"] in used:
                raise ValueError("This root task already contributed evidence. It cannot vote twice.")
            if card["scope"] == "team" and (task["scope"] != "team" or artifact["scope"] != "team"):
                raise AccessError("Private feedback cannot be added to team experience.")
            if proof["contract"] != card["contract"] or (passed and _method(artifact) != (
                card["solution"], card["lessons"]
            )):
                raise ValueError("The task contract or verification method does not match this experience.")
            used.add(proof["root_id"])
            support.append(proof)
        entry = {"passed": passed, "evidence": evidence, "note": note, "support": support}
        successes, failures = card["successes"] + int(passed), card["failures"] + int(not passed)
        return store._update(c, card, user, {
            "evaluations": [*card["evaluations"], entry], "successes": successes, "failures": failures,
            "status": _status(successes, failures),
        }, card["version"])
