"""Finite host steps from actual published output to an ordinary manual review.

This controller never generates a model response or calls domain write methods.
Every effect is an existing tool with a durable host decision and original key.
"""
import asyncio
import json
import logging
import time
from copy import deepcopy

from hive.enterprise.artifact_proofs import read_verified_artifact
from hive.enterprise.proposal_adoption import CONTROL_EPOCH, proposal_execution_context
from hive.enterprise.proposal_mapping import assemble
from hive.enterprise.records import RECORDS, lock_key, stable_id
from hive.enterprise.revenue_base import ReadProjection
from hive.enterprise.tool_adapters import RESULT_REFS
from hive.enterprise.tool_intents import INTENTS
from hive.enterprise.tool_models import TOOL_INPUTS
from hive.enterprise.tool_read_access import EVENT_TAG, MARKER, POINTER, ROOT_FIELD, authority_mutation_guard
from hive.identity import active_principal
from hive.mcp_client import tool_allowed
from hive.models import Decision
from hive.store import AccessError, ConflictError, utc_now

PROPOSALS = "enterprise_tool_proposals"
PROTOCOL = "enterprise_tool_proposal_v1"
HOST_DECISION_PROTOCOL = "enterprise_proposal_decision_v1"
HOST_MARKER = "enterprise_proposal_decision_protocol"
PROPOSAL_POINTER = "enterprise_proposal_id"
STATES = frozenset({"verified", "proposing", "waiting_review", "waiting_input", "approved_handover",
    "applied", "rejected", "needs_revision"})
RUNNABLE_STATES = frozenset({"verified", "proposing"})
PHASE_TO_TOOL = {"preview": "enterprise.supplier.source.preview", "create": "enterprise.supplier.source.create",
    "attach": "enterprise.materials.attach", "submit": "enterprise.review.submit", "apply": "enterprise.supplier.source.apply"}


def _same(a, b):
    return stable_id(a) == stable_id(b)


def _get(store, c, kind, identifier, user):
    return store._get(ReadProjection(c), kind, identifier, user)


def _context(store, c, user, snapshot):
    user = active_principal(store, c, user)
    current = _get(store, c, "tasks", snapshot["id"], user)
    if any(not _same(current.get(key), snapshot.get(key)) for key in
            ("owner_id", "scope", "lease_epoch", "goal_version", "policy_version", "grant_id", "provider_id", CONTROL_EPOCH)):
        raise ConflictError("原业务提案执行代际已变化。")
    context = proposal_execution_context(store, ReadProjection(c), user, current, require_model_phase=False)
    if (context is None or context["root"]["id"] != current["id"] or current.get("parent_id")
            or current["owner_id"] != user.user_id or current["scope"] != "private"
            or current.get("enterprise_proposal_state") not in STATES):
        raise AccessError("此任务没有当前真实流程采用的已验证业务提案。")
    artifact_id = current.get("verified_artifact")
    if not artifact_id:
        raise AccessError("业务提案须由实际强发布产物启动。")
    proof = read_verified_artifact(store, ReadProjection(c), user, current["id"], artifact_id)
    return user, current, context, proof


def _pins(task, context, proof):
    return {"protocol": PROTOCOL, "root_task_id": task["id"], "adoption_id": context["adoption"]["id"],
        "adoption_digest": stable_id({key: context["adoption"][key] for key in
            ("process_id", "node_id", "plan_digest", "mapping_id", "mapping_digest", "delegation_id", "delegation_epoch")}),
        "adopted_process_id": context["process"]["id"], "node_id": context["adoption"]["node_id"],
        "plan_digest": task["enterprise_proposal_plan_digest"], "mapping_id": context["mapping"]["id"],
        "mapping_digest": context["mapping"]["mapping_digest"], "mapping_revision": context["mapping"]["revision"],
        "artifact_id": proof.artifact_id, "artifact_version": proof.artifact_version,
        "publication_id": proof.publication_id, "publication_digest": proof.publication_digest,
        "output_digest": proof.output_digest, "schema_digest": proof.schema_digest,
        "owner_identity_version": context["user"].identity_version, "goal_version": task["goal_version"],
        "policy_version": task["policy_version"], "delegation_id": context["delegation"]["id"],
        "delegation_epoch": context["delegation"]["authority_epoch"]}


