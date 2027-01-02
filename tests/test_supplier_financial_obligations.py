"""Real N account/AP/request/cash chains remain authoritative during supplier exit."""

from datetime import timedelta
from types import SimpleNamespace

import pytest
from supplier_legacy_writer import bind_legacy_orders
from test_procurement_payables import (  # noqa: F401
    decimal_case,
    decimal_pg_url,
    invoices,
    operations,
    project_cost,
)
from test_procurement_payables import lots as normal_lots_fixture
from test_procurement_payables import (
    payables as payable_fixture,
)
from test_procurement_payables import sourcing as sourcing_fixture
from test_supplier_support import attach_governance, establish_scope, key, register_supplier

from hive.enterprise.organisation import OrganisationService, UnitCreate
from hive.enterprise.permissions import AccessPolicy
from hive.enterprise.procurement_finance_contract import (
    ACCOUNTS,
    FINANCE_SECRETS,
    PAYABLES,
    PAYMENT_EVENTS,
    PAYMENT_MATCHES,
    PAYMENT_RESERVATIONS,
)
from hive.store import ConflictError

payables = payable_fixture
sourcing = sourcing_fixture


@pytest.fixture
def lots(sourcing, monkeypatch, tmp_path):
    """Only supplier historical tests use actual pinned-N5 issuance transport."""
    context = normal_lots_fixture.__wrapped__(sourcing)
    return bind_legacy_orders(context, monkeypatch, tmp_path)


@pytest.fixture(autouse=True)
def no_remote_calls(monkeypatch):
    from hive.provider import ModelProvider

    calls = []

    async def forbidden(*args, **kwargs):
        calls.append("unexpected model request")
        raise AssertionError("Supplier governance must not call a paid or remote model")

    monkeypatch.setattr(ModelProvider, "request", forbidden)
    yield calls
    assert calls == []


@pytest.fixture
def financial_supplier(payables):
    c = payables
    g = attach_governance(
        SimpleNamespace(
            store=c.store,
            user=c.user,
            records=c.records,
            materials=c.materials,
            processes=c.processes,
            today=c.today.isoformat(),
            until=(c.today + timedelta(days=365)).isoformat(),
            supplier=c.s.supplier,
        )
    )
    g.unit = OrganisationService(c.store).create_unit(
        c.user, UnitCreate(name="真实历史采购接续组织", type="company", code=key())
    )
    return c, g


def facts(c):
    with c.store._read_snapshot() as con:
        return {
            kind: c.service.base.rows(con, c.user, kind)
            for kind in (
                ACCOUNTS,
                FINANCE_SECRETS,
                PAYABLES,
                PAYMENT_EVENTS,
                PAYMENT_MATCHES,
                PAYMENT_RESERVATIONS,
            )
        }


def map_actual_origins(c, g, policy):
    """A genuine pre-governance order receives an explicit approved legacy scope."""
    for purchase in c.s.originals:
        g.gov_applied(
            {"operation": "origin_mapping", "purchase_id": purchase["id"], "policy_id": policy["id"]}
        )


def test_formal_contact_and_scoped_profile_mask_reuse_real_N_without_touching_financial_facts(
    financial_supplier,
):
    c, g = financial_supplier
    before = facts(c)
    g.gov_applied(
        {
            "operation": "contact_change",
            "supplier_id": g.supplier["id"],
            "purpose": "historical_order_delivery",
            "name": "正式履约联系人",
            "channel_type": "email",
            "channel": "supplier-contact@local.test",
            "visibility": "team",
            "valid_from": g.today,
            "valid_until": g.until,
            "reviewer_user_ids": [g.user.user_id],
        }
    )
    summary = g.governance.summary(g.user, g.supplier["id"])
    profiles = summary["finance_profiles"]
    assert len(profiles) == 1 and profiles[0]["id"] == c.supplier["id"]
    account = profiles[0]["accounts"][0]
    assert account["id"] == c.account["id"] and account["mask"] == c.account["mask"] and account["current"]
    assert set(account) == {"id", "source_id", "mask", "currency", "current", "external_verified"}
    assert c.secret_body["account_number"] not in str(summary)
    assert facts(c) == before
    account_policy = AccessPolicy(c.store).save(
        c.user, "supplier_account_change", {"version": 0, "fields": {"finance_data": {"read": []}}}
    )
    restricted = g.governance.summary(g.user, g.supplier["id"])
    assert len(restricted["contacts"]) == 1 and restricted["finance_profiles"] == []
    # These APs and actual orders predate any request/cash/advance. Their
    # authority closure does not include an unrelated current bank account.
    assert restricted["obligations"]["authority_complete"] is True
    assert restricted["obligations"]["locally_closed"] is False
    assert {row["payable_id"] for row in restricted["obligations"]["local_financial_balances"]} == {
        payable["id"] for payable in c.debts
    }
    assert c.account["id"] not in str(restricted)
    assert c.secret_body["account_number"] not in str(restricted)
    AccessPolicy(c.store).save(
        c.user, "supplier_account_change", {"version": account_policy["version"], "fields": {}}
    )
    source = c.current({"id": c.debts[0]["source_id"]})
    assert source["object_key"] == "purchase_invoice_match_source"
    AccessPolicy(c.store).save(
        c.user, source["object_key"], {"version": 0, "fields": {"finance_data": {"read": []}}}
    )
    missing_basis = g.governance.summary(g.user, g.supplier["id"])
    assert len(missing_basis["contacts"]) == 1
    assert missing_basis["obligations"]["authority_complete"] is False
    assert missing_basis["obligations"]["locally_closed"] is False
    assert missing_basis["obligations"]["items"] == []
    assert missing_basis["obligations"]["local_financial_balances"] == []
    assert facts(c) == before


