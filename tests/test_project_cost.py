"""Actual approved project, budget, expense and work records on both databases."""
import io
import uuid
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import pytest
from test_enterprise_decimal import decimal_case as decimal_fixture
from test_enterprise_decimal import decimal_pg_url as decimal_pg_fixture

from hive.auth import Auth
from hive.enterprise.apps import APP_BY_KEY
from hive.enterprise.materials import RecordMaterials
from hive.enterprise.permissions import AccessPolicy
from hive.enterprise.processes import ProcessService
from hive.enterprise.procurement import RESERVATIONS, ProcurementService
from hive.enterprise.project_cost import BASELINES, COSTS, REVERSALS, ProjectCostService
from hive.enterprise.records import RECORDS
from hive.store import AccessError, ConflictError

decimal_case = decimal_fixture
decimal_pg_url = decimal_pg_fixture


@pytest.fixture
def project_cost(decimal_case):
    store, user, records = decimal_case
    auth = Auth(store)
    member, _ = auth.register("cost-member@test.local", "project cost password", "成员", invite_token=auth.invite(user))
    for key in ("finance", "projects", "procurement", "project_finance"):
        records.install(user, APP_BY_KEY[key])
    processes = ProcessService(store, None)
    definition = processes.create_definition(user, {"name": "真实批准资料", "nodes": [{"id": "end", "type": "end"}]})
    materials, service, procurement = RecordMaterials(store), ProjectCostService(store), ProcurementService(store)

    def current(record):
        return store.get(RECORDS, record["id"], user)

    def create(key, values, *, material=False, approve=True, actor=user):
        record = records.create(actor, {"object_key": key, "title": key, "values": values, "scope": "team"})
        uploaded = None
        if material:
            uploaded = materials.upload(actor, record["id"], record["version"], uuid.uuid4().hex, "evidence.txt", io.BytesIO(b"actual approved cost basis"))["material"]
        if approve:
            processes.start(actor, {"record_id": record["id"], "definition_id": definition["id"], "idempotency_key": record["id"]})
        return current(record), uploaded

    def budget(amount="1000"):
        return create("budget_plan", {"department": "部门", "period": "2026", "planned_amount": amount, "currency": "CNY", "purpose": "项目资金"})[0]

    def project():
        return create("project", {"manager": "经理", "due_date": "2026-11-30", "scope": "批准项目范围", "budget": "999999"})[0]

    def baseline(p, b, amount="600", previous=None, absorb=()):
        source = create("project_baseline", {"project_id": p["id"], "budget_id": b["id"], "amount": amount,
            "currency": "CNY", "scope_statement": "经批准的范围", "deliverables": "文档交付", "responsible_user_id": user.user_id, "change_reason": "明确基线批准"})[0]
        body = {"version": current(source)["version"], "project_version": current(p)["version"], "budget_version": current(b)["version"], "idempotency_key": uuid.uuid4().hex,
                "previous_baseline_id": previous["id"] if previous else None, "absorb_purchase_ids": list(absorb)}
        return service.activate_baseline(user, source["id"], body)["baseline"], source, body

    def expense(amount="100"):
        return create("expense", {"category": "差旅", "amount": amount, "currency": "CNY", "expense_date": "2026-11-10", "purpose": "项目实际投入"}, material=True)

    def post(p, source, material, active, key=None, receipt=None, time=False):
        body = {"version": current(p)["version"], "source_version": current(source)["version"], "baseline_id": active["id"],
            "material_id": material["id"], "evidence": "核对批准原件", "source_system": "manual-test", "source_reference": key or source["id"], "idempotency_key": key or source["id"],
            "purchase_receipt_id": receipt["id"] if receipt else None}
        return service.post_cost(user, p["id"], source["id"], body, time_entry=time), body

    return SimpleNamespace(**locals())


def test_approved_baseline_expense_and_hours_are_one_exact_project_basis(project_cost):
    c = project_cost
    p, b = c.project(), c.budget()
    original = c.current(p)
    active, source, _ = c.baseline(p, b)
    assert c.current(p)["values"] == original["values"]
    exp, material = c.expense("100.01")
    result, body = c.post(p, exp, material, active)
    assert result["summary"]["totals"]["actual_cost"] == "100.01"
    assert c.service.post_cost(c.user, p["id"], exp["id"], body)["replayed"]
    time, time_material = c.create("project_time_entry", {"project_id": p["id"], "member_id": c.member.user_id, "work_date": "2026-11-10", "hours": "2.5", "hourly_rate": "20.00", "currency": "CNY", "description": "实际工作"}, material=True)
    posted, _ = c.post(p, time, time_material, active, time=True)
    totals = posted["summary"]["totals"]
    assert totals["time_cost"] == "50" and totals["actual_cost"] == "150.01" and totals["available_amount"] == "449.99"
    c.service.reverse(c.user, result["entry"]["id"], {"version": c.current(p)["version"], "reason": "核对后冲销", "idempotency_key": "reverse"})
    assert c.service.summary(c.user, p["id"])["totals"]["actual_cost"] == "50"
    assert len(c.store.list(COSTS, c.user)) == 2 and len(c.store.list(REVERSALS, c.user)) == 1
    assert c.current(source)["status"] == "approved"