def _proposal(store, c, user, task, context, proof):
    identifier = task.get(PROPOSAL_POINTER)
    if not identifier:
        raise AccessError("业务任务缺少实际持久提案。")
    row = _get(store, c, PROPOSALS, identifier, user)
    if (row["id"] != stable_id(PROTOCOL, user.tenant_id, user.user_id, task["id"], proof.publication_id)
            or row["owner_id"] != user.user_id or row["scope"] != "private" or row["task_id"] != task["id"]
            or row.get("status") != task.get("enterprise_proposal_state")
            or any(not _same(row.get(key), value) for key, value in _pins(task, context, proof).items())):
        raise AccessError("实际提案、采用流程或强产物依据已变化。")
    assembly = assemble(context["mapping"]["spec"], proof.output, schema_digest=proof.schema_digest,
        reviewer_user_ids=(context["delegation"].get("review_binding") or {}).get("reviewer_user_ids", []))
    if (not _same(row.get("request"), assembly.request.model_dump() if assembly.request else None)
            or not _same(row.get("material_origin"), assembly.material_origin.model_dump() if assembly.material_origin else None)):
        raise AccessError("提案DTO或材料不是由已验证产物及冻结映射转换而来。")
    _history(store, c, user, task, row)
    phases = ["preview", "create", "attach", "submit", "apply"]
    phase = "submit" if len(row["history"]) == 4 and row["status"] != "proposing" else phases[min(len(row["history"]), 4)]
    if row.get("next_phase") != phase:
        raise AccessError("实际提案阶段与已完成原始步骤不一致。")
    return row


def _facts(store, c, user, task, operation):
    from hive.enterprise.tool_outcomes import inspect_outcome

    facts = inspect_outcome(store, operation, connection=ReadProjection(c))
    if (operation["task_id"] != task["id"] or operation["owner_id"] != user.user_id
            or operation.get("status") != "completed" or facts.state not in {"committed", "read_result"}
            or not facts.reference):
        raise AccessError("工具步骤缺少真实领域提交或正式读取依据。")
    ref = _get(store, c, RESULT_REFS, facts.reference["reference_id"], user)
    intent = _get(store, c, INTENTS, ref["intent_id"], user) if ref.get("intent_id") else None
    return ref, intent


def _history(store, c, user, task, row):
    phases = ["preview", "create", "attach", "submit", "apply"]
    history = row.get("history")
    if not isinstance(history, list) or [item.get("phase") for item in history] != phases[:len(history)] or len(history) > len(phases):
        raise AccessError("提案步骤不是原始有限步骤的实际前缀。")
    for item in history:
        operation = _get(store, c, "operations", item["operation_id"], user)
        ref, intent = _facts(store, c, user, task, operation)
        phase = item["phase"]
        if (operation["name"] != PHASE_TO_TOOL[phase] or operation["operation_key"] != stable_id(PROTOCOL, row["id"], phase)
                or operation["decision_id"] != stable_id(PROTOCOL, row["id"], phase, "host-decision")
                or ref["id"] != item["reference_id"]):
            raise AccessError("实际步骤记录没有本提案的原始键及工具来源。")
        if phase == "preview":
            preview = item.get("preview_projection", {})
            if (not _preview_valid(preview, row) or not _same(ref["selector"], {"request": row["request"]})):
                raise AccessError("提案没有实际合格的原始业务预检。")
        elif (intent is None or intent.get("root_task_id") != task["id"] or not intent.get("committed")
                or (phase == "create" and intent["outcome"]["source_id"] != row.get("source_id"))
                or (phase == "attach" and intent["outcome"]["result_id"] != row.get("material_id"))
                or (phase == "submit" and intent["outcome"]["result_id"] != row.get("review_process_id"))):
            raise AccessError("提案步骤没有对应的真实业务结果。")
        expected = {"proposal_id": row["id"], "phase": phase, "operation_id": operation["id"],
            "reference_id": ref["id"], "history_digest": stable_id(item), EVENT_TAG: {
                "root_id": task[ROOT_FIELD], "delegation_id": task[POINTER], "protocol": task[MARKER]}}
        events = list(ReadProjection(c).execute("SELECT payload FROM events WHERE tenant_id=? AND source_kind=? AND source_id=? AND event_type=?",
            (user.tenant_id, PROPOSALS, row["id"], "enterprise.proposal.step.completed")))
        if not any(_same(json.loads(event["payload"]), expected) for event in events):
            raise AccessError("提案步骤缺少实际同事务完成事件。")


