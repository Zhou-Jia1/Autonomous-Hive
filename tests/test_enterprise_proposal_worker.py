"""Actual adoption, strong publications, bytes, native tools and manual approval."""
import asyncio
import io
import uuid

import pytest
from test_enterprise_proposal_adoption import start_body, started
from test_enterprise_proposal_config import body, publish
from test_enterprise_proposal_tasks import (  # noqa: F401
    config_case,
    decimal_case,
    decimal_pg_url,
    forbidden_model,
    preparation,
    prepared,
    supplier_context,
)
from test_enterprise_proposal_tasks import prepare_case as prepare_fixture
from test_runtime import ScriptedProvider

from hive.auth import SecretVault
from hive.provider import ModelResult
from hive.runtime import Runtime
from hive.store import AccessError
from hive.tools import Tools

prepare_case = prepare_fixture


class ColonyProtocol:
    """Deterministic contract driver; not a real model-generated analysis."""
    def __init__(self, output):
        self.output, self.calls = output, 0

    async def complete(self, configuration, secret, system, context, contract):
        self.calls += 1
        work = context["you"]["work"]
        if work == "decompose":
            body = {"action": "rest", "summary": "Existing actual root is sufficient"}
        elif work == "investigate":
            done = [op for op in context["your_recent_operations"] if op["status"] == "completed"]
            body = {"action": "report", "summary": "Recorded actual local evidence",
                "findings": [{"claim": "Synthetic local source bytes are available", "evidence": [done[-1]["id"]]}]} if done else {
                "action": "tool", "summary": "Write deterministic local evidence", "tool": "files.write",
                "arguments": {"path": "evidence.txt", "content": "Actual local evidence, not external certification"}}
        elif work in {"propose", "refine"}:
            body = {"action": work, "summary": "Verified local declaration DTO", "output": self.output,
                "builds_on": [finding["id"] for finding in context["comb"]["findings"]]}
        else:
            body = {"action": "critique", "summary": "Checked contract fixture", "stance": "support"}
        value = contract.model_validate(body)
        return ModelResult(value, 13, {"protocol_fixture": value.model_dump()})


