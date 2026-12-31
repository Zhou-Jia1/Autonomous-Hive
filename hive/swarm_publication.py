"""Native colony provenance and atomic publication; historical labels are not proof.

Cell events witness an actual live agent turn in the cell transaction. Subsequent
reads verify those events and the original contribution, not today's agent roster.
The candidate fixes its quorum policy; each actual vote fixes its own weight.
"""
import hashlib
import json
import math
import time
from copy import deepcopy

from jsonschema import validate

from hive.colony import vote_weight
from hive.comb import CANDIDATE, CELLS, CRITIQUE, FINDING, QUESTION, quorum_for, tally, verdict
from hive.artifact_proofs import (
    PROTOCOL,
    SWARM,
    publication_basis,
    record_publication,
    task_input_digest,
)
from hive.access import stable_id
from hive.access import ReadProjection
from hive.access import (
    EVENT_TAG,
    MARKER,
    POINTER,
    ROOT_FIELD,
    TAG_FIELDS,
    authority_mutation_guard,
)
from hive.identity import active_principal
from hive.models import Contribution
from hive.store import AccessError, ConflictError, NotFoundError, utc_now

CELL_PROTOCOL = "swarm_cell_v1"
SEED_PROTOCOL = "swarm_seed_v1"
INPUT_PROTOCOL = "swarm_input_contract_v1"
CELL_EVENT = "colony.cell.recorded"
QUORUM_PROTOCOL = "swarm_quorum_policy_v1"
CLOSED_REVIEW_STATES = frozenset({"refuted", "superseded", "committed"})
_CELL_MUTABLE = {"status", "pheromone", "pheromone_t", "version", "updated_at"}
_CONTRIBUTION_MUTABLE = {"status", "error", "version", "updated_at"}


class ReviewWindowClosed(ConflictError):
    """An admitted review lost a race with the closure of the same candidate revision."""


def _same(left, right):
    return stable_id(left) == stable_id(right)


def cell_content(cell):
    return {key: value for key, value in cell.items() if key not in _CELL_MUTABLE}


def contribution_content(record):
    return {key: value for key, value in record.items() if key not in _CONTRIBUTION_MUTABLE}


def current_cells(task, cells):
    """Legacy cells remain stored and visible to history, never current inference."""
    if any(type(task.get(key)) is not int or task[key] <= 0 for key in ("goal_version", "policy_version")):
        return []
    digest = task_input_digest(task)
    return [cell for cell in cells
        if cell.get("cell_protocol") in {CELL_PROTOCOL, SEED_PROTOCOL}
        and type(cell.get("goal_version")) is int and type(cell.get("policy_version")) is int
        and cell["goal_version"] == task.get("goal_version")
        and cell["policy_version"] == task.get("policy_version")
        and cell.get("task_input_digest") == digest and cell.get("task_id") == task["id"]
        and cell.get("scope") == task.get("scope") and cell.get("owner_id") == task.get("owner_id")
        and all(cell.get(key) == task.get(key) for key in TAG_FIELDS)]


def validated_cells(store, user, task, cells):
    result = []
    with store._read_snapshot() as c:
        for cell in current_cells(task, cells):
            try:
                _validate_cell(store, c, user, task, cell)
            except (ConflictError, NotFoundError, KeyError, TypeError, ValueError):
                # A damaged historical handoff stays inspectable in raw history
                # without contaminating the current model's working context.
                continue
            result.append(cell)
    return result


def _live(runtime, c, user, snapshot):
    store = runtime.store
    authority_mutation_guard(store, c, user)
    user = active_principal(store, c, user)
    task = store._get(c, "tasks", snapshot["id"], user, write=True)
    if (any(type(task.get(key)) is not int or task[key] <= 0 for key in ("goal_version", "policy_version"))
            or task["owner_id"] != user.user_id or task["status"] != "running" or task.get("mode") != "colony"
            or not runtime.same_execution_generation(task, snapshot)
            or task_input_digest(task) != task_input_digest(snapshot)):
        raise ConflictError("The original goal, policy or lease changed.")
    if task.get("grant_id"):
        grant = store._get(c, "grants", task["grant_id"], user)
        if grant.get("revoked") or (grant.get("expires_at") is not None and grant["expires_at"] <= time.time()):
            raise AccessError("The original swarm authorization was revoked or expired.")
    return user, task


