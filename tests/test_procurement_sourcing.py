"""Real quotation approval, order editions and external mapping on SQLite/PG.

Business rows use the public record/process/material services. Only deliberate
corruption, permission changes and lost-COMMIT observations touch internals.
No external provider, payment or supplier-delivery claim is made by these tests.
"""
import io
import json
import uuid
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from copy import deepcopy
from datetime import datetime, timedelta
from threading import Barrier
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest
from fastapi import FastAPI
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient
from test_procurement_operations import decimal_case as decimal_fixture
from test_procurement_operations import decimal_pg_url as pg_fixture
from test_procurement_operations import operations as operations_fixture
from test_procurement_operations import project_cost as cost_fixture

from hive.enterprise.apps import APP_BY_KEY
from hive.enterprise.permissions import AccessPolicy
from hive.enterprise.procurement import POSTINGS, RESERVATIONS
from hive.enterprise.project_cost import ASSIGNMENTS, BASELINES, COSTS
from hive.enterprise.records import RECORDS
from hive.store import AccessError, ConflictError

decimal_case = decimal_fixture
decimal_pg_url = pg_fixture
project_cost = cost_fixture
operations = operations_fixture


@pytest.fixture
def sourcing(operations):
    from hive.enterprise.procurement_sourcing import ProcurementSourcingService

    c = operations
    c.records.install(c.user, APP_BY_KEY["procurement_sourcing"])
    service = ProcurementSourcingService(c.store, c.materials)
    today = datetime.now(ZoneInfo("Asia/Shanghai")).date()
    manual = c.processes.create_definition(c.user, {"name": "供应商报价及订单人工审批", "nodes": [
        {"id": "review", "type": "approval", "assignee_ids": [c.user.user_id], "next": "end"},
        {"id": "end", "type": "end"}]})

    def approve(record, actor=None):
        actor = actor or c.user
        p = c.processes.start(actor, {"record_id": record["id"], "definition_id": manual["id"],
                                     "idempotency_key": uuid.uuid4().hex})
        assert p["status"] == "waiting_approval"
        p = c.processes.act(c.user, p["id"], {"version": p["version"], "action": "approve"})
        assert p["status"] == "completed"
        return c.current(record)

    def file(record, content=b"actual supplier quotation or approved local order original", actor=None):
        return c.materials.upload(actor or c.user, record["id"], c.current(record)["version"], uuid.uuid4().hex,
            "supplier-original.txt", io.BytesIO(content))["material"]

    def supplier(*, approved=True, actor=None):
        row = c.create("supplier", {"supplier_code": uuid.uuid4().hex, "company_name": "测试真实审批供应商",
                       "qualification": "资料由本地人工核对，并非外部资格认证"}, approve=False, actor=actor or c.user)[0]
        return approve(row, actor) if approved else row

    def quote(old, *, supplied_by=None, approved=True, material=True, actor=None, **changes):
        actor = actor or c.user
        supplied_by = supplied_by or supplier(actor=actor)
        values = {"purchase_id": old.purchase["id"], "supplier_id": supplied_by["id"], "quantity": "10", "unit": "台",
            "currency": "CNY", "net_amount": "400", "tax_amount": "52", "freight_amount": "8", "total_amount": "460",
            "tax_terms": "含税13%，税额以明确报价为准", "valid_from": (today - timedelta(days=1)).isoformat(),
            "valid_until": (today + timedelta(days=30)).isoformat(),
            "delivery_date": (today + timedelta(days=10)).isoformat(), "delivery_terms": "供应商承担运输至指定验收点",
            "payment_terms": "验收后30日按独立付款审批支付", **changes}
        row = c.create("supplier_quote", values, approve=False, actor=actor)[0]
        original = file(row, actor=actor) if material else None
        if original:
            row = c.records.edit(actor, row["id"], {"version": c.current(row)["version"],
                                                  "values": {**values, "material_id": original["id"]}})
        row = approve(row, actor) if approved else c.current(row)
        return SimpleNamespace(source=row, material=original, supplier=supplied_by)

    def create_order(old, quotes, *, selected=None, previous=None, key=None, actor=None, **extra):
        body = {"purchase_id": old.purchase["id"], "version": c.current(old.purchase)["version"],
            "quote_ids": [q.source["id"] for q in quotes],
            "selected_quote_id": (selected or quotes[0]).source["id"],
            "selection_reason": "对照含税总价、交期和付款条件作出明确选择",
            "single_source_reason": "现有设备兼容性要求，仅该批准供应商满足规格" if len({q.supplier["id"] for q in quotes}) == 1 else "",
            "previous_issue_id": previous["id"] if previous else None,
            "idempotency_key": key or uuid.uuid4().hex, **extra}
        result = service.create_order(actor or c.user, body)
        return result["record"], body

    def ready(old, quotes=None, **extra):
        quotes = quotes or [quote(old), quote(old, net_amount="410", tax_amount="53.3", total_amount="471.3")]
        source, body = create_order(old, quotes, **extra)
        original = file(source)
        source = approve(source)
        return SimpleNamespace(source=source, material=original, body=body, quotes=quotes)

    def issue(old, order, *, key=None, actor=None, **extra):
        body = {"version": c.current(order.source)["version"], "purchase_version": c.current(old.purchase)["version"],
            "order_number": "PO-" + old.purchase["id"][:12], "issue_date": today.isoformat(),
            "material_id": order.material["id"], "idempotency_key": key or uuid.uuid4().hex, **extra}
        return service.issue_order(actor or c.user, order.source["id"], body), body

    def mapping(old, order, *, key=None, actor=None, **extra):
        body = {"version": c.current(order.source)["version"], "purchase_version": c.current(old.purchase)["version"],
            "source_system": "manual-approved-order-register", "external_order_number": "EXT-" + uuid.uuid4().hex,
            "material_id": order.material["id"], "evidence": "人工逐项核对实际外部订单编号原件，本地映射不表示已发送",
            "idempotency_key": key or uuid.uuid4().hex, **extra}
        return service.map_external(actor or c.user, order.source["id"], body), body

    def api(actor=None):
        from hive.enterprise.api import install_enterprise_routes
        app = FastAPI()
        @app.exception_handler(ValueError)
        async def errors(_request, error):
            return JSONResponse({"detail": str(error)}, status_code=403 if isinstance(error, AccessError) else 409)
        install_enterprise_routes(app, c.store, SimpleNamespace(), lambda: actor or c.user)
        return TestClient(app)

    def second_admin():
        # Fixture-only role provisioning. A separately authenticated actor avoids
        # one account's identity-row lock accidentally serializing the race.
        with c.store._transaction() as connection:
            connection.execute("UPDATE users SET role='admin' WHERE id=? AND tenant_id=?", (c.member.user_id, c.user.tenant_id))
        return c.auth.login("cost-member@test.local", "project cost password")[0]

    return SimpleNamespace(**{**vars(c), **locals(), "operation_service": c.service, "sourcing": service})