@pytest.fixture(params=["hybrid", "colony"])
async def worker_case(prepare_case, request):
    c = prepare_case
    c.mode, c.option = request.param if isinstance(request.param, tuple) else (request.param, "normal")
    c.schema = {"type": "object", "properties": {"legal": {"type": "string"}, "day": {"type": "string"},
        "origin": {"type": "object"}}, "required": ["legal", "day"], "additionalProperties": False}
    c.definition = c.processes.create_definition(c.user, {"name": "Actual controller source AI node", "nodes": [
        {"id": "draft", "type": "ai", "mode": c.mode, "goal": "Prepare an internal declaration only",
         "output_schema": c.schema, "next": "owner"},
        {"id": "owner", "type": "approval", "approval": "all", "assignee_ids": [c.user.user_id], "next": "end"},
        {"id": "end", "type": "end"}]})
    mapping = body(c)
    mapping["spec"]["fixed_fields"]["/data/supplier_id"] = c.prep_record["id"]
    mapping["spec"]["material_output_binding"] = {"kind": "task_input", "fixed_fields": {}, "field_map": [
        {"output_json_pointer": "/origin/" + key, "target_dto_field": "/" + key}
        for key in ["material_id", "expected_sha256", "expected_bytes", "display_name"]]}
    if c.option == "unbound_material":
        mapping["spec"]["material_output_binding"] = None
    c.mapping = publish(c, mapping)
    c.input = c.records.create(c.user, {"object_key": "purchase_request", "scope": "private", "title": "Actual private worker input",
        "values": {"items": "Source input", "quantity": 1, "unit": "台", "budget": "100", "currency": "CNY",
            "delivery_date": c.until, "reason": "Owner selected actual proposal workflow"}, "idempotency_key": uuid.uuid4().hex})
    prep = preparation(c)
    prep.update(record_id=c.input["id"], record_version=c.input["version"])
    if c.option == "apply":
        c.store.update("grants", c.prep_grant["id"], c.user,
            {"tools": [*c.prep_grant["tools"], "enterprise.supplier.source.apply"]})
        prep["delegation"]["tool_names"].append("enterprise.supplier.source.apply")
    c.prepared = prepared(c, prep)
    tools = Tools(c.store, c.store.data_dir)
    c.original = tools.materials.upload(c.user, c.prepared["task"]["id"], "original.txt", io.BytesIO(b"Real nonempty original fixture bytes"))
    if c.option == "cross_root_material":
        sibling = c.app.state.runtime.create_task(c.user, {"goal": "Independent original isolation", "mode": "hybrid",
            "scope": "private", "grant_id": c.prep_grant["id"], "provider_id": c.prep_provider["id"], "start_paused": True})
        c.original = tools.materials.upload(c.user, sibling["id"], "sibling.txt", io.BytesIO(b"Real isolated sibling original"))
    c.origin = {"kind": "task_input", "material_id": c.original["id"], "expected_sha256": c.original["sha256"],
        "expected_bytes": c.original["bytes"], "display_name": "original.txt"}
    c.output = {"legal": "Verified internal declaration", "day": c.today, "origin": c.origin}
    if c.option == "missing_material":
        c.output.pop("origin")
    c.processes = c.app.state.enterprise_processes
    c.adopted_process = started(c, start_body(c))
    c.processes.tick()
    vault = SecretVault(c.store.data_dir)
    c.store.update("providers", c.prep_provider["id"], c.user, {"api_key": vault.seal("")})
    if c.mode == "hybrid":
        def completed(context):
            return {"action": "complete", "summary": "Protocol verified internal declaration", "output": c.output,
                "evidence": [context["recent_operations"][0]["id"]]}
        brain = ScriptedProvider([{"action": "tool", "summary": "Actual local evidence", "tool": "files.write",
            "arguments": {"path": "evidence.txt", "content": "Local deterministic source"}}, completed,
            {"action": "complete", "summary": "Independent protocol verification", "output": {"passed": True, "issues": []}}])
        c.runtime = Runtime(c.store, vault, c.store.data_dir, brain)
        identifier = c.prepared["task"]["id"]
        for _ in range(2):
            await c.runtime.execute_turn(c.user, c.runtime.claim(c.user, identifier))
        task = c.store.get("tasks", identifier, c.user)
        verifier = c.runtime.children(c.user, task)[0]
        await c.runtime.execute_turn(c.user, c.runtime.claim(c.user, verifier["id"]))
        review = c.store.list("artifacts", c.user, verifier["id"])[0]
        task = c.store.get("tasks", identifier, c.user)
        c.store.finalize_verified(c.user, identifier, task["version"], task["pending_artifact"], review["id"], review["output"])
        assert brain.calls == 3
    else:
        brain = ColonyProtocol(c.output)
        c.runtime = Runtime(c.store, vault, c.store.data_dir, brain)
        for _ in range(100):
            import time

            await c.runtime.colony_engine.tick(time.time(), 4)
            if c.runtime.colony_engine.inflight:
                await asyncio.gather(*c.runtime.colony_engine.inflight.values())
            task = c.store.get("tasks", c.prepared["task"]["id"], c.user)
            if task["status"] not in {"queued", "running"}:
                break
        assert brain.calls > 0
    c.task = c.store.get("tasks", c.prepared["task"]["id"], c.user)
    assert c.task["enterprise_proposal_state"] == "verified" and c.task["status"] == "waiting_proposal", c.task
    c.generation_calls = brain.calls
    c.brain = brain
    return c


async def one(c):
    from hive.enterprise.proposal_worker import ProposalWorker

    task = c.runtime.claim(c.user, c.task["id"])
    return await ProposalWorker(c.store, c.runtime.tools).execute(task, c.user, c.runtime.worker_id)