def _turn(runtime, c, user, task, agent_id, turn_id, record):
    row = c.execute("SELECT * FROM documents WHERE kind=? AND tenant_id=? AND id=?",
        ("agents", user.tenant_id, agent_id)).fetchone()
    if row is None:
        raise ConflictError("Original worker not found.")
    agent = runtime.store._document(row)
    if (not turn_id or agent.get("turn_id") != turn_id or agent.get("mission_id") != task["id"]
            or agent.get("lease_until", 0) <= time.time() or agent.get("paused") or agent.get("retired")):
        raise ConflictError("The original worker turn stopped or was superseded.")
    record = runtime.store._get(c, "contributions", record["id"], user)
    if (record.get("input_contract_protocol") != INPUT_PROTOCOL
            or record.get("task_input_digest") != task_input_digest(task)
            or record["task_id"] != task["id"] or record["owner_id"] != user.user_id
            or record["scope"] != task["scope"]
            or record.get("status") not in {"recorded", "applied"}
            or record.get("agent_id") != agent_id or record.get("turn_id") != turn_id
            or record.get("work") != agent.get("work") or record.get("focus_id") != agent.get("focus_id")
            or type(record.get("goal_version")) is not int or record["goal_version"] != task["goal_version"]
            or type(record.get("policy_version")) is not int or record["policy_version"] != task["policy_version"]):
        raise ConflictError("The blackboard handoff lacks a worker contribution for the current goal.")
    Contribution.model_validate(record["contribution"])
    return agent, record


def quorum_snapshot(task):
    explicit, maximum, used = task.get("quorum"), task.get("max_steps", 60), task.get("total_steps_used", 0)
    if ((explicit is not None and (type(explicit) is not int or explicit <= 0))
            or type(maximum) is not int or maximum <= 0 or type(used) is not int or used < 0):
        raise ConflictError("The swarm candidate lacks valid step and quorum records.")
    return {"protocol": QUORUM_PROTOCOL, "configured_quorum": explicit,
        "acceptance_digest": stable_id(task.get("acceptance", [])), "has_acceptance": bool(task.get("acceptance")),
        "max_steps": maximum, "total_steps_used": used, "effective_quorum": quorum_for(task)}


def _quorum(snapshot, task):
    if not isinstance(snapshot, dict) or snapshot.get("protocol") != QUORUM_PROTOCOL:
        raise ConflictError("The candidate is missing the quorum snapshot from creation.")
    source = {"quorum": snapshot["configured_quorum"], "max_steps": snapshot["max_steps"],
        "total_steps_used": snapshot["total_steps_used"], "acceptance": task.get("acceptance", [])}
    if not _same(snapshot, quorum_snapshot(source)):
        raise ConflictError("The quorum snapshot does not match the budget record.")
    return snapshot["effective_quorum"]


def _cell_event(store, c, user, cell):
    record = cell.get("contribution_id")
    payload = {"protocol": cell["cell_protocol"], "cell_id": cell["id"], "cell_digest": stable_id(cell_content(cell)),
        "contribution_id": record, "contribution_digest": cell.get("contribution_digest"),
        "turn_proof_digest": stable_id(cell.get("turn_proof")), "task_input_digest": cell["task_input_digest"]}
    store._event(c, user, cell["task_id"], CELL_EVENT, payload, scope=cell["scope"], owner_id=cell["owner_id"],
        source_kind=CELLS, source_id=cell["id"])


def seed(runtime, user, snapshot):
    """A new native key never relabels a legacy seed as current provenance."""
    store = runtime.store
    with store._transaction() as c:
        user, task = _live(runtime, c, user, snapshot)
        digest = task_input_digest(task)
        identifier = hashlib.sha256(store._json([user.tenant_id, user.user_id, CELLS,
            f"colony-root-v1:{task['id']}:{task['scope']}:{task.get(POINTER)}:{digest}"]).encode()).hexdigest()
        row = c.execute("SELECT id FROM documents WHERE kind=? AND id=?", (CELLS, identifier)).fetchone()
        if row:
            return store._get(c, CELLS, identifier, user)
        cell = store._create(c, CELLS, {"type": QUESTION, "text": task["goal"][:4000], "nature": "research",
            "status": "open", "parent_id": None, "author_id": None, "author_handle": "mission",
            "author_caste": "orchestrator", "pheromone": 2.0, "pheromone_t": time.time(),
            "cell_protocol": SEED_PROTOCOL, "goal_version": task["goal_version"],
            "policy_version": task["policy_version"], "task_input_digest": digest}, user, task["scope"], task["id"], identifier)
        _cell_event(store, c, user, cell)
        return cell


