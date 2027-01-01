"""Server publications: current readable output is not self-attested verification.

Publication is recorded by the real finalizer in its existing transaction.
The strong reader checks the publication event, immutable candidate/decision
and independent verifier chain again. It does not grant business execution.
"""
import hashlib
import json
from dataclasses import dataclass, field

from jsonschema import validate
from jsonschema.exceptions import SchemaError, ValidationError
from referencing.exceptions import Unresolvable

from hive.access import ReadProjection, stable_id
from hive.identity import active_principal
from hive.models import Contract
from hive.store import AccessError, ConflictError, NotFoundError, utc_now

PROTOCOL = "artifact_publication_v1"
EVENT = "artifact.published"
RUNTIME = "runtime_verifier_v1"
SWARM = "swarm_consensus_v1"
INPUT_PROTOCOL = "runtime_input_contract_v1"
_SEAL = object()
_ARTIFACT_MUTABLE = frozenset({"status", "verification_id", "publication", "version", "updated_at"})
_DECISION_MUTABLE = frozenset({"status", "error", "applied_at", "version", "updated_at"})
VERIFIER_GOAL = (
    "Independently verify the supplied candidate against the original goal, acceptance criteria and "
    "available evidence. Inspect tool receipts when necessary. Return passed=false when evidence "
    "is missing, contradicts the output, or acceptance is unmet. Return a concise issues list. "
    "Do not spawn further verification tasks."
)


def verifier_contract(task):
    """One native verifier contract, shared with its real runtime spawner."""
    return {"goal": VERIFIER_GOAL, "acceptance": [],
        "mode": "orchestrated" if task["mode"] == "orchestrated" else "hive",
        "output_schema": {"type": "object", "properties": {"passed": {"type": "boolean"},
            "issues": {"type": "array", "items": {"type": "string"}}},
            "required": ["passed", "issues"], "additionalProperties": False}}


def artifact_content(artifact):
    return {key: value for key, value in artifact.items() if key not in _ARTIFACT_MUTABLE}


def task_input_digest(task):
    return stable_id({"id": task["id"], "root_id": task.get("root_id"), "parent_id": task.get("parent_id"),
        "goal_version": task.get("goal_version", 1), "policy_version": task.get("policy_version", 1),
        "parent_goal_version": task.get("parent_goal_version"), "mode": task["mode"],
        # Preserve prior receipts byte-for-byte when no specialist took over.
        **({"handoff": task.get("specialist_handoff"), "trail": task.get("handoff_fingerprints"),
            "tool_scope": task.get("tool_scope")}
           if task.get("specialist_handoff") or task.get("handoff_fingerprints") else {}),
        "is_verifier": bool(task.get("is_verifier")), "verifies_artifact": task.get("verifies_artifact"),
        "parent_goal": task.get("parent_goal"), "grant_id": task.get("grant_id"),
        "provider_id": task.get("provider_id"), "goal": task["goal"],
        "output_schema": task.get("output_schema", {"type": "object"}),
        "acceptance": task.get("acceptance", []), "enterprise_ai_input": task.get("enterprise_ai_input"),
        "enterprise_proposal_plan": task.get("enterprise_proposal_plan")})


def _get(store, c, kind, identifier, user):
    return store._get(ReadProjection(c), kind, identifier, user)


def _same_json(left, right):
    # Python considers 1 == True == 1.0. They are distinct JSON contracts.
    return stable_id(left) == stable_id(right)


def _generations(record):
    values = tuple(record.get(key, 1) for key in ("goal_version", "policy_version"))
    if any(type(value) is not int or value < 1 for value in values):
        raise ConflictError("Goal and policy generations must be positive integers.")
    return values


def _lineage(store, c, user, task):
    pending, seen = task, set()
    while True:
        if (pending["id"] in seen or pending["owner_id"] != user.user_id
                or pending["scope"] != "private" or pending["tenant_id"] != user.tenant_id):
            raise ConflictError("The artifact must come from a private task owned by the current user.")
        seen.add(pending["id"])
        _generations(pending)
        if not pending.get("parent_id"):
            break
        parent = _get(store, c, "tasks", pending["parent_id"], user)
        parent_generation = pending.get("parent_goal_version", 1)
        if type(parent_generation) is not int or parent_generation != parent.get("goal_version", 1):
            raise ConflictError("The source task's goal generation changed.")
        pending = parent
    if task.get("root_id") not in {None, pending["id"]}:
        raise ConflictError("The artifact belongs to another task root.")
    return pending