def test_actual_quotes_preserve_tax_currency_validity_and_delivery_without_implicit_conversion(sourcing):
    c = sourcing
    old = c.setup()
    quotes = [c.quote(old), c.quote(old, currency="USD"), c.quote(old, quantity="5"), c.quote(old, unit="箱")]
    result = c.sourcing.compare(c.user, {"purchase_id": old.purchase["id"], "quote_ids": [q.source["id"] for q in quotes]})
    assert len(result["quotes"]) == 4
    payload = json.dumps(result, ensure_ascii=False)
    for fact in ("CNY", "USD", "400", "52", "460", "valid_until", "delivery_terms", "payment_terms", "箱"):
        assert fact in payload
    # Read comparison must not create purchase order or another budget holding.
    assert len(c.store.list(RESERVATIONS, c.user)) == 1


def test_approved_order_issue_is_append_only_does_not_reserve_again_and_replays_original_fact(sourcing):
    c = sourcing
    old = c.setup(project=True)
    frozen = c.facts(POSTINGS, RESERVATIONS, BASELINES, ASSIGNMENTS, COSTS)
    original_values = deepcopy(c.current(old.purchase)["values"])
    order = c.ready(old)
    result, body = c.issue(old, order, key="original-issued-order")
    fact = result["order"]
    assert fact["revision"] == 1 and fact["source_id"] == order.source["id"]
    assert c.current(old.purchase)["values"] == original_values
    c.assert_frozen(frozen)
    replay = c.sourcing.issue_order(c.user, order.source["id"], body)
    assert replay["replayed"] and replay["order"]["id"] == fact["id"]
    status = c.sourcing.command_status(c.user, order.source["id"], "order_issue", body["idempotency_key"])
    assert status["found"] and status["order"]["id"] == fact["id"]
    with pytest.raises(ConflictError):
        c.sourcing.issue_order(c.user, order.source["id"], {**body, "order_number": "DIFFERENT-NUMBER"})
    c.assert_frozen(frozen)