def create_cell(runtime, user, snapshot, agent_id, turn_id, record, data, key, *, index=0):
    store = runtime.store
    with store._transaction() as c:
        user, task = _live(runtime, c, user, snapshot)
        agent, record = _turn(runtime, c, user, task, agent_id, turn_id, record)
        data = deepcopy(data)
        body = record["contribution"]
        for field, expected_type in (("parent_id", QUESTION), ("question_id", QUESTION), ("derived_from", CANDIDATE)):
            if data.get(field):
                reference = store._get(c, CELLS, data[field], user)
                _validate_cell(store, c, user, task, reference)
                if reference["type"] != expected_type:
                    raise ConflictError("Blackboard link type does not match the work performed.")
        for identifier in data.get("builds_on", []):
            _validate_cell(store, c, user, task, store._get(c, CELLS, identifier, user))
        if data["type"] == CANDIDATE:
            if body["action"] not in {"propose", "refine"}:
                raise ConflictError("A candidate requires a proposal or revision from a worker.")
            data["quorum_snapshot"] = quorum_snapshot(task)
        if data["type"] == CRITIQUE:
            candidate = store._get(c, CELLS, data["candidate_id"], user, write=True)
            _validate_cell(store, c, user, task, candidate)
            if (candidate not in current_cells(task, [candidate]) or candidate["type"] != CANDIDATE
                    or body.get("action") != "critique" or record.get("work") != "evaluate"
                    or record.get("focus_id") != candidate["id"]
                    or data.get("candidate_revision") != candidate.get("revision", 1)):
                raise ConflictError("Review does not match the current candidate or version.")
            if candidate["author_id"] == agent_id:
                raise ConflictError("Workers cannot vote for their own candidates.")
            rows = c.execute("SELECT * FROM documents WHERE kind=? AND tenant_id=? AND task_id=?",
                (CELLS, user.tenant_id, task["id"]))
            if any(cell.get("type") == CRITIQUE and cell.get("candidate_id") == candidate["id"]
                    and cell.get("author_id") == agent_id for cell in (store._document(r) for r in rows)):
                raise ConflictError("This worker has already voted on this candidate.")
            # The original contribution, agent lease, scope, candidate, generation
            # and reviewer are all validated first. A late vote cannot reopen it.
            if candidate["status"] in CLOSED_REVIEW_STATES:
                raise ReviewWindowClosed("Review closed. This feedback did not count toward the vote.")
            if candidate["status"] != "open":
                raise ConflictError("Candidate unavailable for review.")
            data["vote_snapshot"] = {"weight": vote_weight(agent), "reputation": deepcopy(agent.get("reputation") or {}),
                "quorum_digest": stable_id(candidate["quorum_snapshot"])}
        data.update(cell_protocol=CELL_PROTOCOL, contribution_id=record["id"], contribution_index=index,
            contribution_digest=stable_id(contribution_content(record)), goal_version=task["goal_version"],
            policy_version=task["policy_version"], task_input_digest=task_input_digest(task),
            turn_proof={"agent_id": agent_id, "turn_id": turn_id, "mission_id": task["id"],
                "work": agent["work"], "focus_id": agent.get("focus_id"), "agent_version": agent["version"],
                "lease_until": agent["lease_until"], "recorded_at": time.time(),
                "identity_version": user.identity_version, "task_lease_epoch": task.get("lease_epoch", 0)})
        identifier = hashlib.sha256(store._json([user.tenant_id, user.user_id, CELLS, key]).encode()).hexdigest()
        if c.execute("SELECT id FROM documents WHERE kind=? AND id=?", (CELLS, identifier)).fetchone():
            return store._get(c, CELLS, identifier, user), False
        cell = store._create(c, CELLS, data, user, task["scope"], task["id"], identifier)
        _validate_cell(store, c, user, task, cell, require_event=False)
        _cell_event(store, c, user, cell)
        return cell, True


