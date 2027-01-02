"""Actual generic quote writes and process recovery across a scoped suspension."""

import copy

import pytest
from test_supplier_support import (  # noqa: F401
    decimal_case,
    decimal_pg_url,
    key,
    mapped_admission,
)
from test_supplier_support import supplier_context as supplier_fixture

from hive.auth import Auth
from hive.enterprise.apps import APP_BY_KEY
from hive.enterprise.lifecycle import LifecycleService
from hive.enterprise.permissions import AccessPolicy
from hive.store import AccessError, ConflictError

supplier_context = supplier_fixture


def quote_request(c, setup, amount="40"):
    c.records.install(c.user, APP_BY_KEY["procurement_sourcing"])
    return {
        "object_key": "supplier_quote", "title": "实际范围内供应商报价", "scope": "team",
        "idempotency_key": key(),
        "values": {
            "purchase_id": setup.purchase["id"], "supplier_id": c.supplier["id"],
            "quantity": "2", "unit": "台", "currency": "CNY", "net_amount": amount,
            "tax_amount": "0", "freight_amount": "0", "total_amount": amount,
            "tax_terms": "本地明确无附加税费", "valid_from": c.today, "valid_until": c.until,
            "delivery_date": c.until, "delivery_terms": "送至实际指定地点", "payment_terms": "验收后审核付款",
        },
    }


def suspend(c, setup):
    return c.gov_applied({
        "operation": "risk", "supplier_id": c.supplier["id"], "policy_id": setup.policy["id"],
        "decision": "suspend", "category": "actual_internal_review",
        "evidence_date": c.today, "description": "本人对照原件批准暂停本范围新增业务",
        "valid_from": c.today, "valid_until": c.until, "reviewer_user_ids": [c.user.user_id],
    })


def snapshot(c):
    with c.store._read_snapshot() as con:
        return {
            "documents": [dict(row) for row in con.execute(
                "SELECT * FROM documents ORDER BY kind,id"
            )],
            "events": [dict(row) for row in con.execute("SELECT * FROM events ORDER BY id")],
        }


def test_pause_blocks_new_quote_edit_and_submit_but_preserves_create_recovery_and_history(supplier_context):
    c = supplier_context
    setup = mapped_admission(c)
    body = quote_request(c, setup)
    row = c.records.create(c.user, body)
    material = c.gov_file(row)
    row = c.records.get(c.user, row["id"])
    definition = c.processes.create_definition(c.user, {
        "name": "新报价真实人工审核", "object_key": "supplier_quote",
        "nodes": [{"id": "review", "type": "approval", "assignee_ids": [c.user.user_id], "next": "end"},
                  {"id": "end", "type": "end"}],
    })
    suspend(c, setup)
    before = snapshot(c)
    assert c.records.create(c.user, body)["id"] == row["id"]
    with pytest.raises(ConflictError, match="暂停"):
        c.records.create(c.user, {**body, "idempotency_key": key()})
    with pytest.raises(ConflictError, match="暂停"):
        c.records.edit(c.user, row["id"], {"version": row["version"], "title": "试图绕过暂停"})
    with pytest.raises(ConflictError, match="暂停"):
        c.processes.start(c.user, {"record_id": row["id"], "definition_id": definition["id"], "idempotency_key": key()})
    assert snapshot(c) == before
    assert c.records.get(c.user, row["id"])["values"] == body["values"]
    assert c.records.history(c.user, row["id"])
    assert c.materials.verify(c.user, material["id"])["bytes"] > 0
    assert row["id"] in c.records.export_csv(c.user, "supplier_quote")


def test_already_started_quote_process_recovers_and_human_review_can_finish_after_pause(supplier_context):
    c = supplier_context
    setup = mapped_admission(c)
    body = quote_request(c, setup)
    row = c.records.create(c.user, body)
    c.gov_file(row)
    definition = c.processes.create_definition(c.user, {
        "name": "暂停前已提交的实际流程", "object_key": "supplier_quote",
        "nodes": [{"id": "review", "type": "approval", "assignee_ids": [c.user.user_id], "next": "end"},
                  {"id": "end", "type": "end"}],
    })
    request = {"record_id": row["id"], "definition_id": definition["id"], "idempotency_key": key()}
    process = c.processes.start(c.user, request)
    assert process["status"] == "waiting_approval"
    suspend(c, setup)
    assert c.processes.start(c.user, request)["id"] == process["id"]
    process = c.processes.act(c.user, process["id"], {
        "version": process["version"], "action": "approve", "comment": "完成原有实际资料审核；不据此解除新增业务暂停",
    })
    assert process["status"] == "completed"
    assert c.records.get(c.user, row["id"])["status"] == "approved"
    assert not c.governance.eligibility_service.eligibility(
        c.user, c.supplier["id"], [setup.purchase["id"]], "order_issue"
    )["eligible"]