def _schema(schema, output):
    try:
        Contract.validate_schema(schema)
        validate(output, schema)
    except (SchemaError, ValidationError, Unresolvable, ValueError, TypeError, RecursionError):
        raise ConflictError("The artifact does not match the locally published schema.") from None


def _evidence_references(store, c, user, task, artifact, root):
    """Bind actual readable records, not just a self-reported list of IDs.

    This is an exact record snapshot, not a claim of external factual truth or
    an upgrade of a legacy referenced artifact to this publication protocol.
    """
    identifiers = artifact.get("evidence", [])
    if not isinstance(identifiers, list) or any(type(value) is not str for value in identifiers):
        raise ConflictError("Artifact evidence must be a list of record IDs.")
    result, seen = [], set()
    for identifier in identifiers:
        if identifier in seen:
            raise ConflictError("Duplicate evidence IDs are not allowed.")
        seen.add(identifier)
        try:
            record = _get(store, c, "artifacts", identifier, user)
            valid = record.get("status") == "verified"
        except NotFoundError:
            record = _get(store, c, "operations", identifier, user)
            valid = record.get("status") == "completed" and bool(record.get("receipt"))
        source = _get(store, c, "tasks", record["task_id"], user)
        if (not valid or record["tenant_id"] != user.tenant_id or record["owner_id"] != user.user_id
                or record["scope"] != "private" or record["id"] == artifact["id"]
                or _lineage(store, c, user, source)["id"] != root["id"]):
            raise ConflictError("The evidence owner or success status does not meet the publication requirements.")
        result.append({"id": record["id"], "kind": record["kind"], "version": record["version"],
            "task_id": source["id"], "root_task_id": root["id"],
            "task_input_digest": task_input_digest(source), "record_digest": stable_id(record),
            "basis": "actual_readable_record_snapshot_v1"})
    return result


def publication_basis(store, c, user, task, artifact):
    """Shared immutable basis for native runtime and consensus publishers."""
    user = active_principal(store, c, user)
    root = _lineage(store, c, user, task)
    _generations(artifact)
    if (artifact["tenant_id"] != user.tenant_id or artifact["owner_id"] != user.user_id
            or artifact["scope"] != "private" or artifact.get("task_id") != task["id"]
            or artifact.get("goal_version") != task.get("goal_version", 1)
            or artifact.get("policy_version") != task.get("policy_version", 1)
            or not _same_json(artifact.get("schema"), task.get("output_schema", {"type": "object"}))
            or not _same_json(artifact.get("acceptance", []), task.get("acceptance", []))):
        raise ConflictError("Artifact mismatch. Check the task, goal, policy and schema.")
    _schema(artifact["schema"], artifact["output"])
    references = _evidence_references(store, c, user, task, artifact, root)
    return {"protocol": PROTOCOL, "task_id": task["id"], "root_task_id": root["id"],
        "tenant_id": user.tenant_id, "owner_user_id": user.user_id,
        "goal_version": task.get("goal_version", 1), "policy_version": task.get("policy_version", 1),
        "root_goal_version": root.get("goal_version", 1), "root_policy_version": root.get("policy_version", 1),
        "task_input_digest": task_input_digest(task), "artifact_id": artifact["id"],
        "candidate_digest": stable_id(artifact_content(artifact)), "output_digest": stable_id(artifact["output"]),
        "schema_digest": stable_id(artifact["schema"]), "evidence_digest": stable_id(artifact.get("evidence", []),
            artifact.get("evidence_resolution"), references), "evidence_references": references,
        "acceptance_digest": stable_id(artifact.get("acceptance", []))}