def update_cell(runtime, user, snapshot, agent_id, turn_id, record, identifier, change):
    store = runtime.store
    with store._transaction() as c:
        user, task = _live(runtime, c, user, snapshot)
        _turn(runtime, c, user, task, agent_id, turn_id, record)
        cell = store._get(c, CELLS, identifier, user, write=True)
        if cell not in current_cells(task, [cell]):
            raise ConflictError("The current turn cannot modify the blackboard for a previous goal.")
        changes = change(cell)
        if set(changes) - {"status", "pheromone", "pheromone_t"}:
            raise ConflictError("Blackboard entries cannot be rewritten after handoff.")
        return store._update(c, cell, user, changes, cell["version"]) if changes else cell


def _get(store, c, kind, identifier, user):
    return store._get(ReadProjection(c), kind, identifier, user)


def _validate_cell(store, c, user, task, cell, *, require_event=True):
    if (cell not in current_cells(task, [cell]) or cell["tenant_id"] != user.tenant_id
            or cell["owner_id"] != task["owner_id"] or cell["scope"] != task["scope"]):
        raise ConflictError("Blackboard goal or owner mismatch.")
    if cell["cell_protocol"] == SEED_PROTOCOL:
        if cell["type"] != QUESTION or cell.get("parent_id") or cell.get("author_id") is not None or cell["text"] != task["goal"][:4000]:
            raise ConflictError("The swarm's original objective does not match the recorded goal.")
    else:
        record = _get(store, c, "contributions", cell["contribution_id"], user)
        proof = cell["turn_proof"]
        if (record.get("status") not in {"recorded", "applied"} or record["task_id"] != task["id"]
                or record["owner_id"] != task["owner_id"] or record["scope"] != task["scope"]
                or record.get("input_contract_protocol") != INPUT_PROTOCOL
                or record.get("task_input_digest") != task_input_digest(task)
                or type(record.get("goal_version")) is not int or record["goal_version"] != task["goal_version"]
                or type(record.get("policy_version")) is not int or record["policy_version"] != task["policy_version"]
                or stable_id(contribution_content(record)) != cell["contribution_digest"]
                or proof.get("agent_id") != cell["author_id"] or proof.get("agent_id") != record["agent_id"]
                or not proof.get("turn_id") or proof["turn_id"] != record.get("turn_id")
                or proof.get("mission_id") != task["id"] or proof.get("work") != record["work"]
                or proof.get("focus_id") != record.get("focus_id")
                or type(proof.get("agent_version")) is not int or proof["agent_version"] < 1
                or not isinstance(proof.get("recorded_at"), (float, int))
                or proof.get("lease_until", 0) <= proof["recorded_at"]):
            raise ConflictError("The source contribution or turn for this blackboard entry changed.")
        body = Contribution.model_validate(record["contribution"]).model_dump()
        kind, index = cell["type"], cell["contribution_index"]
        if type(index) is not int or index < 0:
            raise ConflictError("Invalid contribution fragment index.")
        if kind == CANDIDATE:
            if (body["action"] not in {"propose", "refine"} or cell["text"] != body["summary"]
                    or not _same(cell["output"], body["output"]) or not _same(cell["lessons"], body["lessons"])
                    or (body["action"] == "refine" and cell.get("derived_from") != record.get("focus_id"))):
                raise ConflictError("The candidate differs from the worker's output.")
            _quorum(cell["quorum_snapshot"], task)
        elif kind == CRITIQUE:
            if (body["action"] != "critique" or cell["candidate_id"] != record["focus_id"]
                    or any(not _same(cell[k], body[k]) for k in ["stance", "severity", "issues"])
                    or cell["text"] != body["summary"]):
                raise ConflictError("The vote differs from the stored review.")
            vote = cell["vote_snapshot"]
            weight = vote.get("weight")
            if (type(weight) not in {int, float} or not math.isfinite(weight)
                    or weight != vote_weight({"reputation": vote["reputation"]})):
                raise ConflictError("The vote lacks a valid recorded weight.")
        elif kind == FINDING:
            if body["action"] != "report" or cell["text"] != body["findings"][index]["claim"]:
                raise ConflictError("The fact entry does not match the report contribution.")
        elif kind == QUESTION:
            if body["action"] != "ask" or cell["text"] != body["questions"][index]["text"]:
                raise ConflictError("The question entry does not match the decomposition contribution.")
        else:
            raise ConflictError("Unsupported blackboard entry type for publication.")
    if require_event:
        expected = {"protocol": cell["cell_protocol"], "cell_id": cell["id"], "cell_digest": stable_id(cell_content(cell)),
            "contribution_id": cell.get("contribution_id"), "contribution_digest": cell.get("contribution_digest"),
            "turn_proof_digest": stable_id(cell.get("turn_proof")), "task_input_digest": cell["task_input_digest"]}
        if cell.get(MARKER):
            expected[EVENT_TAG] = {"root_id": cell[ROOT_FIELD], "delegation_id": cell[POINTER], "protocol": cell[MARKER]}
        rows = list(ReadProjection(c).execute("SELECT * FROM events WHERE tenant_id=? AND source_kind=? AND source_id=? AND event_type=?",
            (user.tenant_id, CELLS, cell["id"], CELL_EVENT)))
        if (len(rows) != 1 or rows[0]["owner_id"] != task["owner_id"] or rows[0]["scope"] != task["scope"]
                or rows[0]["task_id"] != task["id"] or not _same(json.loads(rows[0]["payload"]), expected)):
            raise ConflictError("No turn handoff event in the blackboard transaction.")
    return {"id": cell["id"], "digest": stable_id(cell_content(cell)),
        "contribution_id": cell.get("contribution_id"), "contribution_digest": cell.get("contribution_digest")}