@pytest.mark.parametrize("change", [
    {"total_amount": "460.01"}, {"tax_amount": "52.001", "total_amount": "460.001"}, {"quantity": "0"},
    {"valid_from": "2099-01-01", "valid_until": "2098-01-01"},
])
def test_invalid_tax_total_or_validity_is_not_comparable(sourcing, change):
    c = sourcing
    old = c.setup()
    with pytest.raises((ValueError, ConflictError)):
        quote = c.quote(old, **change)
        c.sourcing.compare(c.user, {"purchase_id": old.purchase["id"], "quote_ids": [quote.source["id"]]})


@pytest.mark.parametrize("change", [
    {"currency": "USD"}, {"quantity": "5"}, {"unit": "箱"},
    {"net_amount": "500", "tax_amount": "65", "freight_amount": "0", "total_amount": "565"},
])
def test_selected_quote_must_fit_approved_quantity_unit_currency_and_budget(sourcing, change):
    c = sourcing
    old = c.setup()
    quoted = c.quote(old, **change)
    with pytest.raises((ValueError, ConflictError)):
        c.create_order(old, [quoted])


@pytest.mark.parametrize("failure", ["quote_unapproved", "supplier_unapproved", "missing_file", "tampered_file"])
def test_quotes_require_actual_standard_approval_and_original_files(sourcing, failure):
    c = sourcing
    old = c.setup()
    supplied = c.supplier(approved=failure != "supplier_unapproved")
    quoted = c.quote(old, supplied_by=supplied, approved=failure != "quote_unapproved", material=failure != "missing_file")
    if failure == "tampered_file":
        _, path = c.materials.download(c.user, quoted.material["id"])
        path.write_bytes(b"changed supplier pricing after approved quotation")
    with pytest.raises((ValueError, ConflictError)):
        c.create_order(old, [quoted])


def test_single_supplier_requires_explicit_justification_even_with_two_quotations(sourcing):
    c = sourcing
    old = c.setup()
    supplier = c.supplier()
    quotes = [c.quote(old, supplied_by=supplier), c.quote(old, supplied_by=supplier)]
    with pytest.raises((ValueError, ConflictError)):
        c.create_order(old, quotes, single_source_reason="")
    assert c.create_order(old, quotes)[0]["status"] == "draft"


@pytest.mark.parametrize("failure", ["unapproved", "edited_source", "wrong_material", "empty_material", "tampered_quote", "expired_backdate"])
def test_issue_requires_original_generated_approval_nonempty_order_material_and_current_quote(sourcing, failure):
    c = sourcing
    old = c.setup()
    quoted = c.quote(old, valid_until=(c.today - timedelta(days=1)).isoformat(),
                      valid_from=(c.today - timedelta(days=3)).isoformat()) if failure == "expired_backdate" else c.quote(old)
    with pytest.raises((ValueError, ConflictError)):
        source, _ = c.create_order(old, [quoted])
        original = c.file(source, content=b"" if failure == "empty_material" else b"actual approved purchase order document")
        if failure == "edited_source":
            source = c.records.edit(c.user, source["id"], {"version": c.current(source)["version"],
                "values": {**c.current(source)["values"], "selection_reason": "unapproved replaced source content"}})
        if failure != "unapproved":
            source = c.approve(source)
        if failure == "tampered_quote":
            _, path = c.materials.download(c.user, quoted.material["id"])
            path.write_bytes(b"changed quotation original before order issue")
        order = SimpleNamespace(source=source, material=original)
        c.issue(old, order, **({"material_id": quoted.material["id"]} if failure == "wrong_material" else
                               {"issue_date": (c.today - timedelta(days=2)).isoformat()} if failure == "expired_backdate" else {}))


