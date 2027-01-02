"""Actual approved procurement corrections on SQLite and isolated PostgreSQL.

All source records complete the standard process and all claimed handover or
credit evidence is a real uploaded nonempty file. No approval/fact is seeded.
"""
import hashlib
import io
import json
import uuid
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from copy import deepcopy
from pathlib import Path
from threading import Barrier
from types import SimpleNamespace

import pytest
from test_enterprise_decimal import decimal_case as decimal_fixture
from test_enterprise_decimal import decimal_pg_url as decimal_pg_fixture
from test_project_cost import project_cost as cost_fixture

from hive.enterprise.apps import APP_BY_KEY
from hive.enterprise.procurement import POSTINGS, RESERVATIONS
from hive.enterprise.project_cost import COSTS, SOURCES
from hive.store import AccessError, ConflictError

decimal_case = decimal_fixture
decimal_pg_url = decimal_pg_fixture
project_cost = cost_fixture


@pytest.fixture
def operations(project_cost):
    from hive.enterprise.procurement_operations import ProcurementOperationsService

    c = project_cost
    c.records.install(c.user, APP_BY_KEY["procurement_operations"])
    service = ProcurementOperationsService(c.store, c.materials)

    def approve(record, actor=None):
        actor = actor or c.user
        process = c.processes.start(actor, {"record_id": record["id"], "definition_id": c.definition["id"],
                                            "idempotency_key": uuid.uuid4().hex})
        assert process["status"] == "completed"
        return c.current(record)

    def file(record, actor=None, content=b"actual signed physical handover or approved credit original"):
        actor = actor or c.user
        return c.materials.upload(actor, record["id"], c.current(record)["version"], uuid.uuid4().hex,
                                  "actual-original.txt", io.BytesIO(content))["material"]

    def receipt(purchase, accepted=6, rejected=0, *, actor=None):
        actor = actor or c.user
        source, _ = c.create("purchase_receipt", {"request_id": purchase["id"], "accepted_quantity": accepted,
            "rejected_quantity": rejected, "received_date": "2026-11-10", "evidence": "实际逐件验收记录"}, actor=actor)
        result = c.procurement.post_receipt(c.user, source["id"], {
            "version": source["version"], "idempotency_key": uuid.uuid4().hex})
        return SimpleNamespace(source=source, posting=result["posting"])

    def setup(*, quantity=10, accepted=6, rejected=0, amount="500", project=False, actual="300", budget=None,
              actor=None, receipt_actor=None, expense_actor=None):
        actor = actor or c.user
        budget = budget or c.budget("2000")
        purchase, _ = c.create("purchase_request", {"items": "真实采购设备", "quantity": quantity,
            "unit": "台", "budget": amount, "currency": "CNY", "reason": "经批准的采购用途"}, approve=False, actor=actor)
        reserved = c.procurement.reserve(actor, purchase["id"], {"version": purchase["version"],
            "budget_record_id": budget["id"], "idempotency_key": uuid.uuid4().hex})["reservation"]
        purchase = approve(purchase, actor)
        p = baseline = expense = material = cost = None
        if project:
            p = c.create("project", {"manager": "经理", "due_date": "2026-11-30", "scope": "批准项目范围", "budget": "999999"}, actor=actor)[0]
            baseline = c.baseline(p, budget, "1000", absorb=[purchase["id"]])[0]
        received = receipt(purchase, accepted, rejected, actor=receipt_actor or actor)
        if project:
            expense, material = c.create("expense", {"category": "采购费用", "amount": actual, "currency": "CNY",
                "expense_date": "2026-11-10", "purpose": "批准原采购实际投入"}, material=True, actor=expense_actor or c.user)
            cost = c.post(p, expense, material, baseline, receipt=received.source)[0]["entry"]
        return SimpleNamespace(**locals())

    def create_return(old, quantity="2", *, responsible=None, approved=True, material=True, key=None, actor=None):
        actor = actor or c.user
        body = {"purchase_id": old.purchase["id"], "version": c.current(old.purchase)["version"],
            "posting_id": old.received.posting["id"], "quantity": quantity, "unit": "台",
            "responsible_user_id": (responsible or actor).user_id, "reason": "实际退回原合格设备并保留交接依据",
            "idempotency_key": key or uuid.uuid4().hex}
        source = service.create_return(actor, body)["record"]
        original = file(source, actor) if material else None
        if approved:
            source = approve(source, actor)
        return SimpleNamespace(source=source, material=original, body=body)

    def confirm(old, returned, *, actor=None, key=None):
        body = {"version": c.current(returned.source)["version"],
            "purchase_version": c.current(old.purchase)["version"], "material_id": returned.material["id"],
            "returned_date": "2026-11-10", "evidence": "本人核对真实退回交接清单并确认实物",
            "idempotency_key": key or uuid.uuid4().hex}
        return service.confirm_return(actor or c.user, returned.source["id"], body), body

    def change(old, quantity="10", amount="500", *, change_type="amend", previous=None, approved=True, key=None, actor=None):
        actor = actor or c.user
        body = {"purchase_id": old.purchase["id"], "version": c.current(old.purchase)["version"],
            "expected_change_id": previous["id"] if previous else None, "quantity": quantity, "budget": amount,
            "currency": "CNY", "unit": "台", "delivery_date": "2026-11-20", "change_type": change_type,
            "reason": "批准后的采购数量金额与实际交付安排变更", "idempotency_key": key or uuid.uuid4().hex}
        source = service.create_change(actor, body)["record"]
        return (approve(source, actor) if approved else source), body

    def apply_change(old, source, key=None, actor=None):
        body = {"version": c.current(source)["version"], "purchase_version": c.current(old.purchase)["version"],
                "idempotency_key": key or uuid.uuid4().hex}
        return service.apply_change(actor or c.user, source["id"], body), body

    def credit(old, returned, amount="70", *, approved=True, material=True, origin=None, key=None, actor=None):
        actor = actor or c.user
        if not hasattr(returned, "return_fact"):
            returned.return_fact = confirm(old, returned, actor=actor)[0]["return"]
        return_fact = returned.return_fact
        body = {"purchase_id": old.purchase["id"], "version": c.current(old.purchase)["version"],
            "return_id": return_fact["id"], "cost_entry_id": old.cost["id"], "amount": amount, "currency": "CNY",
            "source_system": "manual-approved-credit", "source_reference": origin or uuid.uuid4().hex,
            "reason": "明确原成本对应贷项金额，不从退回数量推算", "idempotency_key": key or uuid.uuid4().hex}
        source = service.create_cost_adjustment(actor, body)["record"]
        original = file(source, actor) if material else None
        return SimpleNamespace(source=approve(source, actor) if approved else source, material=original, body=body,
                               return_fact=return_fact)

    def apply_credit(old, credit, key=None, actor=None):
        body = {"version": c.current(credit.source)["version"], "project_version": c.current(old.p)["version"],
            "purchase_version": c.current(old.purchase)["version"], "material_id": credit.material["id"],
            "evidence": "核对实际批准贷项原件与原成本来源", "idempotency_key": key or uuid.uuid4().hex}
        return service.apply_cost_adjustment(actor or c.user, credit.source["id"], body), body

    def reverse_credit(old, adjustment, key=None, actor=None):
        body = {"version": c.current(old.p)["version"], "purchase_version": c.current(old.purchase)["version"],
                "reason": "实际贷项撤销，恢复原有效成本", "idempotency_key": key or uuid.uuid4().hex}
        return service.reverse_cost_adjustment(actor or c.user, adjustment["id"], body), body

    def facts(*kinds):
        return {kind: deepcopy(c.store.list(kind, c.user)) for kind in kinds}

    def assert_frozen(snapshot):
        assert all(c.store.list(kind, c.user) == rows for kind, rows in snapshot.items())

    return SimpleNamespace(**{**vars(c), **locals(), "cost_service": c.service})