@pytest.mark.asyncio
async def test_actual_verified_output_builds_one_source_attaches_nonempty_material_and_waits_whole_root(worker_case):
    c = worker_case
    for _ in range(4):
        result = await one(c)
    task = c.store.get("tasks", c.task["id"], c.user)
    assert task["status"] == "waiting_review" and task["lease_until"] == 0
    assert result["status"] == "waiting_review" and result["source_id"] and result["material_id"]
    assert result["adopted_process_id"] == c.adopted_process["id"]
    original, path = c.materials.download(c.user, result["material_id"])
    assert original["bytes"] == c.original["bytes"] and original["sha256"] == c.original["sha256"]
    assert path.read_bytes() == b"Real nonempty original fixture bytes"
    process = c.processes.get(c.user, result["review_process_id"])
    assert process["status"] == "waiting_approval" and process["definition_id"] == c.prep_review["id"]
    assert c.brain.calls == c.generation_calls
    from hive.enterprise.tool_review_waits import EnterpriseReviewWaits

    before = c.store.get("tasks", c.task["id"], c.user)
    EnterpriseReviewWaits(c.store).tick()
    assert c.store.get("tasks", c.task["id"], c.user) == before
    approved = c.client.post(f"/api/enterprise/processes/{process['id']}/actions", json={
        "action": "approve", "version": process["version"], "comment": "Real local authenticated owner fixture approval"})
    assert approved.status_code == 200, approved.text
    EnterpriseReviewWaits(c.store).tick()
    result = await one(c)
    assert result["status"] == "approved_handover"
    assert c.store.get("tasks", c.task["id"], c.user)["status"] != "completed"
    assert c.brain.calls == c.generation_calls


@pytest.mark.asyncio
@pytest.mark.parametrize("tamper", ["request", "material"])
async def test_business_dto_or_material_mutation_never_dispatches_native_tools(worker_case, monkeypatch, tamper):
    from hive.enterprise.proposal_worker import ProposalWorker

    c = worker_case
    task = c.runtime.claim(c.user, c.task["id"])
    worker = ProposalWorker(c.store, c.runtime.tools)
    step = worker.prepare_step(task, c.user, c.runtime.worker_id)
    row = step["proposal"]
    changed = {"request": {**row["request"], "reason": "tampered outside verified output"}} if tamper == "request" else {
        "material_origin": {**row["material_origin"], "display_name": "tampered-original.txt"}}
    c.store.update("enterprise_tool_proposals", row["id"], c.user, changed)
    async def forbidden(*args, **kwargs):
        raise AssertionError("A changed business DTO must not dispatch a tool")
    monkeypatch.setattr(c.runtime.tools, "execute", forbidden)
    with pytest.raises(AccessError):
        await worker.execute(task, c.user, c.runtime.worker_id)


@pytest.mark.asyncio
async def test_undispatched_pending_and_decision_cannot_be_silently_rewritten(worker_case, monkeypatch):
    from copy import deepcopy

    from hive.enterprise.proposal_worker import ProposalWorker

    c = worker_case
    task = c.runtime.claim(c.user, c.task["id"])
    worker = ProposalWorker(c.store, c.runtime.tools)
    step = worker.prepare_step(task, c.user, c.runtime.worker_id)
    pending = deepcopy(step["proposal"]["pending"])
    pending["arguments"]["request"]["reason"] = "Changed outside sealed publication"
    c.store.update("enterprise_tool_proposals", step["proposal"]["id"], c.user, {"pending": pending})
    decision = deepcopy(step["decision"]["decision"])
    decision["arguments"] = pending["arguments"]
    c.store.update("decisions", step["decision"]["id"], c.user, {"decision": decision})
    dispatched = []
    async def forbidden(*args, **kwargs):
        dispatched.append(args[2])
        raise AssertionError("Do not silently repair a corrupted pending step")
    monkeypatch.setattr(c.runtime.tools, "execute", forbidden)
    with pytest.raises(AccessError):
        await worker.execute(task, c.user, c.runtime.worker_id)
    assert not dispatched


@pytest.mark.asyncio
async def test_actual_undispatched_original_decision_rebinds_only_after_explicit_owner_resume(worker_case):
    from hive.enterprise.proposal_worker import ProposalWorker

    c = worker_case
    task = c.runtime.claim(c.user, c.task["id"])
    step = ProposalWorker(c.store, c.runtime.tools).prepare_step(task, c.user, c.runtime.worker_id)
    key, decision_id = step["operation_key"], step["decision"]["id"]
    for action in ["pause", "resume"]:
        current = c.store.get("tasks", task["id"], c.user)
        response = c.client.post(f"/api/enterprise/tool-bridge/tasks/{task['id']}/actions", json={
            "action": action, "version": current["version"]})
        assert response.status_code == 200, response.text
    row = await one(c)
    assert row["history"][-1]["operation_key"] == key and row["history"][-1]["decision_id"] == decision_id
    assert row["status"] == "proposing" and row["next_phase"] == "create"
    assert c.brain.calls == c.generation_calls


