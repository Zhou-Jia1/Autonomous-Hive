import hashlib
import io
import json
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager

import pytest
from test_enterprise_tool_adapter_support import adapter_case as adapter_fixture
from test_enterprise_tool_adapter_support import supplier_context  # noqa: F401
from test_supplier_support import decimal_case, decimal_pg_url  # noqa: F401

from hive.enterprise.supplier_governance_contract import REGISTRATIONS
from hive.enterprise.tool_adapters import RESULT_REFS
from hive.enterprise.tool_delegations import RESOURCE_BINDINGS
from hive.enterprise.tool_intents import INTENTS
from hive.enterprise.tool_invocation import invocation_scope
from hive.enterprise.tool_models import TOOL_INPUTS, TOOL_NAMES
from hive.enterprise.tool_review_context import user_review_scope
from hive.store import AccessError, ConflictError

adapter_case = adapter_fixture


def create(c, name="register-a"):
    args = c.registration(name)
    receipt = c.run("enterprise.supplier.source.create", args)
    intent = c.intent(receipt)
    source = c.c.records.get(c.user, intent["outcome"]["source_id"])
    return args, receipt, intent, source


def attach(c, source, name="attach-a"):
    data = b"actual immutable private task input, not external certification"
    original = c.tools.materials.upload(c.user, c.task["id"], "input.txt", io.BytesIO(data))
    args = {
        "intent_id": name,
        "source_id": source["id"],
        "source_version": source["version"],
        "origin": {
            "kind": "task_input",
            "material_id": original["id"],
            "expected_sha256": hashlib.sha256(data).hexdigest(),
            "expected_bytes": len(data),
            "display_name": "supplier-original.txt",
        },
    }
    receipt = c.run("enterprise.materials.attach", args)
    intent = c.intent(receipt)
    return args, receipt, intent, c.c.records.get(c.user, source["id"])


def submit(c, source, name="submit-a"):
    args = {"intent_id": name, "source_id": source["id"], "source_version": source["version"]}
    receipt = c.run("enterprise.review.submit", args)
    intent = c.intent(receipt)
    return args, receipt, intent, c.c.processes.get(c.user, intent["outcome"]["result_id"])


def approve(c, process, *, trusted=True, action="approve"):
    body = {"version": process["version"], "action": action, "comment": "本人对照实际原件独立处理"}
    if trusted:
        with user_review_scope(c.user):
            return c.c.processes.act(c.user, process["id"], body)
    return c.c.processes.act(c.user, process["id"], body)


def test_unhooked_host_fails_before_source_or_intent_side_effect(adapter_case, monkeypatch):
    c = adapter_case
    monkeypatch.setattr(c.adapter.supplier, "bridge_effects_protocol", None, raising=False)
    before = len(c.c.store.list("enterprise_records", c.user))
    with pytest.raises(AccessError):
        c.run("enterprise.supplier.source.create", c.registration())
    assert len(c.c.store.list("enterprise_records", c.user)) == before
    assert not c.c.store.list(INTENTS, c.user)


def test_registry_is_exact_closed_inputs_and_decision_arguments_cannot_be_replaced(adapter_case):
    c = adapter_case
    assert set(TOOL_INPUTS) == set(TOOL_NAMES) and len(TOOL_NAMES) == 15
    assert not any(
        any(word in name for word in ["approve", "reject", "transfer", "execute", "grant"])
        for name in TOOL_NAMES
    )
    args = {"supplier_id": c.c.supplier["id"]}
    inv = c.mint("enterprise.supplier.summary", args)
    with pytest.raises(AccessError):
        c.adapter.execute(inv, {"supplier_id": "unbound-sensitive"})
    with pytest.raises(ValueError):
        c.run("enterprise.supplier.options", {"actor_kind": "human"})
    receipt = c.run("enterprise.supplier.options", {})
    assert set(receipt) == {"protocol", "adapter", "reference_id", "status", "protected"}
    assert "supplier_data" not in json.dumps(receipt)