def test_pending_return_deducts_nothing_actual_return_is_append_only_and_allows_net_replenishment(operations):
    c = operations
    old = c.setup(accepted=6, rejected=4)
    frozen = c.facts(POSTINGS)
    original_values = deepcopy(c.current(old.purchase)["values"])
    returned = c.create_return(old, "2")
    assert c.procurement.summary(c.user, old.purchase["id"])["remaining_quantity"] == "4"
    result, body = c.confirm(old, returned, key="actual-two-returned")
    assert result["return"]["quantity"] == "2"
    assert c.procurement.summary(c.user, old.purchase["id"])["remaining_quantity"] == "6"
    assert c.service.confirm_return(c.user, returned.source["id"], body)["replayed"]
    c.assert_frozen(frozen)
    assert c.current(old.purchase)["values"] == original_values
    c.receipt(old.purchase, 6)
    assert c.procurement.summary(c.user, old.purchase["id"])["remaining_quantity"] == "0"
    with pytest.raises(ConflictError):
        c.receipt(old.purchase, 1)


def test_returns_are_cumulative_per_original_accepted_posting_and_rejections_are_not_returnable(operations):
    c = operations
    old = c.setup(accepted=6, rejected=4)
    c.confirm(old, c.create_return(old, "2"))
    c.confirm(old, c.create_return(old, "4"))
    assert c.procurement.summary(c.user, old.purchase["id"])["remaining_quantity"] == "10"
    with pytest.raises(ConflictError):
        c.confirm(old, c.create_return(old, "0.01"))
    # The four rejected items never entered the original six accepted items.
    assert len(c.store.list(POSTINGS, c.user)) == 1