def _completion_decision(store, c, user, task, artifact):
    rows = ReadProjection(c).execute("SELECT id FROM documents WHERE kind='decisions' AND tenant_id=? "
        "AND task_id=? ORDER BY id", (user.tenant_id, task["id"]))
    for row in rows:
        decision = _get(store, c, "decisions", row["id"], user)
        key = f"completion:{task['id']}:{decision['id']}"
        expected = hashlib.sha256(store._json([user.tenant_id, user.user_id, "artifacts", key]).encode()).hexdigest()
        if artifact["id"] != expected:
            continue
        if decision.get("input_contract_protocol") != INPUT_PROTOCOL:
            return None  # No finalizer backfill or silent upgrade of old pending decisions.
        if (decision.get("task_input_digest") != task_input_digest(task)
                or decision.get("verification_input_digest") != stable_id(task.get("verification_input"))):
            raise ConflictError("The completion decision snapshot does not match the current task.")
        body = decision.get("decision", {})
        _generations(decision)
        if (decision["owner_id"] != user.user_id or decision["scope"] != "private"
                or decision.get("goal_version") != task.get("goal_version", 1)
                or decision.get("policy_version") != task.get("policy_version", 1)
                or decision.get("status") not in {"recorded", "applied"}
                or body.get("action") != "complete" or not _same_json(body.get("output"), artifact.get("output"))
                or body.get("summary") != artifact.get("summary")
                or not _same_json(body.get("lessons", []), artifact.get("lessons", []))):
            raise ConflictError("The completion decision does not match the artifact contents.")
        return {"id": decision["id"], "digest": stable_id({key: value for key, value in decision.items()
            if key not in _DECISION_MUTABLE})}
    return None


def validate_runtime_inputs(store, c, user, task, artifact, review, verifier):
    """Also reject damaged old verifier snapshots, without inventing old proof."""
    if _generations(artifact) != _generations(task):
        raise ConflictError("The goal or policy changed while the artifact awaited verification.")
    context = verifier.get("verification_input")
    if not isinstance(context, dict) or not isinstance(context.get("candidate"), dict):
        if task.get("enterprise_proposal_plan"):
            raise ConflictError("The next step requires independent verification input.")
        return None
    if (not verifier.get("is_verifier") or verifier.get("parent_id") != task["id"]
            or verifier.get("verifies_artifact") != artifact["id"] or verifier["status"] != "completed"
            or verifier["owner_id"] != task["owner_id"] or verifier["scope"] != task["scope"]
            or verifier.get("parent_goal_version", 1) != task.get("goal_version", 1)
            or context.get("goal") != task["goal"] or not _same_json(context.get("acceptance", []), task.get("acceptance", []))
            or not _same_json(artifact_content(context["candidate"]), artifact_content(artifact))
            or _generations(review) != _generations(verifier)
            or not _same_json(review.get("schema"), verifier.get("output_schema"))
            or review["owner_id"] != task["owner_id"] or review["scope"] != task["scope"]):
        raise ConflictError("The verification snapshot does not match the artifact.")
    _schema(artifact.get("schema", task.get("output_schema", {"type": "object"})), artifact["output"])
    _schema(review["schema"], review["output"])
    if task["scope"] != "private":
        return None  # Existing team output remains readable, not a first-slice publication.
    producer = _completion_decision(store, c, user, task, artifact)
    reviewer = _completion_decision(store, c, user, verifier, review)
    if producer is None or reviewer is None:
        if task.get("enterprise_proposal_plan"):
            raise ConflictError("This artifact requires a persisted completion decision.")
        return None  # Legacy deterministic callers are not silently promoted.
    if (_lineage(store, c, user, verifier)["id"] != _lineage(store, c, user, task)["id"]
            or any(not _same_json(verifier.get(key), value) for key, value in verifier_contract(task).items())):
        raise ConflictError("The verification task has a different root or verification contract.")
    return {"producer": producer, "verification": {"task_id": verifier["id"],
        "goal_version": verifier.get("goal_version", 1), "policy_version": verifier.get("policy_version", 1),
        "task_input_digest": task_input_digest(verifier),
        "input_digest": stable_id(context), "artifact_id": review["id"],
        "artifact_digest": stable_id(artifact_content(review)), "decision": reviewer}}


def runtime_publication(store, c, user, task, artifact, review, verifier):
    chain = validate_runtime_inputs(store, c, user, task, artifact, review, verifier)
    if chain is None or review.get("output", {}).get("passed") is not True:
        return None
    basis = publication_basis(store, c, user, task, artifact)
    publication = {**basis, **chain, "publisher": RUNTIME,
        "owner_identity_version": user.identity_version, "published_artifact_version": artifact["version"] + 1,
        "published_at": utc_now()}
    publication["id"] = stable_id(PROTOCOL, publication)
    return publication