def _preview_valid(value, row):
    return (isinstance(value, dict) and value.get("preview_valid") is True and not value.get("issues")
        and value.get("valid", True) is True and value.get("operation") == row["request"]["data"]["operation"]
        and _same(value.get("data"), row["request"]["data"]) and value.get("reason") == row["request"]["reason"])


def _live(task, owner):
    if (not owner or task.get("lease_owner") != owner or task.get("status") != "running"
            or type(task.get("lease_epoch")) is not int or task.get("lease_until", 0) <= time.time()):
        raise ConflictError("业务提案没有当前工蜂的有效任务租约。")


def _decision_check(store, c, user, task, row, decision, operation, *, require_live=True, allow_applied=False):
    pending = row.get("pending")
    if not isinstance(pending, dict) or row["status"] != "proposing":
        raise AccessError("当前提案没有可执行的原始步骤。")
    if require_live:
        _live(task, pending["lease_owner"])
        if (pending.get("lease_epoch") != task.get("lease_epoch")
                or pending.get("step") != task.get("step", 0)
                or pending.get("control_epoch") != task.get(CONTROL_EPOCH, 0)):
            raise AccessError("宿主步骤执行代际已变化。")
    phases = ["preview", "create", "attach", "submit", "apply"]
    if len(row["history"]) >= len(phases) or pending["phase"] != phases[len(row["history"])]:
        raise AccessError("提案工具不能跳过真实原始步骤。")
    phase = pending["phase"]
    if (pending["operation_key"] != stable_id(PROTOCOL, row["id"], phase)
            or pending["decision_id"] != stable_id(PROTOCOL, row["id"], phase, "host-decision")):
        raise AccessError("提案步骤不能换用新的操作键或宿主决策。")
    args = deepcopy(pending["arguments"])
    if phase in {"preview", "create"}:
        if not _same(args.get("request"), row["request"]):
            raise AccessError("宿主工具正文与强产物的实际映射不一致。")
    else:
        if args.get("source_id") != row.get("source_id"):
            raise AccessError("宿主工具不能选用其他提案来源。")
        if phase == "attach" and not _same(args.get("origin"), row["material_origin"]):
            raise AccessError("原件来源不能替换。")
        if phase == "apply" and args.get("material_id") != row.get("material_id"):
            raise AccessError("应用必须使用本提案实际挂接并审核的原件。")
        if phase == "apply":
            review = _get(store, c, "enterprise_processes", row["review_process_id"], user)
            if review.get("status") != "completed" or review.get("record_id") != row["source_id"]:
                raise AccessError("本提案的原正式人工审核尚未完成。")
    event = {"proposal_id": row["id"], "phase": phase, "operation_key": pending["operation_key"],
        "arguments_digest": stable_id(pending["arguments"]), "decision_id": pending["decision_id"],
        "lease_owner": pending["lease_owner"], "lease_epoch": pending["lease_epoch"], "step": pending["step"],
        "decision_envelope_digest": pending.get("decision_envelope_digest"),
        EVENT_TAG: {"root_id": task[ROOT_FIELD], "delegation_id": task[POINTER], "protocol": task[MARKER]}}
    prepared = list(ReadProjection(c).execute("SELECT payload FROM events WHERE tenant_id=? AND source_kind=? AND source_id=? AND event_type=?",
        (user.tenant_id, PROPOSALS, row["id"], "enterprise.proposal.step.prepared")))
    if not any(_same(json.loads(saved["payload"]), event) for saved in prepared):
        raise AccessError("提案当前参数缺少实际宿主步骤事务。")
    expected = {HOST_MARKER: HOST_DECISION_PROTOCOL, PROPOSAL_POINTER: row["id"],
        "proposal_pin_digest": stable_id({key: row[key] for key in _pins_keys()}),
        "proposal_phase": pending["phase"], "proposal_operation_key": pending["operation_key"],
        "lease_epoch": pending["lease_epoch"], "lease_owner": pending["lease_owner"],
        "goal_version": task["goal_version"], "policy_version": task["policy_version"],
        "step": pending["step"], "proposal_control_epoch": pending.get("control_epoch"), "status": "recorded",
        "decision": Decision(action="tool", tool=PHASE_TO_TOOL[pending["phase"]],
            arguments=pending["arguments"], summary="执行已验证业务提案的固定步骤。").model_dump()}
    if (decision["id"] != pending["decision_id"] or decision["task_id"] != task["id"]
            or decision["owner_id"] != user.user_id or decision["scope"] != "private"
            or any(not _same(decision.get(key), value) for key, value in expected.items() if key != "status")
            or decision.get("status") not in ({"recorded", "applied"} if allow_applied else {"recorded"})
            or pending.get("decision_envelope_digest") != stable_id(expected)
            or operation.get("decision_id") != decision["id"] or operation.get("operation_key") != pending["operation_key"]
            or operation.get("name") != PHASE_TO_TOOL[pending["phase"]]
            or not _same(operation.get("arguments"), pending["arguments"])
            or not _same(decision.get("decision"), Decision(action="tool", tool=operation["name"],
                arguments=pending["arguments"], summary="执行已验证业务提案的固定步骤。").model_dump())):
        raise AccessError("宿主决策不属于此实际提案的当前原始步骤。")
    return row