def test_exit_with_actual_AP_and_unknown_execution_cannot_close_or_release_financial_obligations(
    financial_supplier,
):
    c, g = financial_supplier
    _, policy = establish_scope(g)
    register_supplier(g)
    map_actual_origins(c, g, policy)
    source = c.service.create_request(c.user, c.request_body())["record"]
    application = c.applied(source, "request")[0]["result"]
    source = c.service.create_execution_observation(
        c.user, {**c.base_body(), "request_id": application["id"], "state": "outcome_unknown"}
    )["record"]
    c.applied(source, "execution")
    before = facts(c)
    exited = g.gov_applied(
        {
            "operation": "exit",
            "supplier_id": g.supplier["id"],
            "policy_ids": [policy["id"]],
            "exit_date": g.today,
            "handling_owner_id": g.user.user_id,
            "handling_due": g.until,
            "reviewer_user_ids": [g.user.user_id],
        }
    ).result["result"]
    kinds = {row["type"] for row in exited["obligations_at_exit"]["items"]}
    assert {"open_payable", "payment_reservation", "unknown_execution"} <= kinds
    with pytest.raises(ConflictError, match="真实未结"):
        g.gov_applied(
            {
                "operation": "exit_close",
                "exit_id": exited["id"],
                "reviewer_user_ids": [g.user.user_id],
                "closure_basis": "只有退出备注，不构成实际N申请/债务/未知执行处置",
            }
        )
    assert facts(c) == before
    with c.store._read_snapshot() as con:
        assert all(
            c.service.payable_state(con, c.user, p["id"])["reserved_amount"] == "82.5" for p in c.debts
        )


def test_actual_N_settlement_closes_local_exit_then_new_unallocated_cash_reopens_current_obligations(
    financial_supplier,
):
    c, g = financial_supplier
    _, policy = establish_scope(g)
    register_supplier(g)
    map_actual_origins(c, g, policy)
    exited = g.gov_applied(
        {
            "operation": "exit",
            "supplier_id": g.supplier["id"],
            "policy_ids": [policy["id"]],
            "exit_date": g.today,
            "handling_owner_id": g.user.user_id,
            "handling_due": g.until,
            "reviewer_user_ids": [g.user.user_id],
        }
    ).result["result"]
    payment = c.actual_payment()
    source = c.service.create_settlement(
        c.user,
        {
            **c.base_body(),
            "payment_event_id": payment.result["result"]["id"],
            "lines": [
                {"key": str(i), "payable_id": p["id"], "amount": p["amount"]} for i, p in enumerate(c.debts)
            ],
        },
    )["record"]
    c.applied(source, "settlement")
    # The actual order still has unreceived coverage. A paid AP does not close
    # that commitment; use M's real approved decrease path, preserving N facts.
    with c.store._read_snapshot() as con:
        states = {p["id"]: c.planning.effects.origin_state(con, c.user, c.current(p)) for p in c.s.originals}
        allocations = {
            line["allocation_id"]: c.planning.effects.allocation_state(con, c.user, line["allocation_id"])
            for line in c.order["lines"]
        }
    after_settlement = facts(c)
    close = {
        "version": c.current(c.s.originals[0])["version"],
        "origins": [
            {
                "purchase_id": p["id"],
                "version": c.current(p)["version"],
                "expected_epoch": states[p["id"]]["epoch"],
                "retained_amount": states[p["id"]]["balance"]["retained_amount"],
                "retained_reason": states[p["id"]]["balance"]["retained_reason"],
            }
            for p in c.s.originals
        ],
        "lots": [],
        "lines": [],
        "releases": [
            {
                "allocation_id": line["allocation_id"],
                "quantity": allocations[line["allocation_id"]]["ordered_open"],
                "amount": "0",
                "close_order_id": c.order["order_id"],
            }
            for line in c.order["lines"]
        ],
        "reason": "真实退出后明确关闭原订单全部未履约覆盖，金融既有责任与上限保留",
        "idempotency_key": key(),
    }
    decrease = c.planning.create_plan(c.user, close)["record"]
    material = c.file(decrease)
    decrease = c.approve(c.current(decrease))
    c.planning.apply_plan(
        c.user,
        decrease["id"],
        {
            "version": decrease["version"],
            "material_id": material["id"],
            "origin_versions": {p["id"]: c.current(p)["version"] for p in c.s.originals},
            "idempotency_key": key(),
        },
    )
    assert facts(c) == after_settlement
    closure = g.gov_applied(
        {
            "operation": "exit_close",
            "exit_id": exited["id"],
            "reviewer_user_ids": [g.user.user_id],
            "closure_basis": "本人对照真实N现金核对及实际应付未结投影逐项核实，仅认本地闭合",
        }
    ).result["result"]
    assert closure["status"] == "exited_closed_local"
    assert g.governance.summary(g.user, g.supplier["id"])["exits"][0]["status"] == "exited_closed_local"
    c.actual_payment(amount="5", reference="LATER-INDEPENDENT-ACTUAL-CASH")
    summary = g.governance.summary(g.user, g.supplier["id"])
    assert summary["exits"][0]["status"] == "exited_pending_obligations"
    assert summary["exits"][0]["prior_local_closure_has_new_obligations"]
    assert any(
        row["type"] == "unallocated_supplier_cash" and row["amount"] == "5"
        for row in summary["obligations"]["items"]
    )
    assert summary["exit_closures"][0]["status"] == "exited_closed_local"  # Original proof is retained.