def record_publication(store, c, user, artifact, publication):
    if publication is None:
        return
    if (not _same_json(artifact.get("publication"), publication)
            or type(publication.get("published_artifact_version")) is not int
            or artifact["version"] != publication["published_artifact_version"]
            or artifact.get("status") != "verified"):
        raise ConflictError("A publication event must reference the updated verified artifact.")
    store._event(c, user, artifact["task_id"], EVENT,
        {"publication_id": publication["id"], "publication_digest": stable_id(publication),
         "artifact_id": artifact["id"], "artifact_version": artifact["version"]},
        scope=artifact["scope"], owner_id=artifact["owner_id"], source_kind="artifacts", source_id=artifact["id"])


def _publication_event(store, c, user, artifact, publication):
    expected = {"publication_id": publication["id"], "publication_digest": stable_id(publication),
                "artifact_id": artifact["id"], "artifact_version": artifact["version"]}
    rows = ReadProjection(c).execute("SELECT * FROM events WHERE tenant_id=? AND source_kind='artifacts' "
        "AND source_id=? AND event_type=? ORDER BY id DESC", (user.tenant_id, artifact["id"], EVENT))
    for row in rows:
        payload = row["payload"] if isinstance(row["payload"], dict) else json.loads(row["payload"])
        if (row["owner_id"] == user.user_id and row["scope"] == "private" and row["task_id"] == artifact["task_id"]
                and row["task_scope"] == "private" and row["task_owner_id"] == user.user_id
                and _same_json(payload, expected)):
            return
    raise ConflictError("The artifact has no publication event in this transaction.")


@dataclass(frozen=True)
class VerifiedArtifactProof:
    task_id: str
    root_task_id: str
    artifact_id: str
    artifact_version: int
    goal_version: int
    policy_version: int
    publication_id: str
    publication_digest: str
    output_digest: str
    schema_digest: str
    _output_json: str = field(repr=False)
    _seal: object = field(repr=False, compare=False)

    def __post_init__(self):
        if self._seal is not _SEAL:
            raise AccessError("Only the server publication process can issue verification proof.")

    @property
    def output(self):
        return json.loads(self._output_json)


def read_verified_artifact(store, c, user, task_id, artifact_id):
    """Current proof reader; a returned proof never permits a new side effect."""
    try:
        user = active_principal(store, c, user)
        task = _get(store, c, "tasks", task_id, user)
        artifact = _get(store, c, "artifacts", artifact_id, user)
        publication = artifact.get("publication")
        if (not isinstance(publication, dict) or publication.get("protocol") != PROTOCOL
                or artifact.get("status") != "verified" or task.get("verified_artifact") != artifact_id
                or type(publication.get("published_artifact_version")) is not int
                or artifact["version"] != publication.get("published_artifact_version")):
            raise ConflictError("This artifact has no usable publication proof.")
        if publication.get("id") != stable_id(PROTOCOL, {key: value for key, value in publication.items() if key != "id"}):
            raise ConflictError("The publication proof ID does not match the expected ID.")
        basis = publication_basis(store, c, user, task, artifact)
        if any(not _same_json(publication.get(key), value) for key, value in basis.items()):
            raise ConflictError("The output, schema or goal generation changed after publication.")
        _publication_event(store, c, user, artifact, publication)
        if publication.get("publisher") == RUNTIME:
            review = _get(store, c, "artifacts", artifact["verification_id"], user)
            verifier = _get(store, c, "tasks", review["task_id"], user)
            chain = validate_runtime_inputs(store, c, user, task, artifact, review, verifier)
            if chain is None or any(not _same_json(publication.get(key), value) for key, value in chain.items()) or (
                    review["output"].get("passed") is not True):
                raise ConflictError("The verification chain does not match the published proof.")
        elif publication.get("publisher") == SWARM:
            from hive.swarm_publication import validate_swarm_publication
            validate_swarm_publication(store, c, user, task, artifact, publication)
        else:
            raise ConflictError("Unsupported artifact acceptance protocol.")
        # Copy only after current permission and every real publication check.
        encoded = json.dumps(artifact["output"], ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        return VerifiedArtifactProof(task_id, basis["root_task_id"], artifact_id, artifact["version"],
            basis["goal_version"], basis["policy_version"], publication["id"], stable_id(publication),
            basis["output_digest"], basis["schema_digest"], encoded, _SEAL)
    except (AccessError, ConflictError):
        raise
    except (KeyError, TypeError, ValueError, NotFoundError, RecursionError):
        raise ConflictError("The artifact publication proof is incomplete or unavailable.") from None