def test_formal_preview_and_bound_purchase_eligibility_return_only_protected_refs(adapter_case):
    c = adapter_case
    before = len(c.c.store.list("enterprise_records", c.user))
    request = c.registration()["request"]
    preview = c.run("enterprise.supplier.source.preview", {"request": request})
    assert preview["protected"] and preview["status"] == "available"
    assert len(c.c.store.list("enterprise_records", c.user)) == before
    assert not c.c.store.list(INTENTS, c.user)
    result = c.run(
        "enterprise.supplier.eligibility",
        {"supplier_id": c.c.supplier["id"], "purchase_id": c.purchase["id"], "operation": "order_issue"},
    )
    assert result["protected"] and "eligible" not in result
    with pytest.raises(AccessError):
        c.run(
            "enterprise.supplier.eligibility",
            {
                "supplier_id": c.c.supplier["id"],
                "purchase_id": "unknown-outside-bound-purchase",
                "operation": "order_issue",
            },
        )


def test_actual_create_same_intent_new_decision_original_domain_key_and_binding(adapter_case):
    c = adapter_case
    args, _receipt, intent, source = create(c)
    assert source["execution_origin"] == intent["origin"]
    assert source["execution_origin"]["actor_kind"] == "agent"
    assert intent["domain_key"] != intent["origin"]["operation_key"]
    assert intent["request_digest"] == source["values"]["request_digest"]
    again = c.run("enterprise.supplier.source.create", args)
    replay = c.intent(again)
    assert replay["outcome"] == intent["outcome"] and replay["origin"] == intent["origin"]
    assert len(c.c.store.list(INTENTS, c.user)) == len(c.c.store.list(RESOURCE_BINDINGS, c.user)) == 1
    with pytest.raises(ConflictError):
        c.run(
            "enterprise.supplier.source.create", {**args, "request": {**args["request"], "reason": "changed"}}
        )
    # Binding authorizer consumes committed intent + real first revision/command.
    read = c.run("enterprise.supplier.source.read", {"source_id": source["id"]})
    assert read["protected"] and read["status"] == "available"


def test_actual_source_material_manual_review_apply_and_all_read_status_tools(adapter_case):
    c = adapter_case
    _, _, _created, source = create(c)
    attach_args, _, material, source = attach(c, source)
    _, review_receipt, _review, process = submit(c, source)
    assert review_receipt["status"] == "waiting_review"
    assert process["status"] == "waiting_approval"
    assert c.run("enterprise.review.read", {"process_id": process["id"]})["protected"]
    assert c.run("enterprise.review.status", {"intent_id": "submit-a"})["status"] == "waiting_review"
    assert c.run("enterprise.materials.list", {"record_id": source["id"]})["protected"]
    assert c.run(
        "enterprise.materials.read", {"material_id": material["outcome"]["result_id"], "view": "text"}
    )["protected"]
    assert (
        c.run("enterprise.materials.status", {"source_id": source["id"], "intent_id": "attach-a"})["status"]
        == "committed"
    )
    before = c.c.records.get(c.user, source["id"])
    args = {
        "intent_id": "apply-before",
        "source_id": source["id"],
        "source_version": before["version"],
        "material_id": material["outcome"]["result_id"],
    }
    with pytest.raises(ConflictError):
        c.run("enterprise.supplier.source.apply", args)
    assert not c.c.store.list(REGISTRATIONS, c.user)
    approve(c, process)
    approved = c.c.records.get(c.user, source["id"])
    args = {
        "intent_id": "apply-approved",
        "source_id": source["id"],
        "source_version": approved["version"],
        "material_id": material["outcome"]["result_id"],
    }
    applied = c.run("enterprise.supplier.source.apply", args)
    assert applied["status"] == "committed" and len(c.c.store.list(REGISTRATIONS, c.user)) == 1
    assert (
        c.run("enterprise.supplier.command.status", {"intent_id": "register-a", "action": "create"})["status"]
        == "committed"
    )
    assert (
        c.run("enterprise.supplier.command.status", {"intent_id": "apply-approved", "action": "apply"})[
            "status"
        ]
        == "committed"
    )
    assert c.run("enterprise.review.status", {"intent_id": "submit-a"})["status"] == "committed"
    assert c.run("enterprise.supplier.summary", {"supplier_id": c.c.supplier["id"]})["protected"]
    assert c.run("enterprise.materials.attach", attach_args)["status"] == "committed"
    for receipt in c.c.store.list(RESULT_REFS, c.user):
        assert "result" not in receipt and "contacts" not in receipt and receipt["scope"] == "private"