def test_quote_schema_migration_is_a_write_gate_and_does_not_bypass_actual_conditional_amount(supplier_context):
    c = supplier_context
    setup = mapped_admission(c)
    body = quote_request(c, setup)
    row = c.records.create(c.user, body)
    data = copy.deepcopy(setup.admission.create_body["data"])
    data.update(previous_admission_id=setup.admission.result["result"]["id"], decision="conditional",
                limits=[{"operation": operation, "currency": "CNY", "maximum_amount": "50"}
                        for operation in ("quote_create", "quote_edit", "quote_submit")])
    c.gov_applied(data)
    assert c.records.edit(c.user, row["id"], {"version": row["version"], "title": "额度内实际改动"})
    expensive = {**body["values"], "total_amount": "60", "net_amount": "60"}
    before = snapshot(c)
    with pytest.raises(ConflictError, match="附条件"):
        c.records.create(c.user, {**body, "values": expensive, "idempotency_key": key()})
    assert snapshot(c) == before
    schema = next(s for s in c.records.schemas(c.user) if s["key"] == "supplier_quote")
    revised = c.records.revise_schema(c.user, "supplier_quote", {
        "version": schema["version"], "fields": schema["fields"] + [{"key": "local_note", "label": "本地说明"}],
    })
    current = c.records.get(c.user, row["id"])
    before = snapshot(c)
    with pytest.raises(ConflictError, match="附条件"):
        c.records.migrate(c.user, row["id"], {"version": current["version"], "target_revision": revised["revision"],
                                             "values": {**expensive, "local_note": "迁移仍核实际金额"}})
    assert snapshot(c) == before


@pytest.mark.parametrize("amount", ["40", "60"])
def test_hidden_quote_amount_cannot_be_compared_by_a_title_only_edit(supplier_context, amount):
    c = supplier_context
    setup = mapped_admission(c)
    body = quote_request(c, setup, amount)
    quote = c.records.create(c.user, body)
    conditional = copy.deepcopy(setup.admission.create_body["data"])
    conditional.update(
        previous_admission_id=setup.admission.result["result"]["id"], decision="conditional",
        limits=[{"operation": "quote_edit", "currency": "CNY", "maximum_amount": "50"}],
    )
    c.gov_applied(conditional)
    auth = Auth(c.store)
    recipient, _ = auth.register(
        key() + "@quote-private.test", "isolated quote authority test password", "未创建原报价的接续人员",
        invite_token=auth.invite(c.user),
    )
    LifecycleService(c.store).handover(c.user, {
        "source_user_id": c.user.user_id, "target_user_id": recipient.user_id,
        "records": [{"record_id": quote["id"], "version": quote["version"]}],
        "reason": "正常移交报价责任，接续人员未参与原始金额录入", "idempotency_key": key(),
    })
    AccessPolicy(c.store).save(c.user, "supplier_quote", {"version": 0, "fields": {
        "total_amount": {"read": [], "write": []}, "net_amount": {"read": [], "write": []},
    }})
    masked = c.records.get(recipient, quote["id"])
    assert masked["owner_id"] == recipient.user_id
    assert masked["access"]["actions"]["update"] is True
    assert "total_amount" not in masked["values"] and "net_amount" not in masked["values"]
    before = snapshot(c)
    # Both amounts must follow the same authority-denied path, without leaking
    # whether the preserved private value falls below the conditional limit.
    with pytest.raises(AccessError):
        c.records.edit(recipient, quote["id"], {"version": masked["version"], "title": "仅改标题也不比较隐藏金额"})
    # Read-only original-key recovery remains available. Resubmitting fields
    # whose write permission was revoked is still rejected by the old policy.
    recovered = c.records.create_status(c.user, body["idempotency_key"])
    assert recovered["found"] and recovered["record"]["id"] == quote["id"]
    assert "total_amount" not in recovered["record"]["values"]
    assert snapshot(c) == before
