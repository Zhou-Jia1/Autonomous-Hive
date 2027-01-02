"""Cross-ledger floors, current permissions, replay identity and real lock races."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from copy import deepcopy
from threading import Barrier
from types import SimpleNamespace

import pytest
from pydantic import ValidationError
from test_procurement_operations import decimal_case as decimal_fixture
from test_procurement_operations import decimal_pg_url as pg_fixture
from test_procurement_operations import operations as operations_fixture
from test_procurement_operations import project_cost as cost_fixture

from hive.enterprise.permissions import AccessPolicy
from hive.enterprise.procurement import POSTINGS, RESERVATIONS
from hive.enterprise.project_cost import COSTS, SOURCES
from hive.enterprise.records import RECORDS
from hive.store import AccessError, ConflictError

decimal_case = decimal_fixture
decimal_pg_url = pg_fixture
operations = operations_fixture
project_cost = cost_fixture


@pytest.mark.parametrize("model,field", [("CreateReturn", "quantity"), ("CreateChange", "quantity"),
    ("CreateChange", "budget"), ("CreateCostAdjustment", "amount")])
@pytest.mark.parametrize("value", [1, True, "01", "1e1", "+2", " 2", "NaN", "1.000000000000000000000000000000000000000000000000000000000000000000000000000000001"])
def test_new_numeric_inputs_are_strict_explicit_decimal_text(model, field, value):
    from hive.enterprise import procurement_operations_models as models
    bodies = {
        "CreateReturn": {"purchase_id": "p", "version": 1, "posting_id": "posting", "quantity": "2", "unit": "台",
            "responsible_user_id": "u", "reason": "真实退回", "idempotency_key": "k"},
        "CreateChange": {"purchase_id": "p", "version": 1, "quantity": "2", "budget": "20", "currency": "CNY",
            "unit": "台", "reason": "批准变更", "idempotency_key": "k"},
        "CreateCostAdjustment": {"purchase_id": "p", "version": 1, "return_id": "r", "cost_entry_id": "cost",
            "amount": "20", "currency": "CNY", "source_system": "manual", "source_reference": "original",
            "reason": "明确贷项", "idempotency_key": "k"},
    }
    with pytest.raises(ValidationError):
        getattr(models, model).model_validate({**bodies[model], field: value})


def test_partial_credit_cumulative_floor_source_and_origin_survive_reversal(operations):
    c = operations
    old = c.setup(project=True, actual="300")
    returned = c.create_return(old)
    first = c.credit(old, returned, "100", origin="unique-credit-original")
    first_fact = c.apply_credit(old, first)[0]["adjustment"]
    second = c.credit(old, returned, "200")
    second_fact = c.apply_credit(old, second)[0]["adjustment"]
    assert c.cost_service.summary(c.user, old.p["id"])["totals"]["actual_cost"] == "0"
    with pytest.raises(ConflictError):
        c.apply_credit(old, c.credit(old, returned, "0.01"))
    c.reverse_credit(old, first_fact)
    with pytest.raises(ConflictError):
        c.apply_credit(old, c.credit(old, returned, "50", origin="unique-credit-original"))
    with pytest.raises(ConflictError):
        c.apply_credit(old, first, "reuse-old-approved-source")
    assert c.cost_service.summary(c.user, old.p["id"])["totals"]["actual_cost"] == "100"
    assert second_fact["id"] != first_fact["id"]
    assert len(c.store.list(COSTS, c.user)) == len(c.store.list(SOURCES, c.user)) == 1


def test_whole_cost_reversal_and_partial_credit_cannot_double_reduce_or_restore_reversed_cost(operations):
    c = operations
    old = c.setup(project=True)
    credit = c.credit(old, c.create_return(old), "70")
    adjustment = c.apply_credit(old, credit)[0]["adjustment"]
    c.cost_service.reverse(c.user, old.cost["id"], {"version": c.current(old.p)["version"],
        "reason": "整笔成本确需冲销", "idempotency_key": "whole-original-cost-reversal"})
    assert c.cost_service.summary(c.user, old.p["id"])["totals"]["actual_cost"] == "0"
    with pytest.raises(ConflictError):
        c.reverse_credit(old, adjustment)
    assert c.cost_service.summary(c.user, old.p["id"])["totals"]["actual_cost"] == "0"
    with pytest.raises(ConflictError):
        c.apply_credit(old, c.credit(old, c.create_return(old), "1"))
    with pytest.raises(ConflictError):
        c.post(old.p, old.expense, old.material, old.baseline, key="original-source-reuse", receipt=old.received.source)


def test_lower_commitment_uses_current_net_actual_after_credit_and_project_absorption_stays_once(operations):
    c = operations
    old = c.setup(project=True)
    credit = c.credit(old, c.create_return(old), "70")
    c.apply_credit(old, credit)
    change = c.change(old, "4", "230")[0]
    applied = c.apply_change(old, change)[0]["change"]
    totals = c.cost_service.summary(c.user, old.p["id"])["totals"]
    assert totals["actual_cost"] == "230" and totals["committed_unspent"] == "0"
    assert totals["available_amount"] == "770"
    assert c.procurement.summary(c.user, old.budget["id"])["reserved_amount"] == "1000"
    with pytest.raises(ConflictError):
        c.apply_change(old, c.change(old, "4", "229.99", previous=applied)[0])
    # Restoring the credit would exceed the newly approved commitment.
    # It may restore actuals, but must never manufacture additional free funds.
    assert c.current(old.purchase)["values"]["budget"] == "500"


@pytest.mark.parametrize("restriction", ["return_field", "purchase_field", "receipt_private", "file"])
def test_return_replay_status_and_summary_recheck_all_current_source_permissions(operations, restriction):
    c = operations
    old = c.setup(receipt_actor=c.member if restriction == "receipt_private" else None)
    returned = c.create_return(old)
    result, body = c.confirm(old, returned)
    if restriction == "file":
        _, path = c.materials.download(c.user, returned.material["id"])
        path.write_bytes(b"changed actual handover file")
    elif restriction == "receipt_private":
        c.store.update(RECORDS, old.received.source["id"], c.user, {"scope": "private"})
    else:
        object_key, field = ("purchase_return", "reason") if restriction == "return_field" else ("purchase_request", "budget")
        AccessPolicy(c.store).save(c.user, object_key, {"version": 0, "fields": {field: {"read": []}}})
    with pytest.raises((AccessError, ConflictError)):
        c.service.confirm_return(c.user, returned.source["id"], body)
    with pytest.raises((AccessError, ConflictError)):
        c.service.command_status(c.user, returned.source["id"], "return_confirm", body["idempotency_key"])
    try:
        summary = c.service.summary(c.user, old.purchase["id"])
    except (AccessError, ConflictError):
        return
    assert result["return"]["id"] not in str(summary)


@pytest.mark.parametrize("restricted", ["expense", "project_baseline", "purchase_cost_adjustment"])
def test_credit_projection_and_command_recovery_recheck_current_financial_originals(operations, restricted):
    c = operations
    old = c.setup(project=True, expense_actor=c.member)
    credit = c.credit(old, c.create_return(old))
    result, body = c.apply_credit(old, credit)
    field = "reason" if restricted == "purchase_cost_adjustment" else "amount"
    AccessPolicy(c.store).save(c.user, restricted, {"version": 0, "fields": {field: {"read": []}}})
    for execute in (
        lambda: c.service.apply_cost_adjustment(c.user, credit.source["id"], body),
        lambda: c.service.command_status(c.user, credit.source["id"], "adjustment_apply", body["idempotency_key"]),
        lambda: c.reverse_credit(old, result["adjustment"]),
    ):
        with pytest.raises(AccessError):
            execute()
    summary = c.cost_service.summary(c.user, old.p["id"])
    assert summary["totals_visibility"] == "restricted" and summary["totals"]["actual_cost"] is None


def test_business_conflict_does_not_mask_unrelated_private_typed_reference(operations):
    c = operations
    old = c.setup(project=True, expense_actor=c.member)
    credit = c.credit(old, c.create_return(old))
    c.apply_credit(old, credit)
    # The early material is invalid, and a later financial original is private.
    _, path = c.materials.download(c.user, credit.material["id"])
    path.write_bytes(b"invalid earlier file")
    c.store.update(RECORDS, old.expense["id"], c.user, {"scope": "private"})
    summary = c.service.summary(c.user, old.purchase["id"])
    assert summary["totals_visibility"] == "restricted" and summary["effective"] is None
    assert old.expense["id"] not in str(summary) and old.cost["id"] not in str(summary)
    assert credit.source["id"] not in str(summary)


def test_stale_approved_change_cannot_replace_a_new_effective_head(operations):
    c = operations
    old = c.setup()
    first, _ = c.change(old, "8", "400")
    stale, _ = c.change(old, "9", "450")
    result, body = c.apply_change(old, first)
    with pytest.raises(ConflictError):
        c.apply_change(old, stale)
    with pytest.raises(ConflictError):
        c.service.apply_change(c.user, first["id"], {**body, "purchase_version": body["purchase_version"] + 1})
    assert c.service.apply_change(c.user, first["id"], body)["change"]["id"] == result["change"]["id"]


def test_concurrent_replenishment_and_change_share_purchase_quantity_fence(operations):
    c = operations
    old = c.setup(quantity=10, accepted=10)
    c.confirm(old, c.create_return(old, "2"))
    source, _ = c.change(old, "8", "500")
    new_receipt, _ = c.create("purchase_receipt", {"request_id": old.purchase["id"], "accepted_quantity": 2,
        "received_date": "2026-11-10", "evidence": "新实物补验批准来源"})
    barrier = Barrier(2)
    def run(action):
        barrier.wait(timeout=15)
        try:
            return action()
        except ConflictError:
            return None
    actions = [lambda: c.apply_change(old, source)[0], lambda: c.procurement.post_receipt(c.user,
        new_receipt["id"], {"version": new_receipt["version"], "idempotency_key": "concurrent-real-replenishment"})]
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(run, actions))
    assert sum(result is not None for result in results) == 1
    summary = c.procurement.summary(c.user, old.purchase["id"])
    assert summary["remaining_quantity"] == "0" and summary["net_accepted_quantity"] in {"8", "10"}


def test_concurrent_changes_cannot_oversell_shared_department_budget(operations):
    c = operations
    budget = c.budget("1000")
    first, second = c.setup(amount="400", budget=budget), c.setup(amount="400", budget=budget)
    one, _ = c.change(first, "10", "600")
    two, _ = c.change(second, "10", "600")
    barrier = Barrier(2)
    def run(item):
        old, source = item
        barrier.wait(timeout=15)
        try:
            return c.apply_change(old, source)[0]
        except ConflictError:
            return None
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(run, [(first, one), (second, two)]))
    assert sum(result is not None for result in results) == 1
    summary = c.procurement.summary(c.user, budget["id"])
    assert summary["reserved_amount"] == "1000" and summary["available_amount"] == "0"
    assert len([r for r in c.store.list(RESERVATIONS, c.user) if r["status"] == "active"]) == 2


def test_concurrent_changes_cannot_oversell_one_project_allocation_or_count_children_twice(operations):
    c = operations
    budget = c.budget("2000")
    first, second = c.setup(amount="400", budget=budget), c.setup(amount="400", budget=budget)
    project = c.project()
    c.baseline(project, budget, "1000", absorb=[first.purchase["id"], second.purchase["id"]])
    one, _ = c.change(first, "10", "600")
    two, _ = c.change(second, "10", "600")
    barrier = Barrier(2)
    def run(item):
        old, source = item
        barrier.wait(timeout=15)
        try:
            return c.apply_change(old, source)[0]
        except ConflictError:
            return None
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(run, [(first, one), (second, two)]))
    assert sum(result is not None for result in results) == 1
    totals = c.cost_service.summary(c.user, project["id"])["totals"]
    assert totals["actual_cost"] == "0" and totals["committed_unspent"] == "1000"
    assert totals["available_amount"] == "0"
    assert c.procurement.summary(c.user, budget["id"])["reserved_amount"] == "1000"


def test_concurrent_partial_credits_cannot_cross_original_cost_net_floor(operations):
    c = operations
    old = c.setup(project=True)
    returned = c.create_return(old)
    first, second = c.credit(old, returned, "200"), c.credit(old, returned, "200")
    barrier = Barrier(2)
    def run(credit):
        barrier.wait(timeout=15)
        try:
            return c.apply_credit(old, credit)[0]
        except ConflictError:
            return None
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(run, [first, second]))
    assert sum(result is not None for result in results) == 1
    totals = c.cost_service.summary(c.user, old.p["id"])["totals"]
    assert totals["actual_cost"] == "100" and totals["committed_unspent"] == "400"
    assert totals["available_amount"] == "500"


def test_create_commands_compare_full_body_and_replay_original_source(operations):
    c = operations
    old = c.setup()
    returned = c.create_return(old, key="return-create-complete-body")
    assert c.service.create_return(c.user, returned.body)["replayed"]
    for key, value in [("quantity", "3"), ("reason", "different reason"), ("responsible_user_id", c.member.user_id),
                       ("version", returned.body["version"] + 1)]:
        with pytest.raises(ConflictError):
            c.service.create_return(c.user, {**returned.body, key: value})
    before = deepcopy(c.store.list(POSTINGS, c.user))
    assert len(before) == 1 and len(c.store.list(COSTS, c.user)) == 0


def test_designated_member_confirms_with_read_access_without_purchase_or_source_domain_authority(operations):
    c = operations
    old = c.setup()
    returned = c.create_return(old, responsible=c.member)
    for kind in ("purchase_return", "purchase_request"):
        AccessPolicy(c.store).save(c.user, kind, {"version": 0, "actions": {"domain": [{"type": "owner"}]}})
    result, body = c.confirm(old, returned, actor=c.member)
    assert result["return"]["quantity"] == "2"
    assert c.service.confirm_return(c.member, returned.source["id"], body)["replayed"]
    with pytest.raises(AccessError):
        c.service.confirm_return(c.user, returned.source["id"], body)


def test_ordinary_purchase_owner_uses_financial_full_read_without_financial_domain_permission(operations):
    c = operations
    old = c.setup(project=True, actor=c.member)
    for kind in ("budget_plan", "project_baseline", "expense"):
        AccessPolicy(c.store).save(c.user, kind, {"version": 0, "actions": {"domain": []}})
    returned = c.create_return(old, actor=c.member)
    credit = c.credit(old, returned, actor=c.member)
    applied = c.apply_credit(old, credit, actor=c.member)[0]["adjustment"]
    change = c.change(old, "8", "400", actor=c.member)[0]
    c.apply_change(old, change, actor=c.member)
    assert c.cost_service.summary(c.member, old.p["id"])["totals"]["actual_cost"] == "230"
    c.reverse_credit(old, applied, actor=c.member)
    assert c.cost_service.summary(c.member, old.p["id"])["totals"]["actual_cost"] == "300"


@pytest.mark.parametrize("operation", ["return", "change", "adjustment"])
def test_approved_status_cannot_authenticate_content_different_from_real_process_snapshot(operations, operation):
    c = operations
    old = c.setup(project=operation == "adjustment")
    if operation == "return":
        source = c.create_return(old)
        action = lambda: c.confirm(old, source)
        record = source.source
    elif operation == "change":
        record = c.change(old)[0]
        action = lambda: c.apply_change(old, record)
    else:
        source = c.credit(old, c.create_return(old))
        action = lambda: c.apply_credit(old, source)
        record = source.source
    current = c.current(record)
    c.store.update(RECORDS, record["id"], c.user, {"values": {**current["values"], "reason": "篡改已批准原文"}})
    with pytest.raises(ConflictError):
        action()


@pytest.mark.parametrize("action", ["return_create", "change_create", "change_apply", "adjustment_create", "adjustment_apply", "adjustment_reverse"])
def test_every_operation_recovers_durable_commit_and_compares_original_complete_body(operations, monkeypatch, action):
    from hive.enterprise.procurement_operations import COMMANDS

    c = operations
    old = c.setup(project=action.startswith("adjustment"))
    key = "lost-response-" + action
    record_id = old.purchase["id"]
    if action == "return_create":
        body = {"purchase_id": old.purchase["id"], "version": c.current(old.purchase)["version"],
            "posting_id": old.received.posting["id"], "quantity": "2", "unit": "台",
            "responsible_user_id": c.user.user_id, "reason": "真实退回原件来源", "idempotency_key": key}
        execute = lambda request: c.service.create_return(c.user, request)
    elif action == "change_create":
        body = {"purchase_id": old.purchase["id"], "version": c.current(old.purchase)["version"],
            "quantity": "8", "budget": "400", "currency": "CNY", "unit": "台", "delivery_date": "2026-11-20",
            "reason": "实际批准变更", "idempotency_key": key}
        execute = lambda request: c.service.create_change(c.user, request)
    elif action == "change_apply":
        source = c.change(old, "8", "400")[0]
        record_id = source["id"]
        body = {"version": source["version"], "purchase_version": c.current(old.purchase)["version"], "idempotency_key": key}
        execute = lambda request: c.service.apply_change(c.user, record_id, request)
    elif action == "adjustment_create":
        returned = c.create_return(old)
        fact = c.confirm(old, returned)[0]["return"]
        body = {"purchase_id": old.purchase["id"], "version": c.current(old.purchase)["version"],
            "return_id": fact["id"], "cost_entry_id": old.cost["id"], "amount": "70", "currency": "CNY",
            "source_system": "actual-approved-credit", "source_reference": key, "reason": "明确实际贷项", "idempotency_key": key}
        execute = lambda request: c.service.create_cost_adjustment(c.user, request)
    else:
        credit = c.credit(old, c.create_return(old))
        record_id = credit.source["id"]
        if action == "adjustment_apply":
            body = {"version": c.current(credit.source)["version"], "project_version": c.current(old.p)["version"],
                "purchase_version": c.current(old.purchase)["version"], "material_id": credit.material["id"],
                "evidence": "批准实际贷项原件", "idempotency_key": key}
            execute = lambda request: c.service.apply_cost_adjustment(c.user, record_id, request)
        else:
            adjustment = c.apply_credit(old, credit)[0]["adjustment"]
            body = {"version": c.current(old.p)["version"], "purchase_version": c.current(old.purchase)["version"],
                    "reason": "贷项撤销真实更正", "idempotency_key": key}
            execute = lambda request: c.service.reverse_cost_adjustment(c.user, adjustment["id"], request)
    before_count = len(c.store.list(COMMANDS, c.user))
    transaction = c.store._transaction
    @contextmanager
    def lost():
        with transaction() as connection:
            yield connection
        raise ConnectionError("lost after durable COMMIT")
    with monkeypatch.context() as patch:
        patch.setattr(c.store, "_transaction", lost)
        with pytest.raises(ConnectionError):
            execute(body)
    replay = execute(body)
    assert replay["replayed"] and len(c.store.list(COMMANDS, c.user)) == before_count + 1
    recovered = c.service.command_status(c.user, record_id, action, key)
    assert recovered["found"] and str(replay["record"]["id"]) in str(recovered)
    with pytest.raises(ConflictError):
        execute({**body, "version": body["version"] + 1})


def test_replenishment_post_recovers_durable_commit_through_original_procurement_status_route(operations, monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from hive.enterprise.procurement import install_procurement_routes

    c = operations
    old = c.setup(accepted=10, quantity=10)
    c.confirm(old, c.create_return(old, "2"))
    source, _ = c.create("purchase_receipt", {"request_id": old.purchase["id"], "accepted_quantity": 2,
        "received_date": "2026-11-10", "evidence": "退回后的真实新实物补验"}, actor=c.member)
    body = {"version": source["version"], "idempotency_key": "real-replenishment-response-lost"}
    transaction = c.store._transaction
    @contextmanager
    def lost():
        with transaction() as connection:
            yield connection
        raise ConnectionError("lost after durable COMMIT")
    with monkeypatch.context() as patch:
        patch.setattr(c.store, "_transaction", lost)
        with pytest.raises(ConnectionError):
            c.procurement.post_receipt(c.user, source["id"], body)
    app = FastAPI()
    install_procurement_routes(app, c.store, lambda: c.user)
    with TestClient(app) as client:
        replay = client.post(f"/api/enterprise/procurement/receipts/{source['id']}/post", json=body)
        assert replay.status_code == 200 and replay.json()["replayed"]
        posting_id = replay.json()["posting"]["id"]
        for record_id in (source["id"], old.purchase["id"]):
            recovered = client.get("/api/enterprise/procurement/command-status", params={
                "record_id": record_id, "action": "post", "idempotency_key": body["idempotency_key"]})
            assert recovered.status_code == 200 and recovered.json()["found"]
            assert recovered.json()["posting"]["id"] == posting_id
        missing = client.get("/api/enterprise/procurement/command-status", params={
            "record_id": source["id"], "action": "post-receipt", "idempotency_key": "not-issued"})
        assert missing.status_code == 200 and not missing.json()["found"]
    other = c.setup()
    with pytest.raises(ConflictError):
        c.procurement.command_status(c.user, other.purchase["id"], "post", body["idempotency_key"])
    assert len([p for p in c.store.list(POSTINGS, c.user) if p["purchase_id"] == old.purchase["id"]]) == 2
    assert c.procurement.summary(c.user, old.purchase["id"])["net_accepted_quantity"] == "10"
    policy = AccessPolicy(c.store).save(c.user, "purchase_receipt", {"version": 0, "fields": {"evidence": {"read": []}}})
    with pytest.raises(AccessError):
        c.procurement.command_status(c.user, source["id"], "post", body["idempotency_key"])
    with pytest.raises(AccessError):
        c.procurement.post_receipt(c.user, source["id"], body)
    AccessPolicy(c.store).save(c.user, "purchase_receipt", {"version": policy["version"], "fields": {}})
    c.store.update(RECORDS, source["id"], c.user, {"scope": "private"})
    with pytest.raises(AccessError):
        c.procurement.command_status(c.user, old.purchase["id"], "post", body["idempotency_key"])


def test_approved_unfunded_change_can_reduce_to_available_budget_terminate_resume_then_reserve_effective_amount(operations):
    from hive.enterprise.procurement_operations import CHANGES

    c = operations
    budget = c.budget("40")
    purchase = c.create("purchase_request", {"items": "待筹资采购", "quantity": 10, "unit": "台",
        "budget": "100", "currency": "CNY", "reason": "先批准采购意图再办理明确变更"})[0]
    old = SimpleNamespace(purchase=purchase)
    original = deepcopy(purchase["values"])
    with pytest.raises(ConflictError):
        c.procurement.reserve(c.user, purchase["id"], {"version": c.current(purchase)["version"],
            "budget_record_id": budget["id"], "idempotency_key": "original-100-cannot-fit-40"})
    reduced = c.apply_change(old, c.change(old, "3", "30")[0])[0]["change"]
    assert reduced["funding_state"] == "not_reserved"
    assert reduced.get("reservation_id") is None and reduced.get("previous_reservation_id") is None
    assert c.store.list(RESERVATIONS, c.user) == []
    assert c.procurement.summary(c.user, budget["id"])["available_amount"] == "40"
    stopped = c.apply_change(old, c.change(old, "0", "0", previous=reduced, change_type="terminate")[0])[0]["change"]
    with pytest.raises(ConflictError):
        c.receipt(purchase, 1)
    resumed = c.apply_change(old, c.change(old, "3", "30", previous=stopped)[0])[0]["change"]
    result = c.procurement.reserve(c.user, purchase["id"], {"version": c.current(purchase)["version"],
        "budget_record_id": budget["id"], "idempotency_key": "reserve-effective-approved-30"})
    assert result["reservation"]["amount"] == "30"
    assert c.procurement.summary(c.user, budget["id"])["available_amount"] == "10"
    c.receipt(purchase, 3)
    summary = c.procurement.summary(c.user, purchase["id"])
    assert summary["ordered_quantity"] == "3" and summary["remaining_quantity"] == "0"
    assert c.current(purchase)["values"] == original
    assert {row["id"] for row in c.store.list(CHANGES, c.user)} == {reduced["id"], stopped["id"], resumed["id"]}


def test_operation_routes_confirm_approved_return_apply_change_credit_and_reverse_with_status(operations):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from hive.enterprise.procurement_operations import install_procurement_operations_routes

    c = operations
    old = c.setup(project=True)
    returned = c.create_return(old)
    app = FastAPI()
    install_procurement_operations_routes(app, c.store, lambda: c.user, c.materials)
    prefix = "/api/enterprise/procurement-operations"
    with TestClient(app) as client:
        created = client.post(prefix + "/returns", json=returned.body)
        assert created.status_code == 200 and created.json()["record"]["id"] == returned.source["id"]
        assert client.post(prefix + "/returns", json={**returned.body, "quantity": 2}).status_code == 422
        confirmation = client.post(prefix + f"/returns/{returned.source['id']}/confirm", json={
            "version": c.current(returned.source)["version"], "purchase_version": c.current(old.purchase)["version"],
            "material_id": returned.material["id"], "returned_date": "2026-11-10", "evidence": "本人真实接口核验退回原件",
            "idempotency_key": "route-confirm"})
        assert confirmation.status_code == 200
        returned.return_fact = confirmation.json()["return"]
        credit = c.credit(old, returned)
        assert client.post(prefix + "/cost-adjustments", json=credit.body).status_code == 200
        posted = client.post(prefix + f"/cost-adjustments/{credit.source['id']}/apply", json={
            "version": c.current(credit.source)["version"], "project_version": c.current(old.p)["version"],
            "purchase_version": c.current(old.purchase)["version"], "material_id": credit.material["id"],
            "evidence": "接口核对真实批准贷项原件", "idempotency_key": "route-adjustment"})
        assert posted.status_code == 200 and posted.json()["adjustment"]["amount"] == "70"
        source, create_body = c.change(old, "8", "400")
        assert client.post(prefix + "/changes", json=create_body).status_code == 200
        changed = client.post(prefix + f"/changes/{source['id']}/apply", json={
            "version": c.current(source)["version"], "purchase_version": c.current(old.purchase)["version"],
            "idempotency_key": "route-change"})
        assert changed.status_code == 200 and changed.json()["change"]["budget"] == "400"
        reversed_response = client.post(prefix + f"/cost-adjustments/{posted.json()['adjustment']['id']}/reverse", json={
            "version": c.current(old.p)["version"], "purchase_version": c.current(old.purchase)["version"],
            "reason": "接口核对实际贷项撤销", "idempotency_key": "route-reverse"})
        assert reversed_response.status_code == 200
        for record_id in (old.purchase["id"], source["id"]):
            summary = client.get(prefix + "/summary", params={"record_id": record_id})
            assert summary.status_code == 200 and summary.json()["net_accepted_quantity"] == "4"
            recovered = client.get(prefix + "/command-status", params={"record_id": record_id,
                "action": "change_apply", "idempotency_key": "route-change"})
            assert recovered.status_code == 200 and recovered.json()["found"] and recovered.json()["replayed"]


@pytest.mark.parametrize("when", ["before_apply", "after_apply"])
def test_credit_requires_original_cost_file_to_remain_physically_valid(operations, when):
    from hive.enterprise.procurement_operations import ADJUSTMENTS

    c = operations
    old = c.setup(project=True)
    credit = c.credit(old, c.create_return(old))
    applied = body = None
    if when == "after_apply":
        applied, body = c.apply_credit(old, credit)
    _, path = c.materials.download(c.user, old.material["id"])
    path.write_bytes(b"substituted original expense document")
    if when == "before_apply":
        with pytest.raises(ConflictError):
            c.apply_credit(old, credit)
        assert c.store.list(ADJUSTMENTS, c.user) == []
    else:
        with pytest.raises(ConflictError):
            c.service.apply_cost_adjustment(c.user, credit.source["id"], body)
        with pytest.raises(ConflictError):
            c.service.command_status(c.user, credit.source["id"], "adjustment_apply", body["idempotency_key"])
        summary = c.service.summary(c.user, old.purchase["id"])
        assert summary["totals_visibility"] == "restricted" and applied["adjustment"]["id"] not in str(summary)