def test_effective_purchase_change_requires_new_order_edition_retains_old_edition_and_original_demands(sourcing):
    c = sourcing
    old = c.setup()
    first = c.ready(old)
    original_result, original_body = c.issue(old, first)
    original = original_result["order"]
    source = c.change(old, "8", "400")[0]
    c.apply_change(old, source)
    assert c.sourcing.summary(c.user, old.purchase["id"])["needs_revision"] is True
    quote = c.quote(old, quantity="8", net_amount="300", tax_amount="39", freight_amount="1", total_amount="340")
    second = c.ready(old, [quote], previous=original)
    issued = c.issue(old, second)[0]["order"]
    assert issued["order_id"] == original["order_id"]
    assert issued["order_number"] == original["order_number"]
    assert issued["revision"] == 2 and issued["previous_issue_id"] == original["id"]
    summary = c.sourcing.summary(c.user, old.purchase["id"])
    assert summary["needs_revision"] is False and len(summary["orders"]) == 2
    assert c.current(old.purchase)["values"]["quantity"] == 10
    assert c.current(old.purchase)["values"]["budget"] == "500"
    status = c.sourcing.command_status(c.user, first.source["id"], "order_issue", original_body["idempotency_key"])
    assert status["found"] and status["order"]["id"] == original["id"]
    assert status["summary"]["current_order"]["id"] == issued["id"]
    assert c.sourcing.issue_order(c.user, first.source["id"], original_body)["order"]["id"] == original["id"]
    assert len(c.sourcing.summary(c.user, old.purchase["id"])["orders"]) == 2


def test_source_created_before_approved_change_cannot_issue_against_old_funding_or_quantity(sourcing):
    c = sourcing
    old = c.setup()
    pending = c.ready(old)
    c.apply_change(old, c.change(old, "8", "400")[0])
    with pytest.raises(ConflictError):
        c.issue(old, pending)


def test_external_mapping_is_local_one_to_one_and_all_original_facts_stay_immutable(sourcing):
    c = sourcing
    old = c.setup()
    order = c.ready(old)
    issued = c.issue(old, order)[0]["order"]
    frozen = c.facts(POSTINGS, RESERVATIONS, COSTS)
    result, body = c.mapping(old, order, key="verified-local-external-map")
    assert result["mapping"]["order_id"] == issued["order_id"]
    assert result["mapping"]["external_order_number"] == body["external_order_number"]
    replay = c.sourcing.map_external(c.user, order.source["id"], body)
    assert replay["replayed"] and replay["mapping"]["id"] == result["mapping"]["id"]
    with pytest.raises(ConflictError):
        c.mapping(old, order)
    c.assert_frozen(frozen)
    second = c.setup()
    second_order = c.ready(second)
    c.issue(second, second_order)
    with pytest.raises(ConflictError):
        c.mapping(second, second_order, external_order_number=body["external_order_number"])


def test_two_issuers_race_on_one_order_head_and_cannot_create_two_first_editions(sourcing):
    c = sourcing
    old = c.setup()
    orders = [c.ready(old), c.ready(old)]
    second_admin = c.second_admin()
    barrier = Barrier(2)
    def run(pair):
        order, actor = pair
        barrier.wait(timeout=15)
        try:
            return c.issue(old, order, actor=actor)[0]["order"]
        except ConflictError:
            return None
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(run, zip(orders, [c.user, second_admin])))
    assert sum(result is not None for result in results) == 1
    assert len(c.sourcing.summary(c.user, old.purchase["id"])["orders"]) == 1