def _consensus(store, c, user, task, candidate):
    candidate_ref = _validate_cell(store, c, user, task, candidate)
    quorum = _quorum(candidate["quorum_snapshot"], task)
    cells = [store._document(row) for row in ReadProjection(c).execute(
        "SELECT * FROM documents WHERE kind=? AND tenant_id=? AND task_id=? ORDER BY created_at,id",
        (CELLS, user.tenant_id, task["id"]))]
    by_id = {cell["id"]: cell for cell in current_cells(task, cells)}
    critiques, refs, weights, reviewers = [], [], {}, set()
    for cell in cells:
        if cell.get("type") != CRITIQUE or cell.get("candidate_id") != candidate["id"]:
            continue
        ref = _validate_cell(store, c, user, task, cell)
        if (cell.get("status") != "active" or cell.get("candidate_revision") != candidate.get("revision")
                or cell["author_id"] == candidate["author_id"] or cell["author_id"] in reviewers
                or cell["vote_snapshot"]["quorum_digest"] != stable_id(candidate["quorum_snapshot"])):
            raise ConflictError("Reviews must be independent and use the same version and the candidate's original threshold.")
        reviewers.add(cell["author_id"])
        weights[cell["author_id"]] = cell["vote_snapshot"]["weight"]
        critiques.append(cell)
        refs.append({**ref, "weight": weights[cell["author_id"]], "reviewer_id": cell["author_id"]})
    result = tally(candidate, critiques, weights)
    if verdict(result, quorum) != "commit":
        raise ConflictError("The candidate has not reached the required quorum of independent reviews.")
    graph, seen, stack = [], set(), list(candidate.get("builds_on", []))
    if candidate.get("derived_from"):
        stack.append(candidate["derived_from"])
    evidence = list(candidate.get("evidence", []))
    while stack:
        identifier = stack.pop()
        if identifier in seen:
            continue
        seen.add(identifier)
        if identifier == candidate["id"] or identifier not in by_id:
            raise ConflictError("The candidate references a previous goal, a circular dependency or a missing entry.")
        cell = by_id[identifier]
        graph.append(_validate_cell(store, c, user, task, cell))
        if cell["type"] == FINDING:
            evidence.extend(cell.get("evidence", []))
        stack.extend(cell.get("builds_on", []))
        if cell.get("derived_from"):
            stack.append(cell["derived_from"])
    return {"candidate": candidate_ref, "cells": sorted(graph, key=lambda v: v["id"]), "votes": refs,
        "quorum_snapshot": candidate["quorum_snapshot"], "tally": result}, list(dict.fromkeys(evidence))