def test_untrusted_service_approval_does_not_satisfy_new_bridge_source(adapter_case):
    c = adapter_case
    _, _, _, source = create(c)
    _, _, material, source = attach(c, source)
    _, _, _, process = submit(c, source)
    approve(c, process, trusted=False)
    approved = c.c.records.get(c.user, source["id"])
    with pytest.raises(ConflictError):
        c.run(
            "enterprise.supplier.source.apply",
            {
                "intent_id": "no-channel-apply",
                "source_id": source["id"],
                "source_version": approved["version"],
                "material_id": material["outcome"]["result_id"],
            },
        )
    assert not c.c.store.list(REGISTRATIONS, c.user)


def test_actual_rejection_is_waiting_outcome_then_rejected_without_resubmit(adapter_case):
    c = adapter_case
    _, _, _, source = create(c)
    _, _, _, source = attach(c, source)
    args, _, _, process = submit(c, source)
    approve(c, process, action="reject")
    assert c.run("enterprise.review.status", {"intent_id": "submit-a"})["status"] == "rejected"
    assert c.run("enterprise.review.submit", args)["status"] == "rejected"
    assert len(c.c.store.list("enterprise_processes", c.user)) >= 1
    assert not c.c.store.list(REGISTRATIONS, c.user)


def test_post_commit_response_loss_recovers_original_create_without_new_source(adapter_case, monkeypatch):
    c = adapter_case
    args = c.registration("lost-create")
    original = c.adapter.supplier.create

    def lost(*a, **kw):
        original(*a, **kw)
        raise TimeoutError("synthetic transport response lost after COMMIT")

    monkeypatch.setattr(c.adapter.supplier, "create", lost)
    with pytest.raises(TimeoutError):
        c.run("enterprise.supplier.source.create", args)
    intents = c.c.store.list(INTENTS, c.user)
    assert len(intents) == 1 and intents[0]["committed"]
    first = intents[0]
    monkeypatch.setattr(c.adapter.supplier, "create", original)
    recovered = c.run("enterprise.supplier.source.create", args)
    assert c.intent(recovered)["outcome"] == first["outcome"]
    assert c.intent(recovered)["origin"] == first["origin"]


def test_agent_invocation_cannot_approve_or_enter_user_review_scope(adapter_case):
    c = adapter_case
    args = c.registration()
    invocation = c.mint("enterprise.supplier.source.create", args)
    with invocation_scope(invocation):
        with pytest.raises(AccessError), user_review_scope(c.user):
            pass
        with pytest.raises(AccessError):
            c.c.processes.act(c.user, "not-an-actual-process", {"version": 1, "action": "approve"})


def test_binding_failure_rolls_back_real_source_command_and_commit_together(adapter_case, monkeypatch):
    c = adapter_case
    before = len(c.c.store.list("enterprise_records", c.user))
    original = c.c.store._create

    def fail_binding(connection, kind, *args, **kwargs):
        if kind == RESOURCE_BINDINGS:
            raise RuntimeError("synthetic binding persistence failure")
        return original(connection, kind, *args, **kwargs)

    monkeypatch.setattr(c.c.store, "_create", fail_binding)
    with pytest.raises(RuntimeError):
        c.run("enterprise.supplier.source.create", c.registration("atomic-source"))
    assert len(c.c.store.list("enterprise_records", c.user)) == before
    assert not c.c.store.list("enterprise_supplier_governance_commands", c.user)
    assert not c.c.store.list(RESOURCE_BINDINGS, c.user)
    intents = c.c.store.list(INTENTS, c.user)
    assert len(intents) == 1 and not intents[0]["committed"] and intents[0]["outcome"] is None