@pytest.mark.asyncio
async def test_actual_watch_consumed_before_controller_accept_is_compensated_without_new_key(worker_case, monkeypatch):
    from hive.enterprise.tool_review_waits import EnterpriseReviewWaits

    c = worker_case
    for _ in range(3):
        await one(c)
    actual = c.runtime.tools.execute

    async def eager(*args, **kwargs):
        value = await actual(*args, **kwargs)
        if args[2] == "enterprise.review.submit":
            EnterpriseReviewWaits(c.store).tick()
        return value

    monkeypatch.setattr(c.runtime.tools, "execute", eager)
    result = await one(c)
    assert result["status"] == "waiting_review"
    task = c.store.get("tasks", c.task["id"], c.user)
    assert task["status"] == "waiting_review" and task["lease_until"] == 0
    assert len([item for item in result["history"] if item["phase"] == "submit"]) == 1
    assert c.brain.calls == c.generation_calls


@pytest.mark.asyncio
@pytest.mark.parametrize("worker_case", [("hybrid", "missing_material"), ("colony", "missing_material")], indirect=True)
async def test_actual_published_report_without_selected_material_is_normal_waiting_input(worker_case):
    c = worker_case
    row = await one(c)
    assert row["status"] == "waiting_input" and row["missing_material_fields"]
    assert c.store.get("tasks", c.task["id"], c.user)["status"] == "waiting_input"
    assert not c.store.list("enterprise_tool_intents", c.user, c.task["id"])
    assert c.brain.calls == c.generation_calls


@pytest.mark.asyncio
async def test_actual_owner_http_pause_resume_preserves_original_proposal_and_progress(worker_case):
    c = worker_case
    row = await one(c)
    before = c.store.get("tasks", c.task["id"], c.user)
    assert before["status"] == "queued" and before["enterprise_proposal_state"] == "proposing"
    for action, expected in [("pause", "paused"), ("resume", "queued")]:
        current = c.store.get("tasks", c.task["id"], c.user)
        response = c.client.post(f"/api/enterprise/tool-bridge/tasks/{c.task['id']}/actions",
            json={"action": action, "version": current["version"]})
        assert response.status_code == 200, response.text
        assert c.store.get("tasks", c.task["id"], c.user)["status"] == expected
    assert c.store.get("enterprise_tool_proposals", row["id"], c.user) == row
    after = await one(c)
    assert after["id"] == row["id"] and [item["phase"] for item in after["history"]] == ["preview", "create"]
    assert after["history"][0] == row["history"][0] and c.brain.calls == c.generation_calls


@pytest.mark.asyncio
@pytest.mark.parametrize("worker_case", [("hybrid", "apply"), ("colony", "apply")], indirect=True)
async def test_actual_current_apply_permission_only_applies_after_real_manual_approval(worker_case, monkeypatch):
    from hive.enterprise.tool_review_waits import EnterpriseReviewWaits

    c = worker_case
    dispatch = c.runtime.tools._dispatch_enterprise
    failures = []
    def observe(*args, **kwargs):
        try:
            return dispatch(*args, **kwargs)
        except Exception:
            import traceback

            failures.append(traceback.format_exc())
            raise
    monkeypatch.setattr(c.runtime.tools, "_dispatch_enterprise", observe)
    for _ in range(4):
        row = await one(c)
    assert "result_id" not in row and row["status"] == "waiting_review"
    process = c.processes.get(c.user, row["review_process_id"])
    approved = c.client.post(f"/api/enterprise/processes/{process['id']}/actions", json={
        "action": "approve", "version": process["version"], "comment": "Actual authenticated owner approved original bytes"})
    assert approved.status_code == 200, approved.text
    EnterpriseReviewWaits(c.store).tick()
    row = await one(c)
    if failures:
        print("\nACTUAL-NATIVE-FAILURES\n" + "\n".join(failures))
    assert row["status"] == "applied" and c.store.get("tasks", c.task["id"], c.user)["status"] == "completed", {
        "native_failures": failures, "proposal": row, "operations": [{key: op.get(key) for key in ("name", "status", "error", "execution_outcome")}
            for op in c.store.list("operations", c.user, c.task["id"])]}
    fact = c.store.get(row["result_kind"], row["result_id"], c.user)
    assert fact["source_id"] == row["source_id"] and c.user.user_id in fact["actual_approval_actor_ids"]
    assert [item["phase"] for item in row["history"]] == ["preview", "create", "attach", "submit", "apply"]
    assert c.brain.calls == c.generation_calls