def test_current_quote_and_supplier_field_revocation_closes_record_material_process_and_recovery(sourcing):
    c = sourcing
    old = c.setup()
    order = c.ready(old)
    issued, issue_body = c.issue(old, order)
    selected = order.quotes[0]
    policy = AccessPolicy(c.store)
    policy.save(c.user, "supplier", {"version": 0, "fields": {"qualification": {"read": []}}})
    for read in (lambda: c.records.get(c.member, selected.source["id"]),
                 lambda: c.records.get(c.member, order.source["id"]),
                 lambda: c.records.history(c.member, order.source["id"]),
                 lambda: c.materials.list(c.member, order.source["id"]),
                 lambda: c.materials.verify(c.member, order.material["id"]),
                 lambda: c.materials.download(c.member, order.material["id"]),
                 lambda: c.processes.get(c.member, c.current(order.source)["last_process_id"]),
                 lambda: c.sourcing.summary(c.member, old.purchase["id"]),
                 lambda: c.sourcing.command_status(c.user, order.source["id"], "order_issue", issue_body["idempotency_key"])):
        with pytest.raises(AccessError):
            read()
    rows, count = c.records.records(c.member, object_key="purchase_order_source")
    assert count == 0 and rows == []
    assert order.source["id"] not in c.records.export_csv(c.member, "purchase_order_source")


def test_disabled_principal_never_issues_or_recovers_using_cached_identity(sourcing):
    c = sourcing
    old = c.setup()
    order = c.ready(old)
    old_member, token = c.auth.login("cost-member@test.local", "project cost password")
    disabled = c.auth.set_member_status(c.user, c.member.user_id, {"version": 0, "enabled": False, "reason": "暂停办理身份"})
    for read in (lambda: c.sourcing.summary(old_member, old.purchase["id"]),
                 lambda: c.sourcing.command_status(old_member, old.purchase["id"], "order_create", order.body["idempotency_key"]),
                 lambda: c.issue(old, order, actor=old_member)):
        with pytest.raises(AccessError):
            read()
    c.auth.set_member_status(c.user, c.member.user_id, {"version": disabled["version"], "enabled": True, "reason": "重新启用新身份"})
    with pytest.raises(AccessError):
        c.auth.authenticate(token)
    with pytest.raises(AccessError):
        c.sourcing.summary(old_member, old.purchase["id"])


def test_actual_commit_response_loss_recovers_create_issue_and_map_with_same_original_keys(sourcing, monkeypatch):
    c = sourcing
    old = c.setup()
    quotes = [c.quote(old)]
    original_transaction = c.store._transaction
    @contextmanager
    def lost_after_commit():
        with original_transaction() as connection:
            yield connection
        raise ConnectionError("simulated response loss after actual database COMMIT")
    with monkeypatch.context() as patch:
        patch.setattr(c.store, "_transaction", lost_after_commit)
        with pytest.raises(ConnectionError):
            c.create_order(old, quotes, key="lost-create-original")
    create = c.sourcing.command_status(c.user, old.purchase["id"], "order_create", "lost-create-original")
    assert create["found"] and create["replayed"]
    source = create["record"]
    order = SimpleNamespace(source=source, material=c.file(source))
    order.source = c.approve(source)
    with monkeypatch.context() as patch:
        patch.setattr(c.store, "_transaction", lost_after_commit)
        with pytest.raises(ConnectionError):
            c.issue(old, order, key="lost-issue-original")
    issued = c.sourcing.command_status(c.user, source["id"], "order_issue", "lost-issue-original")
    assert issued["found"] and issued["order"]["source_id"] == source["id"]
    with monkeypatch.context() as patch:
        patch.setattr(c.store, "_transaction", lost_after_commit)
        with pytest.raises(ConnectionError):
            c.mapping(old, order, key="lost-mapping-original", external_order_number="EXTERNAL-LOST-ORIGINAL")
    mapped = c.sourcing.command_status(c.user, source["id"], "order_map", "lost-mapping-original")
    assert mapped["found"] and mapped["mapping"]["external_order_number"] == "EXTERNAL-LOST-ORIGINAL"
    assert len(c.sourcing.summary(c.user, old.purchase["id"])["orders"]) == 1


def test_real_http_routes_use_public_services_and_reject_manually_marked_approved_source(sourcing):
    c = sourcing
    old = c.setup()
    quoted = c.quote(old)
    with c.api() as client:
        compared = client.post("/api/enterprise/procurement-sourcing/compare", json={"purchase_id": old.purchase["id"], "quote_ids": [quoted.source["id"]]})
        assert compared.status_code == 200
        source, _ = c.create_order(old, [quoted])
        original = c.file(source)
        # Deliberate integrity fault, not an accepted approval fixture.
        c.store.update(RECORDS, source["id"], c.user, {"status": "approved"})
        response = client.post(f"/api/enterprise/procurement-sourcing/orders/{source['id']}/issue", json={
            "version": c.current(source)["version"], "purchase_version": c.current(old.purchase)["version"],
            "order_number": "NO-REAL-APPROVAL", "issue_date": c.today.isoformat(), "material_id": original["id"],
            "idempotency_key": "tampered-approval-state"})
        assert response.status_code == 409