@pytest.mark.parametrize("invalid", ["unapproved", "missing", "empty", "tampered", "wrong_person", "identity"])
def test_actual_return_requires_approval_real_file_and_designated_current_identity(operations, invalid):
    c = operations
    old = c.setup()
    returned = c.create_return(old, approved=invalid != "unapproved", material=invalid != "missing",
                               responsible=c.member if invalid in {"wrong_person", "identity"} else c.user)
    if invalid == "missing":
        returned.material = {"id": "nonexistent-file"}
    if invalid in {"empty", "tampered"}:
        _, path = c.materials.download(c.user, returned.material["id"])
        path.write_bytes(b"" if invalid == "empty" else b"substituted original")
    if invalid == "identity":
        disabled = c.auth.set_member_status(c.user, c.member.user_id, {"version": 0, "enabled": False, "reason": "暂停"})
        c.auth.set_member_status(c.user, c.member.user_id, {"version": disabled["version"], "enabled": True, "reason": "重新启用"})
    with pytest.raises((AccessError, ConflictError, ValueError)):
        c.confirm(old, returned, actor=c.member if invalid == "identity" else c.user)
    assert c.procurement.summary(c.user, old.purchase["id"])["remaining_quantity"] == "4"


def test_change_replaces_commitment_preserves_original_purchase_and_termination_blocks_receipts(operations):
    c = operations
    old = c.setup(accepted=6)
    before_values = deepcopy(c.current(old.purchase)["values"])
    source, _ = c.change(old, "8", "400")
    result, body = c.apply_change(old, source)
    assert result["change"]["quantity"] == "8"
    assert c.procurement.summary(c.user, old.purchase["id"])["remaining_quantity"] == "2"
    assert c.current(old.purchase)["values"] == before_values
    reservations = c.store.list(RESERVATIONS, c.user)
    assert next(r for r in reservations if r["id"] == old.reserved["id"])["amount"] == "500"
    assert sum(r["status"] == "active" for r in reservations) == 1
    assert c.service.apply_change(c.user, source["id"], body)["replayed"]
    stop, _ = c.change(old, "6", "300", previous=result["change"], change_type="terminate")
    stopped = c.apply_change(old, stop)[0]["change"]
    with pytest.raises(ConflictError):
        c.receipt(old.purchase, 1)
    resumed, _ = c.change(old, "8", "400", previous=stopped)
    c.apply_change(old, resumed)
    c.receipt(old.purchase, 2)
    assert c.procurement.summary(c.user, old.purchase["id"])["remaining_quantity"] == "0"


@pytest.mark.parametrize("failure", ["quantity", "actual", "budget", "unapproved"])
def test_invalid_change_rolls_back_all_commitments_and_heads(operations, failure):
    c = operations
    old = c.setup(project=True, actual="300")
    from hive.enterprise.procurement_operations import CHANGES, HEADS
    before = c.facts(RESERVATIONS, CHANGES, HEADS)
    with pytest.raises(ConflictError):
        source, _ = c.change(old, "5" if failure == "quantity" else "10",
            "299" if failure == "actual" else "1001" if failure == "budget" else "500",
            approved=failure != "unapproved")
        c.apply_change(old, source)
    c.assert_frozen(before)