@pytest.mark.asyncio
@pytest.mark.parametrize("worker_case", [("hybrid", "cross_root_material"), ("colony", "cross_root_material"),
    ("hybrid", "unbound_material"), ("colony", "unbound_material")], indirect=True)
async def test_actual_cross_root_original_or_unbound_material_stays_waiting_input(worker_case):
    c = worker_case
    row = await one(c)
    assert row["status"] == "waiting_input"
    assert c.store.get("tasks", c.task["id"], c.user)["status"] == "waiting_input"
    assert not c.store.list("enterprise_tool_intents", c.user, c.task["id"])
    assert not c.store.list("operations", c.user, c.task["id"])[-1].get("name", "").startswith("enterprise.")
    assert c.brain.calls == c.generation_calls


@pytest.mark.asyncio
async def test_actual_committed_source_archive_loss_recovers_original_key_without_dispatch(worker_case, monkeypatch):
    c = worker_case
    await one(c)
    archive, dispatch = c.runtime.tools.archive, c.runtime.tools._dispatch_enterprise
    creates = []
    def count(*args, **kwargs):
        if args[2]["name"] == "enterprise.supplier.source.create":
            creates.append(args[2]["id"])
        return dispatch(*args, **kwargs)
    def unavailable(task, operation_id, result):
        operation = c.store.get("operations", operation_id, c.user)
        if operation["name"] == "enterprise.supplier.source.create":
            raise OSError("Controlled archive loss after real domain commit")
        return archive(task, operation_id, result)
    monkeypatch.setattr(c.runtime.tools, "_dispatch_enterprise", count)
    monkeypatch.setattr(c.runtime.tools, "archive", unavailable)
    row = await one(c)
    assert row["source_id"] and len(creates) == 1
    operation = c.store.get("operations", row["history"][-1]["operation_id"], c.user)
    assert operation["status"] == "completed" and operation["execution_outcome"] == "confirmed_domain_commit"
    assert operation["receipt"]["archive_unavailable"] and operation["receipt"]["enterprise_reference"]
    original_key = operation["operation_key"]
    row = await one(c)
    assert [item["phase"] for item in row["history"]] == ["preview", "create", "attach"]
    assert row["history"][1]["operation_key"] == original_key and len(creates) == 1
    assert c.brain.calls == c.generation_calls


@pytest.mark.asyncio
async def test_actual_uncommitted_unknown_keeps_original_key_and_never_redispatches(worker_case, monkeypatch):
    c = worker_case
    await one(c)
    dispatch = c.runtime.tools._dispatch_enterprise
    attempts = []
    def interrupted(*args, **kwargs):
        if args[2]["name"] == "enterprise.supplier.source.create":
            attempts.append(args[2]["id"])
            raise TimeoutError("Unknown before any domain commit; never infer success")
        return dispatch(*args, **kwargs)
    monkeypatch.setattr(c.runtime.tools, "_dispatch_enterprise", interrupted)
    row = await one(c)
    pending = row["pending"]
    assert row["status"] == "proposing" and "source_id" not in row
    for _ in range(2):
        row = await one(c)
        assert row["pending"] == pending and "source_id" not in row and row["status"] == "proposing"
    assert len(attempts) == 1 and len(row["history"]) == 1
    assert c.brain.calls == c.generation_calls