@pytest.mark.parametrize(
    "fault", ["binding_digest", "missing_origin", "missing_first_origin", "missing_committed_outcome"]
)
def test_actual_derived_source_rejects_corrupted_provenance_not_a_legacy_fallback(adapter_case, fault):
    c = adapter_case
    _, _, intent, source = create(c)
    with c.c.store._transaction() as connection:
        if fault == "binding_digest":
            row = c.c.store.list(RESOURCE_BINDINGS, c.user)[0]
            c.c.store._update(connection, row, c.user, {"request_digest": "0" * 64})
        elif fault == "missing_committed_outcome":
            c.c.store._update(connection, intent, c.user, {"outcome": None})
        elif fault == "missing_origin":
            c.c.store._update(connection, source, c.user, {"execution_origin": None})
        else:
            first = c.adapter.supplier.base.first(connection, c.user, source)
            c.c.store._update(connection, first, c.user, {"execution_origin": None})
    with pytest.raises((AccessError, ConflictError)):
        c.run("enterprise.supplier.source.read", {"source_id": source["id"]})


def test_original_attach_recovers_after_commit_loss_without_reopening_changed_workspace(
    adapter_case, monkeypatch
):
    c = adapter_case
    _, _, _, source = create(c)
    data = b"generated internal proposal, explicitly not official evidence"
    workspace = c.tools.workspace(c.c.store.get("tasks", c.task["id"], c.user))
    path = workspace / "proposal.txt"
    path.write_bytes(data)
    args = {
        "intent_id": "lost-generated-upload",
        "source_id": source["id"],
        "source_version": source["version"],
        "origin": {
            "kind": "workspace_generated",
            "relative_path": "proposal.txt",
            "display_name": "proposal.txt",
            "expected_sha256": hashlib.sha256(data).hexdigest(),
            "expected_bytes": len(data),
        },
    }
    original = c.adapter.record_materials.upload

    def lost(*a, **kw):
        original(*a, **kw)
        raise TimeoutError("synthetic upload response lost after COMMIT")

    monkeypatch.setattr(c.adapter.record_materials, "upload", lost)
    with pytest.raises(TimeoutError):
        c.run("enterprise.materials.attach", args)
    path.write_bytes(b"changed workspace after actual upload")
    monkeypatch.setattr(c.adapter.record_materials, "upload", original)
    receipt = c.run("enterprise.materials.attach", args)
    intent = c.intent(receipt)
    assert receipt["status"] == "committed"
    actual = c.c.store.get("enterprise_record_materials", intent["outcome"]["result_id"], c.user)
    assert actual["execution_origin"]["material_origin"]["kind"] == "workspace_generated"
    assert actual["bytes"] == len(data) and len(c.c.materials.list(c.user, source["id"])) == 1


def test_apply_commit_loss_keeps_fact_and_original_source_version_replays(adapter_case, monkeypatch):
    c = adapter_case
    _, _, _, source = create(c)
    _, _, material, source = attach(c, source)
    _, _, _, process = submit(c, source)
    approve(c, process)
    approved = c.c.records.get(c.user, source["id"])
    args = {
        "intent_id": "lost-apply",
        "source_id": source["id"],
        "source_version": approved["version"],
        "material_id": material["outcome"]["result_id"],
    }
    original = c.adapter.supplier.apply

    def lost(*a, **kw):
        original(*a, **kw)
        raise TimeoutError("synthetic apply response lost after COMMIT")

    monkeypatch.setattr(c.adapter.supplier, "apply", lost)
    with pytest.raises(TimeoutError):
        c.run("enterprise.supplier.source.apply", args)
    monkeypatch.setattr(c.adapter.supplier, "apply", original)
    assert c.run("enterprise.supplier.source.apply", args)["status"] == "committed"
    assert len(c.c.store.list(REGISTRATIONS, c.user)) == 1
    assert c.c.records.get(c.user, source["id"])["version"] > args["source_version"]


