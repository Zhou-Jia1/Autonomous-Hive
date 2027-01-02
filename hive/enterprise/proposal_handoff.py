"""Atomic model-to-business handoff, on the publisher's existing transaction."""
from hive.enterprise.proposal_adoption import proposal_execution_context, validate_publication_adoption
from hive.enterprise.proposal_tasks import PREPARE_PROTOCOL, PROPOSAL_TASK_FIELDS
from hive.store import AccessError, ConflictError


def handoff_changes(store, connection, user, task, publication):
    if not any(key in task for key in PROPOSAL_TASK_FIELDS):
        return None
    context = proposal_execution_context(store, connection, user, task, require_model_phase=True)
    if context is None or context["root"]["id"] != task["id"]:
        raise AccessError("业务提案交接必须来自实际采用的准备主任务。")
    if not publication:
        raise ConflictError("业务提案交接缺少实际独立验证的强发布证明。")
    return {"status": "waiting_proposal", "enterprise_proposal_state": "verified",
            "memory_pending": False, "lease_until": 0}


def is_published_preparation(store, connection, user, task, artifact):
    """Historical provenance; it never grants authority for another effect."""
    if task.get("enterprise_proposal_prepare_protocol") != PREPARE_PROTOCOL:
        return False
    if task.get("verified_artifact") != artifact["id"]:
        raise ConflictError("正式提案不再指向原发布产物。")
    return validate_publication_adoption(store, connection, user, task) is not None


def admit_resume(store, connection, user, task):
    """An explicit resume preserves the actual model or business phase."""
    context = proposal_execution_context(store, connection, user, task, require_model_phase=False)
    if context is None:
        return None
    if task["status"] not in {"paused", "blocked"}:
        raise ConflictError("准备任务只可从实际暂停或受阻状态继续。")
    if context["root"].get("enterprise_proposal_state") == "modeling":
        return proposal_execution_context(store, connection, user, task, require_model_phase=True)
    from hive.enterprise.artifact_proofs import read_verified_artifact
    from hive.enterprise.proposal_worker import STATES

    state = task.get("enterprise_proposal_state")
    if task["id"] != context["root"]["id"] or state not in STATES or state == "applied":
        raise AccessError("此准备任务不能继续当前业务提案阶段。")
    read_verified_artifact(store, connection, user, task["id"], task["verified_artifact"])
    return {**context, "resume_status": {"verified": "waiting_proposal", "proposing": "queued",
        "waiting_review": "waiting_review", "waiting_input": "waiting_input", "rejected": "waiting_input",
        "needs_revision": "waiting_input", "approved_handover": "waiting_proposal"}[state]}


def business_phase_context(store, connection, user, task):
    """Read actual post-model facts for the parent, without dispatching a step."""
    from hive.enterprise.proposal_worker import STATES, _context, _proposal

    if task["status"] == "completed" and task.get("enterprise_proposal_state") == "approved_handover":
        from hive.enterprise.proposal_handover_acceptance import accepted_handover_basis

        accepted = accepted_handover_basis(store, connection, user, task)
        if accepted is None:
            raise AccessError("已完成交接缺少本人实际验收依据。")
        return {**accepted, "accepted_handover": True}
    if task.get("enterprise_proposal_state") not in STATES and task["status"] != "completed":
        return None
    user, current, context, proof = _context(store, connection, user, task)
    row = None
    if current.get("enterprise_proposal_state") != "verified":
        row = _proposal(store, connection, user, current, context, proof)
    return {"task": current, "context": context, "proof": proof, "proposal": row}


def completed_business_outcome(business):
    """Approval alone cannot be consumed as a formally applied business action."""
    task, row = business["task"], business["proposal"]
    if business.get("accepted_handover") is True:
        acceptance = business["acceptance"]
        return {"status": "accepted_handover", "domain_application_proven": False,
            "acceptance_id": acceptance["id"], "proposal_id": row["id"], "source_id": row["source_id"],
            "material_id": row["material_id"], "review_process_id": row["review_process_id"]}
    if (task["status"] != "completed" or task.get("enterprise_proposal_state") != "applied" or row is None
            or row["status"] != "applied" or not row.get("result_id") or not row.get("result_kind")
            or [item["phase"] for item in row["history"]] != ["preview", "create", "attach", "submit", "apply"]):
        raise ConflictError("当前AI节点尚无经过完整原始业务步骤核验的实际交付。")
    return {"status": "applied", "proposal_id": row["id"], "source_id": row["source_id"],
            "material_id": row["material_id"], "review_process_id": row["review_process_id"],
            "result_kind": row["result_kind"], "result_id": row["result_id"]}


def ready_proposals(store, now, limit=1000):
    """Bounded fair discovery, independent of provider rate-limit feedback."""
    if not 1 <= limit <= 5000:
        raise ValueError("Proposal batch must be 1–5000")
    score = store._ready_priority()
    query = f"""SELECT * FROM (
        SELECT documents.*, {score} AS ready_score,
            row_number() OVER (PARTITION BY tenant_id,owner_id ORDER BY {score} DESC,id) AS fair_rank
        FROM documents WHERE kind='tasks' AND scope='private' AND {store._active_owner_clause()}
            AND {store._json_field('status')}=?
            AND {store._json_field('enterprise_proposal_prepare_protocol')}=?
            AND {store._json_field('enterprise_proposal_state')} IN (?,?)
            AND {store._json_field('next_run_at')}<=? AND {store._json_field('lease_until')}<=?
        ) ready ORDER BY fair_rank,ready_score DESC,id LIMIT ?"""
    values = [store._query_argument(value, True) for value in
              (True, "waiting_proposal", PREPARE_PROTOCOL, "verified", "proposing", now, now)]
    with store._connect() as connection:
        return [{**store._document(row), "fair_rank": row["fair_rank"]}
                for row in connection.execute(query, (*values, limit))]