def test_two_projects_cannot_allocate_same_department_funds_twice(project_cost):
    c = project_cost
    b, p1, p2 = c.budget(), c.project(), c.project()
    c.baseline(p1, b, "600")
    with pytest.raises(ConflictError, match="额度不足"):
        c.baseline(p2, b, "500")
    assert len(c.store.list(BASELINES, c.user)) == 1
    assert c.procurement.summary(c.user, b["id"])["available_amount"] == "400"


def test_source_and_origin_are_unique_across_projects_even_after_reversal(project_cost):
    c = project_cost
    b, p1, p2 = c.budget("2000"), c.project(), c.project()
    a1, _, _ = c.baseline(p1, b, "600")
    a2, _, _ = c.baseline(p2, b, "600")
    exp, material = c.expense()
    first, _ = c.post(p1, exp, material, a1)
    with pytest.raises(ConflictError, match="已计入"):
        c.post(p2, exp, material, a2, "different-command")
    c.service.reverse(c.user, first["entry"]["id"], {"version": c.current(p1)["version"], "reason": "保留原来源", "idempotency_key": "reverse"})
    with pytest.raises(ConflictError, match="已计入"):
        c.post(p2, exp, material, a2, "third-command")


def test_hidden_cost_fields_keep_empty_and_populated_totals_restricted(project_cost):
    c = project_cost
    p, b = c.project(), c.budget()
    active, _, _ = c.baseline(p, b)
    AccessPolicy(c.store).save(c.user, "expense", {"version": 0, "fields": {"amount": {"read": [{"type": "owner"}]}}})
    before = c.service.summary(c.member, p["id"])
    exp, material = c.expense()
    c.post(p, exp, material, active)
    after = c.service.summary(c.member, p["id"])
    assert before["totals_visibility"] == after["totals_visibility"] == "restricted"
    assert before["totals"] == after["totals"] and not after["entries"]


def test_same_project_shows_contract_receivable_matches_and_costs_together(project_cost):
    c = project_cost
    for key in ("crm", "contracts"):
        c.records.install(c.user, APP_BY_KEY[key])
    p, b = c.project(), c.budget("2000")
    baseline, _, _ = c.baseline(p, b, "800")
    customer = c.create("customer", {"customer_code": "linked-project", "company_name": "项目客户"})[0]
    contract = c.create("contract", {"counterparty": "项目客户", "amount": "1200", "currency": "CNY", "terms": "项目验收后回款"})[0]
    obligation = c.create("contract_obligation", {"contract_id": contract["id"], "owner": "负责人", "requirement": "交付核验"})[0]
    deliverable, material = c.create("deliverable", {"project_id": p["id"], "acceptance": "查阅实际成果"}, material=True)
    body = {"version": c.current(deliverable)["version"], "material_id": material["id"],
            "accepted_date": "2026-11-10", "confirmed_by": "验收人", "evidence": "批准原件与范围核验", "idempotency_key": "income-accept"}
    for key, record in {"customer": customer, "project": p, "contract": contract, "obligation": obligation}.items():
        body[key + "_id"] = record["id"]
        body[key + "_version"] = c.current(record)["version"]
    revenue = c.service.revenue
    acceptance = revenue.accept_deliverable(c.user, deliverable["id"], body)["acceptance"]
    receivable = c.create("receivable", {"counterparty": "项目客户", "amount": "1200", "currency": "CNY", "due_date": "2026-11-30"})[0]
    recognized = revenue.recognize_receivable(c.user, receivable["id"], {"version": c.current(receivable)["version"],
        "acceptance_id": acceptance["id"], "recognized_date": "2026-11-10", "evidence": "项目合同实文件", "idempotency_key": "income-recognize"})["recognition"]
    receipt = revenue.record_collection(c.user, {"version": c.current(receivable)["version"], "recognition_id": recognized["id"],
        "source_system": "manual", "source_reference": "project-collection", "customer_id": customer["id"],
        "amount": "400", "currency": "CNY", "received_date": "2026-11-10", "evidence": "实际本地凭据", "idempotency_key": "income-receipt"})["receipt"]
    revenue.reconcile_collection(c.user, receipt["id"], {"version": c.current(receivable)["version"], "idempotency_key": "income-match"})
    exp, exp_material = c.expense("200.01")
    c.post(p, exp, exp_material, baseline)
    summary = c.service.summary(c.user, p["id"])
    assert summary["totals_visibility"] == "full"
    assert summary["totals"]["actual_cost"] == "200.01"
    assert summary["totals"]["recognized_revenue"] == "1200"
    assert summary["totals"]["matched_revenue"] == "400"
    assert summary["totals"]["receivable_balance"] == "800"
    assert contract["id"] in str(summary["income"])
    revenue.reverse(c.user, "match", summary["income"]["matches"][0]["id"], {
        "version": c.current(receivable)["version"], "reason": "核对原匹配", "idempotency_key": "linked-project-reverse"})
    assert c.service.summary(c.user, p["id"])["totals"]["receivable_balance"] == "1200"


