"""All four adapters against native services, actual materials and current ACL."""
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from test_enterprise_decimal import decimal_case as decimal_fixture
from test_enterprise_decimal import decimal_pg_url as postgres_fixture
from test_enterprise_fulfillment import build_case

from hive.auth import SecretVault
from hive.enterprise.reconciliation import ReconciliationService
from hive.enterprise.work_items import WorkItemService
from hive.models import Decision, TaskCreate
from hive.runtime import Runtime

decimal_case = decimal_fixture
decimal_pg_url = postgres_fixture


def drain(service, now=None):
    for _ in range(5):
        service.tick(now=now, limit=1000)


def test_real_fulfillment_source_submission_does_not_fake_acceptance(decimal_case):
    store, _, _ = decimal_case
    c = build_case(store)
    chain = c.chain()
    plan = c.service.create(c.owner, chain["project"]["id"], c.body(chain, assignee=c.member))["plan"]
    work = WorkItemService(store)
    drain(work)
    item = work.list(c.member)["items"][0]
    assert item["source"] == "fulfillment" and item["due_at"] == plan["deadline_at"]
    assert item["actions"] == ["start", "submit", "transfer"]
    plan = c.action(plan, "start", actor=c.member)
    plan = c.action(plan, "submit", actor=c.member)
    drain(work)
    assert c.service.inbox(c.member)["items"][0]["state"] == "awaiting_acceptance"
    assert work.list(c.member)["items"][0]["source_status"] == "awaiting_acceptance"
    # Genuine physical acceptance, not notification acknowledgement, closes it.
    c.accept(chain)
    c.service.tick()
    drain(work)
    assert work.list(c.member)["items"] == []
    assert work.get(c.member, item["id"])["state"] == "closed"


def test_actual_acceptance_reversal_reopens_fulfillment_as_new_attention_stage(decimal_case):
    store, _, _ = decimal_case
    c = build_case(store)
    chain = c.chain()
    c.service.create(c.owner, chain["project"]["id"], c.body(chain, assignee=c.member))
    work = WorkItemService(store)
    drain(work)
    first = work.list(c.member, source="fulfillment")["items"][0]
    acceptance = c.accept(chain)
    c.service.tick()
    drain(work)
    assert work.get(c.member, first["id"])["state"] == "closed"
    assert work.list(c.member, source="fulfillment")["items"] == []
    c.revenue.reverse(c.owner, "acceptance", acceptance["id"], {
        "version": store.get("enterprise_records", chain["deliverable"]["id"], c.owner)["version"],
        "idempotency_key": uuid4().hex, "reason": "真实物理验收显式冲销，恢复人工核对"})
    c.service.tick()
    drain(work)
    current = work.list(c.member, source="fulfillment")["items"]
    assert len(current) == 1
    assert current[0]["id"] != first["id"] and current[0]["source_status"] == "completion_invalidated"
    assert work.get(c.member, first["id"])["state"] == "closed"


def test_actual_overdue_reconciliation_cannot_be_closed_by_work_notification(decimal_case):
    from hive.enterprise.apps import APP_BY_KEY

    store, _, _ = decimal_case
    c = build_case(store)
    c.records.install(c.owner, APP_BY_KEY["finance"])
    chain = c.chain()
    acceptance = c.accept(chain)
    receivable, _ = c.create("receivable", {"counterparty": chain["customer"]["values"]["company_name"],
                "amount": "1000", "currency": "CNY", "due_date": "2026-11-01"})
    recognition = c.revenue.recognize_receivable(c.owner, receivable["id"], {
        "version": c.store.get("enterprise_records", receivable["id"], c.owner)["version"],
        "idempotency_key": uuid4().hex, "acceptance_id": acceptance["id"], "recognized_date": "2026-11-01",
        "evidence": "核对真实交付原件与本地应收记录"})["recognition"]
    reconciliation = ReconciliationService(store, c.materials, c.revenue)
    case = reconciliation.scan(c.owner, {"record_id": receivable["id"], "as_of": "2026-11-12",
        "timezone": "Asia/Shanghai", "idempotency_key": uuid4().hex})["cases"][0]
    work = WorkItemService(store)
    work.sources.reconciliation = reconciliation
    drain(work)
    items = work.list(c.owner, source="reconciliation")["items"]
    assert len(items) == 1 and items[0]["source_id"] == case["id"]
    notification = next(n for n in work.notifications(c.owner)["items"] if n["item"]["source_id"] == case["id"])
    work.mark_read(c.owner, notification["id"], {"version": notification["version"], "idempotency_key": uuid4().hex})
    assert reconciliation.get(c.owner, case["id"])["case"]["state"] == "open"
    receipt = c.revenue.record_collection(c.owner, {"version": c.store.get("enterprise_records", receivable["id"], c.owner)["version"],
        "idempotency_key": uuid4().hex, "recognition_id": recognition["id"], "source_system": "manual-local",
        "source_reference": uuid4().hex, "customer_id": chain["customer"]["id"], "amount": "1000", "currency": "CNY",
        "received_date": "2026-11-12", "evidence": "明确本地人工收款凭证，并非银行到账证明"})["receipt"]
    c.revenue.reconcile_collection(c.owner, receipt["id"], {"version": c.store.get("enterprise_records", receivable["id"], c.owner)["version"], "idempotency_key": uuid4().hex})
    current = reconciliation.get(c.owner, case["id"])["case"]
    reconciliation.action(c.owner, case["id"], {"version": current["version"], "idempotency_key": uuid4().hex,
        "action": "resolve", "disposition": "corrected", "evidence": "当前本地收款匹配已清余额，核对后正式解决"})
    drain(work)
    assert work.list(c.owner, source="reconciliation")["items"] == []