def test_order_number_is_unique_across_purchases_and_order_map_rejects_wrong_original(sourcing):
    c = sourcing
    first = c.setup()
    first_order = c.ready(first)
    c.issue(first, first_order, order_number="ONE-LOCAL-PO-NUMBER")
    second = c.setup()
    second_order = c.ready(second)
    with pytest.raises(ConflictError):
        c.issue(second, second_order, order_number="ONE-LOCAL-PO-NUMBER")
    c.issue(second, second_order)
    with pytest.raises(ConflictError):
        c.mapping(second, second_order, material_id=first_order.material["id"])


def test_two_orders_cannot_concurrently_claim_same_external_number(sourcing):
    c = sourcing
    cases = [(c.setup(), None), (c.setup(), None)]
    prepared = []
    for old, _ in cases:
        order = c.ready(old)
        c.issue(old, order)
        prepared.append((old, order))
    actors = [c.user, c.second_admin()]
    barrier = Barrier(2)
    def run(pair):
        (old, order), actor = pair
        barrier.wait(timeout=15)
        try:
            return c.mapping(old, order, actor=actor, external_order_number="ONE-EXTERNAL-PO-CLAIM")[0]["mapping"]
        except ConflictError:
            return None
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(run, zip(prepared, actors)))
    assert sum(result is not None for result in results) == 1


def test_terminated_purchase_cannot_generate_new_order_and_unfunded_approval_cannot_issue(sourcing):
    c = sourcing
    old = c.setup()
    quoted = c.quote(old)
    c.apply_change(old, c.change(old, "6", "300", change_type="terminate")[0])
    with pytest.raises(ConflictError):
        c.create_order(old, [quoted])
    old2 = SimpleNamespace(purchase=c.create("purchase_request", {"items": "未占用资金采购",
        "quantity": 10, "unit": "台", "budget": "500", "currency": "CNY", "reason": "先审批后落实资金"})[0])
    quoted2 = c.quote(old2)
    with pytest.raises(ConflictError):
        c.create_order(old2, [quoted2])


def test_quote_from_other_purchase_and_selected_quote_outside_comparison_are_rejected(sourcing):
    c = sourcing
    first, other = c.setup(), c.setup()
    original, wrong = c.quote(first), c.quote(other)
    with pytest.raises((ValueError, ConflictError)):
        c.create_order(first, [wrong])
    with pytest.raises(ValueError):
        c.create_order(first, [original], selected=wrong)
    with pytest.raises(ValueError):
        c.create_order(first, [original, original])


def test_minor_money_units_remain_exact_beyond_javascript_safe_integer(sourcing):
    c = sourcing
    old = c.setup(amount="9007199254740993.01", budget=c.budget("9007199254740993.01"))
    quoted = c.quote(old, net_amount="9007199254740993", tax_amount="0.01", freight_amount="0", total_amount="9007199254740993.01")
    order = c.ready(old, [quoted])
    fact = c.issue(old, order)[0]["order"]
    assert "9007199254740993.01" in json.dumps(fact)
    assert c.procurement.summary(c.user, old.budget["id"])["available_amount"] == "0"


def test_returned_net_quantity_and_existing_costs_are_preserved_by_sourcing(sourcing):
    c = sourcing
    old = c.setup(accepted=10, project=True)
    returned = c.create_return(old, "2")
    c.confirm(old, returned)
    assert c.procurement.summary(c.user, old.purchase["id"])["remaining_quantity"] == "2"
    before = c.facts(POSTINGS, RESERVATIONS, COSTS)
    order = c.ready(old)
    c.issue(old, order)
    c.assert_frozen(before)
    assert c.procurement.summary(c.user, old.purchase["id"])["remaining_quantity"] == "2"