def reject(runtime, user, snapshot, candidate_id):
    """A losing candidate is also fenced against an old scheduler generation."""
    store = runtime.store
    with store._transaction() as c:
        user, task = _live(runtime, c, user, snapshot)
        candidate = store._get(c, CELLS, candidate_id, user, write=True)
        _validate_cell(store, c, user, task, candidate)
        if candidate["status"] != "open":
            return
        reviews = []
        for row in ReadProjection(c).execute("SELECT * FROM documents WHERE kind=? AND tenant_id=? AND task_id=?",
                (CELLS, user.tenant_id, task["id"])):
            cell = store._document(row)
            if cell.get("type") == CRITIQUE and cell.get("candidate_id") == candidate_id:
                _validate_cell(store, c, user, task, cell)
                reviews.append(cell)
        weights = {cell["author_id"]: cell["vote_snapshot"]["weight"] for cell in reviews}
        if verdict(tally(candidate, reviews, weights), _quorum(candidate["quorum_snapshot"], task)) != "refuted":
            raise ConflictError("The recorded votes have not rejected this candidate.")
        store._update(c, candidate, user, {"status": "refuted"}, candidate["version"])
        store._event(c, user, task["id"], "colony.consensus.closed", {"id": candidate_id, "outcome": "rejected"},
            scope=task["scope"], owner_id=task["owner_id"], source_kind=CELLS, source_id=candidate_id)


def publish(runtime, user, snapshot, candidate_id):
    """Commit candidate, proof event, artifact and completion in one transaction."""
    store = runtime.store
    with store._transaction() as c:
        user, task = _live(runtime, c, user, snapshot)
        candidate = store._get(c, CELLS, candidate_id, user, write=True)
        if candidate.get("status") != "open":
            raise ConflictError("This swarm candidate was already processed.")
        consensus, evidence = _consensus(store, c, user, task, candidate)
        validate(candidate["output"], task.get("output_schema", {"type": "object"}))
        artifact = store._create(c, "artifacts", {"summary": candidate["text"], "output": candidate["output"],
            "evidence": evidence, "schema": task.get("output_schema", {"type": "object"}),
            "status": "schema_validated", "lessons": candidate.get("lessons", []),
            "acceptance": task.get("acceptance", []), "goal_version": task["goal_version"],
            "policy_version": task["policy_version"], "colony": True,
            "consensus": {"candidate_id": candidate["id"], "revision": candidate["revision"],
                "quorum": consensus["quorum_snapshot"]["effective_quorum"], **consensus["tally"]}},
            user, task["scope"], task["id"])
        publication = None
        if task["scope"] == "private":
            publication = {**publication_basis(store, c, user, task, artifact), "publisher": SWARM,
                "consensus": consensus, "owner_identity_version": user.identity_version,
                "published_artifact_version": artifact["version"] + 1, "published_at": utc_now()}
            publication["id"] = stable_id(PROTOCOL, publication)
        store._update(c, candidate, user, {"status": "committed"}, candidate["version"])
        artifact = store._update(c, artifact, user, {"status": "verified",
            **({"publication": publication} if publication else {})}, artifact["version"])
        record_publication(store, c, user, artifact, publication)
        store._event(c, user, task["id"], "colony.consensus.closed",
            {"id": candidate["id"], "outcome": "approved", **{k: consensus["tally"][k] for k in ("support", "refute")}},
            scope=task["scope"], owner_id=task["owner_id"], source_kind=CELLS, source_id=candidate["id"])
        store._update(c, task, user, {"status": "completed", "verified_artifact": artifact["id"],
            "memory_pending": True, "last_summary": candidate["text"][:2000], "error": None,
            "blocked_reason": None, "lease_until": 0}, task["version"])
        return artifact, consensus["tally"]


def validate_swarm_publication(store, c, user, task, artifact, publication):
    candidate = _get(store, c, CELLS, publication["consensus"]["candidate"]["id"], user)
    if candidate.get("status") != "committed" or task.get("status") != "completed":
        raise ConflictError("The swarm candidate and task have not both been committed.")
    consensus, evidence = _consensus(store, c, user, task, candidate)
    if (not _same(consensus, publication.get("consensus")) or not _same(evidence, artifact.get("evidence"))
            or not _same(candidate.get("output"), artifact.get("output"))
            or artifact.get("summary") != candidate.get("text")
            or not _same(artifact.get("lessons", []), candidate.get("lessons", []))):
        raise ConflictError("Swarm output, provenance or votes changed after publication.")