@pytest.mark.asyncio
async def test_actual_runtime_explicit_help_is_actionable_but_arbitrary_failure_is_not(decimal_case, tmp_path):
    store, owner, _ = decimal_case
    runtime = Runtime(store, SecretVault(tmp_path), tmp_path)
    task = runtime.create_task(owner, TaskCreate(title="须用户补充原件", goal="等待本人确认研究范围"))
    task = runtime.claim(owner, task["id"])
    await runtime.apply(owner, task, Decision(action="help", help_kind="scope", summary="请本人明确审批原件适用范围"))
    work = runtime.enterprise_work_items
    drain(work)
    items = work.list(owner, source="task")["items"]
    assert len(items) == 1 and items[0]["href"] == '/legacy/?task=' + task["id"]
    other = runtime.create_task(owner, TaskCreate(title="普通内部瞬态失败", goal="不自动变人工事项"))
    store.update("tasks", other["id"], owner, {"status": "blocked", "error": "temporary provider fault"})
    drain(work)
    assert len(work.list(owner, source="task")["items"]) == 1
    runtime.control(owner, task["id"], "cancel")
    drain(work)
    assert work.list(owner, source="task")["items"] == []


def test_explicit_current_participant_escalation_not_assignment_or_approval(work_case):
    c = work_case
    c.processes.act(c.reviewer, c.process["id"], {"version": c.process["version"], "action": "transfer",
                    "target_user_id": c.owner.user_id, "comment": "发起人正式复核"})
    now = datetime.now(UTC)
    drain(c.service, now)
    item = c.service.list(c.owner)["items"][0]
    body = {"version": item["version"], "source_version": item["source_version"], "idempotency_key": uuid4().hex,
            "due_at": (now - timedelta(minutes=31)).isoformat(), "reason": "超时后明确站内升级给原参与审核人",
            "escalate_after_minutes": 30, "escalate_user_ids": [c.reviewer.user_id]}
    c.service.schedule(c.owner, item["id"], body)
    drain(c.service, now)
    escalation = c.service.list(c.reviewer)["items"]
    assert len(escalation) == 1 and escalation[0]["recipient_role"] == "escalation" and escalation[0]["actions"] == []
    assert [n["phase"] for n in c.service.notifications(c.reviewer)["items"] if n["item"]["recipient_role"] == "escalation"] == ["escalated"]
    drain(c.service, now + timedelta(minutes=1))
    assert len(c.service.list(c.reviewer)["items"]) == 1
    actual = c.processes.get(c.owner, c.process["id"])
    assert actual["assignee_ids"] == [c.owner.user_id] and actual["status"] == "waiting_approval"
    c.processes.act(c.owner, actual["id"], {"version": actual["version"], "action": "approve", "comment": "本人正式批准"})
    drain(c.service, now + timedelta(minutes=2))
    assert c.service.list(c.reviewer)["items"] == []


from test_enterprise_work_items import work_case as work_fixture

work_case = work_fixture