def test_explicit_partial_credit_changes_net_actual_and_restores_pending_without_freeing_department_budget(operations):
    c = operations
    old = c.setup(project=True)
    frozen = c.facts(POSTINGS, COSTS, SOURCES)
    returned = c.create_return(old, "2")
    credit = c.credit(old, returned, "70")
    applied, body = c.apply_credit(old, credit)
    totals = c.cost_service.summary(c.user, old.p["id"])["totals"]
    assert totals["actual_cost"] == "230" and totals["purchase_cost"] == "230"
    assert totals["committed_unspent"] == "270" and totals["available_amount"] == "500"
    assert c.procurement.summary(c.user, old.budget["id"])["reserved_amount"] == "1000"
    assert c.service.apply_cost_adjustment(c.user, credit.source["id"], body)["replayed"]
    c.assert_frozen(frozen)
    reversal, reverse_body = c.reverse_credit(old, applied["adjustment"])
    assert reversal["reversal"]
    assert c.service.reverse_cost_adjustment(c.user, applied["adjustment"]["id"], reverse_body)["replayed"]
    totals = c.cost_service.summary(c.user, old.p["id"])["totals"]
    assert totals["actual_cost"] == "300" and totals["committed_unspent"] == "200"
    c.assert_frozen(frozen)
    backend = "postgres" if getattr(c.store, "database_url", None) else "sqlite"
    evidence = Path(__file__).resolve().parents[1] / ".hive/diagnostics/enterprise-procurement-operations-20261110"
    evidence.mkdir(parents=True, exist_ok=True)
    after = c.facts(POSTINGS, COSTS, SOURCES)
    def digest(value):
        return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True).encode()).hexdigest()
    (evidence / f"DOMAIN-original-snapshots-{backend}.json").write_text(json.dumps({
        "backend": backend, "fixture_database": str(c.store.data_dir), "old_facts_before": frozen,
        "old_facts_after": after, "before_sha256": digest(frozen), "after_sha256": digest(after),
        "return": credit.return_fact, "explicit_adjustment": applied["adjustment"],
        "adjustment_reversal": reversal["reversal"], "project_totals_after_reversal": totals,
    }, ensure_ascii=False, indent=2), encoding="utf-8")


def test_concurrent_returns_cannot_exceed_one_original_posting(operations):
    c = operations
    old = c.setup(accepted=6)
    first, second = c.create_return(old, "4"), c.create_return(old, "4")
    barrier = Barrier(2)
    def run(returned):
        barrier.wait(timeout=15)
        try:
            return c.confirm(old, returned)[0]
        except ConflictError:
            return None
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(run, [first, second]))
    assert sum(result is not None for result in results) == 1
    assert c.procurement.summary(c.user, old.purchase["id"])["remaining_quantity"] == "8"


def test_commit_lost_response_recovers_exact_original_confirmation_and_rejects_changed_body(operations, monkeypatch):
    c = operations
    old = c.setup()
    returned = c.create_return(old)
    body = {"version": c.current(returned.source)["version"], "purchase_version": c.current(old.purchase)["version"],
            "material_id": returned.material["id"], "returned_date": "2026-11-10", "evidence": "本人真实交接",
            "idempotency_key": "lost-return-response"}
    transaction = c.store._transaction
    @contextmanager
    def lost():
        with transaction() as connection:
            yield connection
        raise ConnectionError("lost after durable COMMIT")
    with monkeypatch.context() as patch:
        patch.setattr(c.store, "_transaction", lost)
        with pytest.raises(ConnectionError):
            c.service.confirm_return(c.user, returned.source["id"], body)
    replay = c.service.confirm_return(c.user, returned.source["id"], body)
    assert replay["replayed"] and c.procurement.summary(c.user, old.purchase["id"])["remaining_quantity"] == "6"
    recovered = c.service.command_status(c.user, returned.source["id"], "return_confirm", body["idempotency_key"])
    assert recovered["found"] and replay["return"]["id"] in str(recovered)
    for key, value in [("evidence", "different evidence"), ("purchase_version", body["purchase_version"] + 1),
                       ("returned_date", "2026-11-11")]:
        with pytest.raises(ConflictError):
            c.service.confirm_return(c.user, returned.source["id"], {**body, key: value})