def _pins_keys():
    return ("protocol", "root_task_id", "adoption_id", "adoption_digest", "adopted_process_id", "node_id",
        "plan_digest", "mapping_id", "mapping_digest", "mapping_revision", "artifact_id", "artifact_version",
        "publication_id", "publication_digest", "output_digest", "schema_digest", "owner_identity_version",
        "goal_version", "policy_version", "delegation_id", "delegation_epoch")


def admit_proposal_operation(store, c, user, task, decision, operation):
    """Same-transaction phase gate, called after native delegation admission.

    A protocol string is not admission: reload the actual adopted process, sealed
    publication and pending host step before allowing any existing native tool.
    """
    user, task, context, proof = _context(store, c, user, task)
    row = _proposal(store, c, user, task, context, proof)
    return _decision_check(store, c, user, task, row, decision, operation)


def applied_memory_basis(store, c, user, task, artifact):
    """Actual applied historical facts on the caller's transaction, no effects.

    A parent may already have advanced. Reuse historical adoption and current
    private data ACL, never the active-node execution context or a bare label.
    The returned raw rows stay inside trusted host memory code.
    """
    from hive.enterprise.proposal_adoption import validate_publication_adoption
    from hive.enterprise.proposal_config import ProposalMappingConfig
    from hive.enterprise.tool_read_access import require_task_read

    user = active_principal(store, c, user)
    current = _get(store, c, "tasks", task["id"], user)
    if (current.get("parent_id") or current["owner_id"] != user.user_id or current["scope"] != "private"
            or current.get("status") != "completed" or current.get("enterprise_proposal_state") != "applied"
            or not current.get("enterprise_proposal_plan") or current.get("verified_artifact") != artifact.get("id")):
        raise AccessError("业务经验只能来自本人私有主任务的真实正式生效交付。")
    access = require_task_read(store, ReadProjection(c), user, current["id"])
    if access is None or access["root_task_id"] != current["id"]:
        raise AccessError("业务经验缺少当前完整资料读取依据。")
    actual_artifact = _get(store, c, "artifacts", current["verified_artifact"], user)
    proof = read_verified_artifact(store, ReadProjection(c), user, current["id"], actual_artifact["id"])
    adoption = validate_publication_adoption(store, ReadProjection(c), user, current)
    if adoption is None:
        raise AccessError("业务经验缺少真实历史流程采用依据。")
    config = ProposalMappingConfig(store)
    mapping = config._owned(ReadProjection(c), user, current["enterprise_proposal_plan"]["mapping_id"], epoch=True)
    config._integrity(mapping)
    process = _get(store, c, "enterprise_processes", adoption["process_id"], user)
    context = {"user": user, "adoption": adoption, "process": process, "mapping": mapping,
        "delegation": access["delegation"]}
    row = _proposal(store, c, user, current, context, proof)
    if (row["status"] != "applied" or [item["phase"] for item in row["history"]]
            != ["preview", "create", "attach", "submit", "apply"]):
        raise AccessError("业务经验不能以标签代替完整原始交付步骤。")
    operation = _get(store, c, "operations", row["history"][-1]["operation_id"], user)
    _, intent = _facts(store, c, user, current, operation)
    if (intent is None or intent.get("action") != "source.apply" or not intent.get("committed")
            or operation.get("name") != PHASE_TO_TOOL["apply"]
            or intent["outcome"].get("source_id") != row.get("source_id")
            or intent["outcome"].get("result_kind") != row.get("result_kind")
            or intent["outcome"].get("result_id") != row.get("result_id")):
        raise AccessError("业务经验缺少原正式应用意图及完全一致的生效结果。")
    source = _get(store, c, RECORDS, row["source_id"], user)
    result = _get(store, c, row["result_kind"], row["result_id"], user)
    if result.get("source_id") != source["id"]:
        raise AccessError("业务经验的生效结果不属于该原始来源。")
    return {"task": current, "artifact": actual_artifact, "proof": proof, "proposal": row,
        "adoption": adoption, "apply_operation": operation, "apply_intent": intent, "source": source, "result": result}