@pytest.mark.asyncio
async def test_actual_scheduler_advances_postmodel_without_provider_or_model_budget(worker_case):
    import time

    c = worker_case
    c.runtime.provider_backoffs[c.prep_provider["id"]] = time.time() + 3600
    c.store.update("tasks", c.task["id"], c.user, {"step_budget": 0, "token_budget": 0})
    for _ in range(8):
        await c.runtime.tick()
        if c.runtime.running:
            await asyncio.gather(*c.runtime.running.values())
        task = c.store.get("tasks", c.task["id"], c.user)
        if task["status"] == "waiting_review":
            break
    assert task["status"] == "waiting_review" and task["enterprise_proposal_state"] == "waiting_review", task
    row = c.store.get("enterprise_tool_proposals", task["enterprise_proposal_id"], c.user)
    assert [item["phase"] for item in row["history"]] == ["preview", "create", "attach", "submit"]
    assert c.brain.calls == c.generation_calls


@pytest.mark.asyncio
@pytest.mark.parametrize("action, expected", [("reject", "rejected"), ("cancel", "needs_revision")])
async def test_actual_manual_reject_or_cancel_never_applies_or_marks_completed(worker_case, action, expected):
    from hive.enterprise.tool_review_waits import EnterpriseReviewWaits

    c = worker_case
    for _ in range(4):
        row = await one(c)
    process = c.processes.get(c.user, row["review_process_id"])
    response = c.client.post(f"/api/enterprise/processes/{process['id']}/actions", json={
        "action": action, "version": process["version"], "comment": "Actual authenticated owner declined or stopped"})
    assert response.status_code == 200, response.text
    EnterpriseReviewWaits(c.store).tick()
    row = await one(c)
    assert row["status"] == expected and "result_id" not in row
    assert c.store.get("tasks", c.task["id"], c.user)["status"] == "waiting_input"
    assert [item["phase"] for item in row["history"]] == ["preview", "create", "attach", "submit"]
    assert c.brain.calls == c.generation_calls


@pytest.mark.asyncio
async def test_invalid_preview_projection_does_not_allow_create(worker_case, monkeypatch):
    import json

    c = worker_case
    resolve = c.runtime.tools.resolve_receipt
    def invalid(*args, **kwargs):
        receipt = resolve(*args, **kwargs)
        if receipt.get("protected_access") == "current_authorized_projection":
            value = json.loads(receipt["summary"])
            if isinstance(value, dict) and "preview_valid" in value:
                receipt = {**receipt, "summary": json.dumps({**value, "preview_valid": False, "issues": ["Controlled invalid preflight"]})}
        return receipt
    monkeypatch.setattr(c.runtime.tools, "resolve_receipt", invalid)
    row = await one(c)
    assert row["status"] == "waiting_input" and row["last_issue"] == "preview_not_valid"
    assert not row["history"] and "source_id" not in row
    assert not c.store.list("enterprise_tool_intents", c.user, c.task["id"])
    assert c.brain.calls == c.generation_calls


@pytest.mark.asyncio
async def test_actual_pause_during_committed_effect_keeps_paused_then_recovers_same_key_after_resume(worker_case, monkeypatch):
    from hive.store import ConflictError

    c = worker_case
    await one(c)
    archive = c.runtime.tools.archive
    paused = []
    def control(task, operation_id, result):
        operation = c.store.get("operations", operation_id, c.user)
        if operation["name"] == "enterprise.supplier.source.create":
            paused.append(c.runtime.control(c.user, task["id"], "pause"))
        return archive(task, operation_id, result)
    monkeypatch.setattr(c.runtime.tools, "archive", control)
    with pytest.raises(ConflictError):
        await one(c)
    task = c.store.get("tasks", c.task["id"], c.user)
    row = c.store.get("enterprise_tool_proposals", task["enterprise_proposal_id"], c.user)
    assert task["status"] == "paused" and len(row["history"]) == 1 and len(paused) == 1
    key = row["pending"]["operation_key"]
    operations = [item for item in c.store.list("operations", c.user, c.task["id"]) if item["operation_key"] == key]
    assert len(operations) == 1 and operations[0]["status"] == "completed"
    response = c.client.post(f"/api/enterprise/tool-bridge/tasks/{task['id']}/actions", json={
        "action": "resume", "version": task["version"]})
    assert response.status_code == 200, response.text
    row = await one(c)
    assert row["history"][-1]["operation_key"] == key and row["source_id"] and len(paused) == 1
    assert c.brain.calls == c.generation_calls