def test_source_files_and_fractional_minor_units_are_not_silently_accepted(project_cost):
    c = project_cost
    p, b = c.project(), c.budget()
    active, _, _ = c.baseline(p, b)
    time, material = c.create("project_time_entry", {"project_id": p["id"], "member_id": c.member.user_id, "work_date": "2026-11-10", "hours": "0.1", "hourly_rate": "0.01", "currency": "CNY", "description": "不满足币种分位"}, material=True)
    with pytest.raises(ValueError, match="分位"):
        c.post(p, time, material, active, time=True)
    exp, material = c.expense()
    _, path = c.materials.download(c.user, material["id"])
    path.write_bytes(b"tampered")
    with pytest.raises(ConflictError, match="校验"):
        c.post(p, exp, material, active)
    assert c.store.list(COSTS, c.user) == []


def test_purchase_commitment_is_absorbed_once_and_never_called_actual_cost(project_cost):
    c = project_cost
    p, b = c.project(), c.budget()
    purchase, _ = c.create("purchase_request", {"items": "设备", "quantity": 2, "unit": "台", "budget": "500", "currency": "CNY", "reason": "项目设备"}, approve=False)
    c.procurement.reserve(c.user, purchase["id"], {"version": purchase["version"], "budget_record_id": b["id"], "idempotency_key": "reserve"})
    c.processes.start(c.user, {"record_id": purchase["id"], "definition_id": c.definition["id"], "idempotency_key": "approve-purchase"})
    active, _, _ = c.baseline(p, b, "600", absorb=[purchase["id"]])
    assert c.procurement.summary(c.user, b["id"])["reserved_amount"] == "600"
    assert c.service.summary(c.user, p["id"])["totals"]["actual_cost"] == "0"
    assert c.service.summary(c.user, p["id"])["totals"]["committed_unspent"] == "500"
    receipt, _ = c.create("purchase_receipt", {"request_id": purchase["id"], "accepted_quantity": 2, "received_date": "2026-11-10", "evidence": "实际验收"})
    c.procurement.post_receipt(c.user, receipt["id"], {"version": receipt["version"], "idempotency_key": "receipt"})
    exp, material = c.expense("300")
    posted, _ = c.post(p, exp, material, active, receipt=receipt)
    assert posted["summary"]["totals"]["purchase_cost"] == "300"
    assert posted["summary"]["totals"]["committed_unspent"] == "200"
    assert c.procurement.summary(c.user, b["id"])["reserved_amount"] == "600"
    assert len([r for r in c.store.list(RESERVATIONS, c.user) if r["status"] == "active"]) == 2


def test_baseline_replacement_preserves_old_approval_and_cannot_cut_below_actual(project_cost):
    c = project_cost
    p, b = c.project(), c.budget()
    first, old_source, _ = c.baseline(p, b)
    exp, material = c.expense("300")
    c.post(p, exp, material, first)
    with pytest.raises(ConflictError, match="不能低于"):
        c.baseline(p, b, "200", previous=first)
    second, _, _ = c.baseline(p, b, "700", previous=first)
    summary = c.service.summary(c.user, p["id"])
    assert summary["baseline"]["id"] == second["id"] and len(summary["baselines"]) == 2
    assert c.current(old_source)["values"]["amount"] == "600"
    assert c.procurement.summary(c.user, b["id"])["reserved_amount"] == "700"


def test_concurrent_same_source_has_single_fact_and_reconciles_response(project_cost):
    c = project_cost
    p, b = c.project(), c.budget()
    active, _, _ = c.baseline(p, b)
    exp, material = c.expense()
    body = {"version": c.current(p)["version"], "source_version": c.current(exp)["version"], "baseline_id": active["id"], "material_id": material["id"], "evidence": "核对", "source_system": "test", "source_reference": "same", "idempotency_key": "same"}
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: c.service.post_cost(c.user, p["id"], exp["id"], body), range(2)))
    assert {r["replayed"] for r in results} == {False, True}
    assert len(c.store.list(COSTS, c.user)) == 1
    assert c.service.command_status(c.user, p["id"], "expense", "same")["found"]


def test_current_policy_revocation_blocks_replay_reverse_and_status(project_cost):
    c = project_cost
    p, b = c.project(), c.budget()
    active, _, _ = c.baseline(p, b)
    exp, material = c.expense()
    result, body = c.post(p, exp, material, active)
    AccessPolicy(c.store).save(c.user, "expense", {"version": 0, "fields": {"amount": {"read": []}}})
    with pytest.raises(AccessError):
        c.service.post_cost(c.user, p["id"], exp["id"], body)
    with pytest.raises(AccessError):
        c.service.command_status(c.user, p["id"], "expense", body["idempotency_key"])
    with pytest.raises(AccessError):
        c.service.reverse(c.user, result["entry"]["id"], {"version": c.current(p)["version"], "reason": "拒绝", "idempotency_key": "reverse"})