def _consumed_root_review(store, c, user, task, operation):
    """A real watch can beat the caller; historical facts are not a new lease."""
    from hive.enterprise.tool_review_waits import WATCHES, EnterpriseReviewWaits

    identifier = task.get("review_wait_id")
    if not identifier:
        return False
    watch = _get(store, c, WATCHES, identifier, user)
    if (not watch.get("runtime_applied") or watch["operation_id"] != operation["id"]
            or watch["origin"].get("decision_kind") != "decision"
            or task.get("step") != operation["step"] + 1
            or task["status"] not in {"waiting_review", "queued", "running"}):
        return False
    # The existing validator checks actual intent/process/current authority;
    # rebind only skips the obsolete execution lease for this factual read.
    EnterpriseReviewWaits(store)._validate(c, user, watch, rebind=True)
    return True


class ProposalWorker:
    def __init__(self, store, tools):
        self.store, self.tools = store, tools

    @staticmethod
    def is_business_task(task):
        return bool(task.get("enterprise_proposal_plan") and not task.get("parent_id")
            and task.get("enterprise_proposal_state") in STATES)

    def _transition(self, c, user, task, row, state, *, status=None, extra=None):
        values = {"status": state, **(extra or {})}
        if any(not _same(row.get(key), value) for key, value in values.items()):
            row = self.store._update(c, row, user, values, row["version"])
        target = status or {"waiting_input": "waiting_input", "waiting_review": "waiting_review",
            "approved_handover": "waiting_proposal", "rejected": "waiting_input", "needs_revision": "waiting_input",
            "applied": "completed"}.get(state, "queued")
        changes = {"status": target, "enterprise_proposal_state": state, "lease_until": 0,
            "error": None, "blocked_reason": None, "next_run_at": time.time() + (10 if target == "waiting_proposal" else 0)}
        if state == "applied":
            changes["memory_pending"] = True
        self.store._update(c, task, user, changes, task["version"])
        return row

    def prepare_step(self, snapshot, user, lease_owner):
        with self.store._transaction() as c:
            authority_mutation_guard(self.store, c, user)
            user, task, context, proof = _context(self.store, c, user, snapshot)
            _live(task, lease_owner)
            identifier = stable_id(PROTOCOL, user.tenant_id, user.user_id, task["id"], proof.publication_id)
            lock_key(self.store, c, identifier)
            if not task.get(PROPOSAL_POINTER):
                if task["enterprise_proposal_state"] != "verified":
                    raise AccessError("只能由实际已验证阶段建立业务提案。")
                assembly = assemble(context["mapping"]["spec"], proof.output, schema_digest=proof.schema_digest,
                    reviewer_user_ids=(context["delegation"].get("review_binding") or {}).get("reviewer_user_ids", []))
                missing = list(assembly.missing_material_fields)
                if assembly.material_origin is None and not missing:
                    missing.append("/material_origin")
                ready = assembly.status == "ready" and assembly.material_origin is not None
                row = self.store._create(c, PROPOSALS, {**_pins(task, context, proof),
                    "status": "proposing" if ready else "waiting_input", "next_phase": "preview", "pending": None,
                    "request": assembly.request.model_dump() if assembly.request else None,
                    "material_origin": assembly.material_origin.model_dump() if assembly.material_origin else None,
                    "missing_fields": assembly.missing_fields, "missing_material_fields": missing,
                    "issues": [issue.model_dump() for issue in assembly.issues], "history": []}, user, "private", task["id"], identifier)
                task = self.store._update(c, task, user, {PROPOSAL_POINTER: identifier,
                    "enterprise_proposal_state": row["status"]}, task["version"])
                self.store._event(c, user, task["id"], "enterprise.proposal.created", {"proposal_id": identifier,
                    "publication_id": proof.publication_id}, scope="private", owner_id=user.user_id,
                    source_kind=PROPOSALS, source_id=identifier)
            else:
                row = _proposal(self.store, c, user, task, context, proof)
            if row["status"] in {"waiting_input", "approved_handover", "rejected", "needs_revision", "applied"}:
                return {"done": self._transition(c, user, task, row, row["status"])}
            if row["status"] == "waiting_review":
                process = _get(self.store, c, "enterprise_processes", row["review_process_id"], user)
                if process.get("record_id") != row["source_id"] or process.get("execution_origin", {}).get("operation_id") != row["review_operation_id"]:
                    raise AccessError("业务提案的原人工流程来源不一致。")
                if process["status"] not in {"completed", "rejected", "cancelled"}:
                    return {"done": self._transition(c, user, task, row, "waiting_review")}
                if process["status"] != "completed":
                    return {"done": self._transition(c, user, task, row,
                        "rejected" if process["status"] == "rejected" else "needs_revision")}
                grant = _get(self.store, c, "grants", task["grant_id"], user)
                if ("enterprise.supplier.source.apply" not in context["delegation"]["tool_names"]
                        or not tool_allowed("enterprise.supplier.source.apply", grant["tools"])):
                    return {"done": self._transition(c, user, task, row, "approved_handover")}
                row = self.store._update(c, row, user, {"status": "proposing", "next_phase": "apply"}, row["version"])
                task = self.store._update(c, task, user, {"enterprise_proposal_state": "proposing"}, task["version"])
            pending = row.get("pending")
            if pending:
                operations = list(ReadProjection(c).execute("SELECT id FROM documents WHERE kind=? AND tenant_id=? AND task_id=? AND "
                    + self.store._json_text_field("operation_key") + "=?", ("operations", user.tenant_id, task["id"], pending["operation_key"])))
                if operations:
                    return {"existing_operation": operations[0]["id"], "proposal": row}
                original_decision = _get(self.store, c, "decisions", pending["decision_id"], user)
                _decision_check(self.store, c, user, task, row, original_decision, {
                    "decision_id": pending["decision_id"], "operation_key": pending["operation_key"],
                    "name": PHASE_TO_TOOL[pending["phase"]], "arguments": pending["arguments"]}, require_live=False)
            phase = row["next_phase"]
            args = self._arguments(c, user, row, phase)
            name = PHASE_TO_TOOL[phase]
            TOOL_INPUTS[name].model_validate(args)
            key = stable_id(PROTOCOL, row["id"], phase)
            decision_id = stable_id(PROTOCOL, row["id"], phase, "host-decision")
            pending = {"phase": phase, "arguments": args, "operation_key": key, "decision_id": decision_id,
                "lease_owner": lease_owner, "lease_epoch": task["lease_epoch"], "step": task.get("step", 0),
                "control_epoch": task.get(CONTROL_EPOCH, 0)}
            fields = {HOST_MARKER: HOST_DECISION_PROTOCOL, PROPOSAL_POINTER: row["id"],
                "proposal_pin_digest": stable_id({key: row[key] for key in _pins_keys()}),
                "proposal_phase": phase, "proposal_operation_key": key, "proposal_control_epoch": task.get(CONTROL_EPOCH, 0),
                "lease_epoch": task["lease_epoch"], "lease_owner": lease_owner, "goal_version": task["goal_version"],
                "policy_version": task["policy_version"], "step": task.get("step", 0), "status": "recorded",
                "decision": Decision(action="tool", tool=name, arguments=args, summary="执行已验证业务提案的固定步骤。").model_dump()}
            pending["decision_envelope_digest"] = stable_id(fields)
            existing = ReadProjection(c).execute("SELECT id FROM documents WHERE kind=? AND id=?", ("decisions", decision_id)).fetchone()
            if existing:
                decision = _get(self.store, c, "decisions", decision_id, user)
                # Absence of an operation was checked under the authority fence.
                # Rebind the undispatched host envelope, preserving the original key.
                decision = self.store._update(c, decision, user, fields, decision["version"])
            else:
                decision = self.store._create(c, "decisions", fields, user, "private", task["id"], decision_id)
            row = self.store._update(c, row, user, {"status": "proposing", "pending": pending}, row["version"])
            self.store._event(c, user, task["id"], "enterprise.proposal.step.prepared", {"proposal_id": row["id"],
                "phase": phase, "operation_key": key, "arguments_digest": stable_id(args), "decision_id": decision_id,
                "lease_owner": lease_owner, "lease_epoch": task["lease_epoch"], "step": task.get("step", 0),
                "decision_envelope_digest": pending["decision_envelope_digest"]},
                scope="private", owner_id=user.user_id, source_kind=PROPOSALS, source_id=row["id"])
            return {"task": task, "proposal": row, "decision": decision, "tool": name, "arguments": args, "operation_key": key}

    def _arguments(self, c, user, row, phase):
        if phase == "preview":
            return {"request": deepcopy(row["request"])}
        intent = "proposal-" + stable_id(row["id"], phase)
        if phase == "create":
            return {"intent_id": intent, "request": deepcopy(row["request"])}
        source = _get(self.store, c, RECORDS, row["source_id"], user)
        common = {"intent_id": intent, "source_id": source["id"], "source_version": source["version"]}
        if phase == "attach":
            return {**common, "origin": deepcopy(row["material_origin"])}
        if phase == "apply":
            return {**common, "material_id": row["material_id"]}
        return common

    def _material_preflight(self, user, task, origin):
        from pydantic import TypeAdapter

        from hive.enterprise.tool_materials import EnterpriseToolMaterials
        from hive.enterprise.tool_models import MaterialOrigin

        parsed = TypeAdapter(MaterialOrigin).validate_python(origin)
        materials = EnterpriseToolMaterials(self.store, task_materials=self.tools.materials, workspace_resolver=self.tools.workspace)
        with materials.spool(user, task, task["id"], parsed) as original:
            if original.bytes <= 0:
                raise ConflictError("提案材料必须含有真实非空原件。")

    def _operation(self, user, task_id, key):
        with self.store._read_snapshot() as c:
            rows = list(ReadProjection(c).execute("SELECT id FROM documents WHERE kind=? AND tenant_id=? AND task_id=? AND "
                + self.store._json_text_field("operation_key") + "=?", ("operations", user.tenant_id, task_id, key)))
            return _get(self.store, c, "operations", rows[0]["id"], user) if rows else None

    def accept_step(self, snapshot, user, lease_owner, operation, preview_projection=None):
        with self.store._transaction() as c:
            authority_mutation_guard(self.store, c, user)
            user, task, context, proof = _context(self.store, c, user, snapshot)
            row = _proposal(self.store, c, user, task, context, proof)
            pending = row["pending"]
            actual = _get(self.store, c, "operations", operation["id"], user)
            consumed = pending["phase"] == "submit" and _consumed_root_review(self.store, c, user, task, actual)
            if not consumed:
                _live(task, lease_owner)
            decision = _get(self.store, c, "decisions", pending["decision_id"], user)
            _decision_check(self.store, c, user, task, row, decision, actual, require_live=False, allow_applied=consumed)
            if (actual["operation_key"] != pending["operation_key"] or actual["task_id"] != task["id"]
                    or actual["decision_id"] != pending["decision_id"] or actual["status"] != "completed"):
                raise ConflictError("原提案工具步骤尚未取得正式完成结果。")
            _facts(self.store, c, user, task, actual)
            reference = actual.get("receipt", {}).get("enterprise_reference", {})
            ref = _get(self.store, c, RESULT_REFS, reference["reference_id"], user)
            if (reference.get("protocol") != "enterprise_receipt_v1" or ref.get("tool_name") != PHASE_TO_TOOL[pending["phase"]]
                    or ref.get("root_task_id") != task["id"] or ref.get("delegation_id") != row["delegation_id"]
                    or ref.get("origin", {}).get("operation_id") != actual["id"]):
                raise AccessError("原提案工具缺少实际绑定的结果引用。")
            phase = pending["phase"]
            changes = {"pending": None, "history": [*row["history"], {"phase": phase, "operation_id": actual["id"],
                "operation_key": actual["operation_key"], "decision_id": actual["decision_id"], "reference_id": ref["id"]}]}
            if phase == "preview":
                if not _preview_valid(preview_projection, row):
                    raise AccessError("正式预检没有明确通过，不能创建业务来源。")
                changes["history"][-1]["preview_projection"] = deepcopy(preview_projection)
            if phase != "preview":
                intent = _get(self.store, c, INTENTS, ref["intent_id"], user)
                if (not intent.get("committed") or intent["origin"].get("operation_id") != actual["id"]
                        or intent["root_task_id"] != task["id"] or intent["delegation_id"] != row["delegation_id"]):
                    raise AccessError("原工具结果没有本提案的实际提交意图。")
                outcome = intent["outcome"]
                if phase == "create":
                    changes["source_id"] = outcome["source_id"]
                elif phase == "attach":
                    changes["material_id"] = outcome["result_id"]
                elif phase == "submit":
                    changes.update(review_process_id=outcome["result_id"], review_operation_id=actual["id"], status="waiting_review")
                elif phase == "apply":
                    changes.update(status="applied", result_id=outcome["result_id"], result_kind=outcome["result_kind"])
            next_phase = {"preview": "create", "create": "attach", "attach": "submit"}.get(phase)
            if next_phase:
                changes["next_phase"] = next_phase
            row = self.store._update(c, row, user, changes, row["version"])
            self.store._event(c, user, task["id"], "enterprise.proposal.step.completed", {"proposal_id": row["id"],
                "phase": phase, "operation_id": actual["id"], "reference_id": ref["id"],
                "history_digest": stable_id(row["history"][-1])}, scope="private", owner_id=user.user_id,
                source_kind=PROPOSALS, source_id=row["id"])
            if phase == "submit":
                task_changes = {"enterprise_proposal_state": "waiting_review"}
                if consumed:
                    process = _get(self.store, c, "enterprise_processes", row["review_process_id"], user)
                    task_changes.update(status="queued" if process["status"] in {"completed", "rejected", "cancelled"}
                        else "waiting_review", lease_until=0)
                self.store._update(c, task, user, task_changes, task["version"])
                return row
            self.store._update(c, decision, user, {"status": "applied", "applied_at": utc_now()}, decision["version"])
            task = self.store._update(c, task, user, {"step": task.get("step", 0) + 1}, task["version"])
            return self._transition(c, user, task, row, "applied" if phase == "apply" else "proposing")

    def _defer(self, snapshot, user, lease_owner, *, unknown=False, code="material_unavailable"):
        with self.store._transaction() as c:
            authority_mutation_guard(self.store, c, user)
            user, task, context, proof = _context(self.store, c, user, snapshot)
            _live(task, lease_owner)
            row = _proposal(self.store, c, user, task, context, proof)
            return self._transition(c, user, task, row, "proposing" if unknown else "waiting_input",
                status="waiting_proposal" if unknown else "waiting_input", extra={"last_issue": code})

    async def execute(self, task, user, lease_owner):
        step = await asyncio.to_thread(self.prepare_step, task, user, lease_owner)
        if "done" in step:
            return step["done"]
        row = step["proposal"]
        if row["next_phase"] in {"preview", "attach"}:
            try:
                await asyncio.to_thread(self._material_preflight, user, task, row["material_origin"])
            except (FileNotFoundError, ValueError, ConflictError, AccessError):
                return await asyncio.to_thread(self._defer, task, user, lease_owner)
        operation = None
        if step.get("existing_operation"):
            operation = await asyncio.to_thread(self.store.get, "operations", step["existing_operation"], user)
        else:
            try:
                await self.tools.execute(user, step["task"], step["tool"], step["arguments"], step["operation_key"],
                    decision_id=step["decision"]["id"])
            except Exception as error:  # noqa: BLE001 - recover the original outcome, never a new key
                logging.getLogger(__name__).info("企业提案工具返回中断，仅核验原操作事实：%s", type(error).__name__)
            operation = await asyncio.to_thread(self._operation, user, task["id"], step["operation_key"])
        if operation is not None:
            operation = await asyncio.to_thread(self.tools.recover_enterprise_operation, operation, principal=user)
            if operation.get("status") == "completed" and operation.get("receipt", {}).get("enterprise_reference"):
                preview = None
                if row["next_phase"] == "preview":
                    visible = await asyncio.to_thread(self.tools.resolve_receipt, user, task, operation["receipt"])
                    if visible.get("protected_access") != "current_authorized_projection":
                        raise AccessError("原预检回执当前不可读取。")
                    preview = json.loads(visible["summary"])
                    if not _preview_valid(preview, row):
                        return await asyncio.to_thread(self._defer, task, user, lease_owner, code="preview_not_valid")
                accepted = await asyncio.to_thread(self.accept_step, task, user, lease_owner, operation, preview)
                if accepted["status"] == "waiting_review":
                    from hive.enterprise.tool_review_waits import EnterpriseReviewWaits

                    current = await asyncio.to_thread(self.store.get, "tasks", task["id"], user)
                    if (current["status"] == "running" and current.get("lease_epoch") == task.get("lease_epoch")
                            and current.get("lease_owner") == lease_owner):
                        await asyncio.to_thread(EnterpriseReviewWaits(self.store).after_operation,
                            user, task, operation["operation_key"], update={})
                return accepted
        return await asyncio.to_thread(self._defer, task, user, lease_owner,
            unknown=operation is not None and operation.get("status") in {"started", "unknown"},
            code="original_outcome_unconfirmed" if operation else "not_dispatched")