def test_quote_changing_supplier_cannot_expose_prior_private_reference_through_history(sourcing):
    c = sourcing
    old = c.setup()
    original_supplier = c.supplier()
    replacement_supplier = c.supplier()
    quoted = c.quote(old, supplied_by=original_supplier, approved=False)
    source = c.current(quoted.source)
    c.records.edit(c.user, source["id"], {"version": source["version"],
        "values": {**source["values"], "supplier_id": replacement_supplier["id"]}})
    c.store.update(RECORDS, original_supplier["id"], c.user, {"scope": "private"})
    with pytest.raises(AccessError):
        c.records.history(c.member, source["id"])


def test_unselected_comparison_supplier_is_still_protected_in_frozen_order_and_recovery(sourcing):
    c = sourcing
    old = c.setup()
    quotes = [c.quote(old), c.quote(old)]
    order = c.ready(old, quotes)
    c.issue(old, order)
    c.store.update(RECORDS, quotes[1].supplier["id"], c.user, {"scope": "private"})
    with pytest.raises(AccessError):
        c.records.get(c.member, order.source["id"])
    with pytest.raises(AccessError):
        c.materials.download(c.member, order.material["id"])
    with pytest.raises(AccessError):
        c.sourcing.summary(c.member, old.purchase["id"])


def test_commands_keep_result_pointers_without_repeating_all_comparison_business_payloads(sourcing):
    from hive.enterprise.procurement_sourcing import COMMANDS
    c = sourcing
    old = c.setup()
    order = c.ready(old)
    c.issue(old, order)
    c.mapping(old, order)
    commands = c.store.list(COMMANDS, c.user)
    assert {row["action"] for row in commands} == {"order_create", "order_issue", "order_map"}
    for row in commands:
        assert row["result_id"] and "result" not in row and "summary" not in row
        assert "对照含税总价" not in json.dumps(row, ensure_ascii=False)
        assert "供应商承担运输" not in json.dumps(row, ensure_ascii=False)
        assert len(json.dumps(row, ensure_ascii=False).encode()) < 12000


def test_external_identity_stays_on_stable_order_after_new_edition_and_old_source_cannot_bind(sourcing):
    c = sourcing
    old = c.setup()
    first = c.ready(old)
    original = c.issue(old, first)[0]["order"]
    mapped, body = c.mapping(old, first)
    second = c.ready(old, previous=original)
    current = c.issue(old, second)[0]["order"]
    summary = c.sourcing.summary(c.user, old.purchase["id"])
    assert summary["mapping"]["id"] == mapped["mapping"]["id"]
    assert summary["mapping"]["order_id"] == current["order_id"] == original["order_id"]
    recovered = c.sourcing.map_external(c.user, first.source["id"], body)
    assert recovered["mapping"]["id"] == mapped["mapping"]["id"] and recovered["replayed"]
    with pytest.raises(ConflictError):
        c.mapping(old, first)
    with pytest.raises(ConflictError):
        c.mapping(old, second)


def test_expiry_after_approval_cannot_be_bypassed_by_backdated_order_issue(sourcing, monkeypatch):
    c = sourcing
    old = c.setup()
    quote = c.quote(old, valid_until=c.today.isoformat())
    order = c.ready(old, [quote])
    monkeypatch.setattr(c.sourcing, "_today", lambda: c.today + timedelta(days=1))
    with pytest.raises(ConflictError):
        c.issue(old, order, issue_date=c.today.isoformat())


def test_quote_and_order_source_history_rechecks_original_snapshot_after_draft_edit(sourcing):
    c = sourcing
    old = c.setup()
    quotes = [c.quote(old), c.quote(old)]
    source, _ = c.create_order(old, quotes)
    changed = c.current(source)
    snapshot = json.loads(changed["values"]["comparison_snapshot"])
    snapshot["quotes"] = [item for item in snapshot["quotes"] if item["id"] != quotes[1].source["id"]]
    c.records.edit(c.user, source["id"], {"version": changed["version"],
        "values": {**changed["values"], "comparison_snapshot": json.dumps(snapshot, ensure_ascii=False)}})
    c.store.update(RECORDS, quotes[1].supplier["id"], c.user, {"scope": "private"})
    with pytest.raises(AccessError):
        c.records.history(c.member, source["id"])