def test_submit_commit_loss_restores_waiting_review_then_authenticated_completion(adapter_case, monkeypatch):
    c = adapter_case
    _, _, _, source = create(c)
    _, _, _, source = attach(c, source)
    args = {"intent_id": "lost-submit", "source_id": source["id"], "source_version": source["version"]}
    original = c.adapter.processes.start

    def lost(*a, **kw):
        original(*a, **kw)
        raise TimeoutError("synthetic submit response lost after COMMIT")

    monkeypatch.setattr(c.adapter.processes, "start", lost)
    with pytest.raises(TimeoutError):
        c.run("enterprise.review.submit", args)
    monkeypatch.setattr(c.adapter.processes, "start", original)
    receipt = c.run("enterprise.review.submit", args)
    intent = c.intent(receipt)
    assert receipt["status"] == "waiting_review"
    process = c.c.processes.get(c.user, intent["outcome"]["result_id"])
    approve(c, process)
    assert c.run("enterprise.review.status", {"intent_id": "lost-submit"})["status"] == "committed"


def test_revoked_after_stable_spool_denies_actual_upload_transaction(adapter_case, monkeypatch):
    c = adapter_case
    _, _, _, source = create(c)
    data = b"actual root private original"
    original = c.tools.materials.upload(c.user, c.task["id"], "input.txt", io.BytesIO(data))
    args = {
        "intent_id": "revoke-after-spool",
        "source_id": source["id"],
        "source_version": source["version"],
        "origin": {
            "kind": "task_input",
            "material_id": original["id"],
            "expected_sha256": original["sha256"],
            "expected_bytes": len(data),
            "display_name": "private-original.txt",
        },
    }
    old_spool = c.adapter.materials.spool

    @contextmanager
    def revoke_after_copy(*a, **kw):
        with old_spool(*a, **kw) as stable:
            # Independent user control context, not a fabricated Agent approval.
            with ThreadPoolExecutor(max_workers=1) as pool:
                pool.submit(
                    c.delegation_service.revoke,
                    c.user,
                    c.delegation["id"],
                    c.delegation["version"],
                    "本人在文件复制完成后撤销业务委托",
                ).result(timeout=10)
            yield stable

    monkeypatch.setattr(c.adapter.materials, "spool", revoke_after_copy)
    with pytest.raises(AccessError):
        c.run("enterprise.materials.attach", args)
    assert c.c.materials.list(c.user, source["id"]) == []
    assert c.c.records.get(c.user, source["id"])["version"] == source["version"]


def test_current_narrow_keeps_original_source_status_but_denies_create_scope(adapter_case):
    c = adapter_case
    args, _, _intent, source = create(c)
    c.delegation_service.narrow(
        c.user,
        c.delegation["id"],
        {
            "version": c.delegation["version"],
            "tool_names": ["enterprise.supplier.command.status", "enterprise.supplier.source.read"],
            "supplier_operations": ["registration"],
            "resource_bindings": {"supplier_ids": [c.c.supplier["id"]]},
            "allow_descendants": False,
            "expires_at": None,
            "reason": "本人只保留原结果核对与读取",
        },
    )
    with pytest.raises(AccessError):
        c.run("enterprise.supplier.source.create", args)
    receipt = c.run("enterprise.supplier.command.status", {"intent_id": "register-a", "action": "create"})
    assert receipt["status"] == "committed"
    assert c.run("enterprise.supplier.source.read", {"source_id": source["id"]})["protected"]
    with pytest.raises(ValueError):
        c.run("enterprise.supplier.command.status", {"intent_id": "register-a", "action": "attach"})
