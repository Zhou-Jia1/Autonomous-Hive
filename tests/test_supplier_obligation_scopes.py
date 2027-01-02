"""Actual old orders keep their original governance responsibility across remaps."""

import hashlib
import json

import pytest
from test_supplier_financial_obligations import (  # noqa: F401
    decimal_case,
    decimal_pg_url,
    invoices,
    lots,
    no_remote_calls,
    operations,
    payables,
    project_cost,
    sourcing,
)
from test_supplier_financial_obligations import financial_supplier as financial_fixture
from test_supplier_support import establish_scope, key, register_supplier

from hive.enterprise.permissions import AccessPolicy
from hive.enterprise.supplier_governance_contract import (
    OPERATION_SOURCE,
    ORDER_BASIS_FIELD,
    ORDER_BASIS_PROTOCOL,
    ORIGIN_SCOPES,
)
from hive.enterprise.supplier_obligations import ScopeMappingRequired, SupplierObligations
from hive.store import AccessError, ConflictError

financial_supplier = financial_fixture


def map_origin(g, purchase, policy, *, previous=None, actor=None):
    data = {"operation": "origin_mapping", "purchase_id": purchase["id"], "policy_id": policy["id"]}
    if previous:
        data["previous_mapping_id"] = previous["id"]
    return g.gov_applied(data, actor=actor).result["result"]


def close_open_order(c):
    """Real M approved decrease closes unused coverage without erasing N debts."""
    with c.store._read_snapshot() as con:
        states = {p["id"]: c.planning.effects.origin_state(con, c.user, c.current(p)) for p in c.s.originals}
        allocations = {
            line["allocation_id"]: c.planning.effects.allocation_state(con, c.user, line["allocation_id"])
            for line in c.order["lines"]
        }
    body = {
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
        "reason": "实际关闭未履约覆盖；保留全部既有债务与财务限制",
        "idempotency_key": key(),
    }
    source = c.planning.create_plan(c.user, body)["record"]
    material = c.file(source)
    source = c.approve(c.current(source))
    c.planning.apply_plan(
        c.user,
        source["id"],
        {
            "version": source["version"],
            "material_id": material["id"],
            "origin_versions": {p["id"]: c.current(p)["version"] for p in c.s.originals},
            "idempotency_key": key(),
        },
    )


def settle(c, payable):
    cash = c.actual_payment(amount=payable["amount"], reference="ACTUAL-SCOPE-CASH-" + key())
    source = c.service.create_settlement(
        c.user,
        {
            **c.base_body(),
            "payment_event_id": cash.result["result"]["id"],
            "lines": [{"key": "actual", "payable_id": payable["id"], "amount": payable["amount"]}],
        },
    )["record"]
    c.applied(source, "settlement")


def scopes(c, g, *, private_second=False):
    _, first = establish_scope(g)
    _, second = establish_scope(g)
    register_supplier(g)
    origins = [next(p for p in c.s.originals if p["id"] == debt["purchase_id"]) for debt in c.debts]
    if private_second:
        # Match output order is not an ownership guarantee. The member must
        # genuinely own the origin they map; no domain permission is invented.
        origins.sort(key=lambda purchase: purchase["owner_id"] == c.member.user_id)
        assert origins[1]["owner_id"] == c.member.user_id
    mappings = [
        map_origin(g, origin, policy, actor=c.member if private_second and i == 1 else None)
        for i, (origin, policy) in enumerate(zip(origins, (first, second), strict=True))
    ]
    return first, second, origins, mappings


def exit_scope(g, policy):
    return g.gov_applied(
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


def test_actual_exit_A_not_blocked_by_existing_scope_B_AP(financial_supplier, tmp_path):
    c, g = financial_supplier
    first, _, _, _ = scopes(c, g)
    settle(c, c.debts[0])
    close_open_order(c)
    with c.store._read_snapshot() as con:
        assert c.service.payable_state(con, c.user, c.debts[0]["id"])["open_amount"] == "0"
        assert c.service.payable_state(con, c.user, c.debts[1]["id"])["open_amount"] == "82.5"
    exited = exit_scope(g, first)
    assert exited["obligations_at_exit"]["locally_closed"] is True
    assert c.debts[1]["id"] not in str(exited["obligations_at_exit"])
    closed = g.gov_applied(
        {
            "operation": "exit_close",
            "exit_id": exited["id"],
            "reviewer_user_ids": [g.user.user_id],
            "closure_basis": "逐项核实本范围实际订单与N结算；其他范围债务保持原归属",
        }
    ).result["result"]
    assert closed["status"] == "exited_closed_local"
    before = read_hashes(c)
    summary = g.governance.summary(g.user, g.supplier["id"])
    after = read_hashes(c)
    assert after == before
    assert summary["obligations"]["locally_closed"] is False
    assert summary["exits"][0]["current_obligations"]["locally_closed"] is True
    (tmp_path / "actual-scope-A-closed-B-debt-summary.json").write_text(
        json.dumps(
            {"summary": summary, "pure_read_before": before, "pure_read_after": after},
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )


def read_hashes(c):
    with c.store._read_snapshot() as con:
        return {
            kind: hashlib.sha256(
                json.dumps(
                    [dict(row) for row in con.execute("SELECT * FROM " + kind + " ORDER BY " + order)],
                    sort_keys=True,
                    ensure_ascii=False,
                    default=str,
                ).encode()
            ).hexdigest()
            for kind, order in (("documents", "kind,id"), ("events", "id"))
        }


def calculate(c, g, policies=None):
    with c.store._read_snapshot() as con:
        user = g.governance.base.admit(con, c.user)
        return SupplierObligations(g.governance.state).calculate(
            con,
            user,
            g.supplier["id"],
            scope_keys=[p["scope_key"] for p in policies] if policies is not None else None,
        )


def test_formal_remapping_does_not_move_old_AP_or_order_responsibility(financial_supplier):
    c, g = financial_supplier
    first, second, origins, mappings = scopes(c, g)
    before = calculate(c, g, [first])
    assert {b["payable_id"] for b in before["local_financial_balances"]} == {c.debts[0]["id"]}
    assert {r["purchase_id"] for r in before["items"] if r["type"] == "open_order"} == {origins[0]["id"]}
    map_origin(g, origins[0], second, previous=mappings[0])
    after = calculate(c, g, [first])
    assert after["items"] == before["items"]
    assert after["local_financial_balances"] == before["local_financial_balances"]
    assert (ORIGIN_SCOPES, mappings[0]["id"]) in after["_fact_refs"]
    other = calculate(c, g, [second])
    assert {b["payable_id"] for b in other["local_financial_balances"]} == {c.debts[1]["id"]}
    assert c.debts[0]["id"] not in str(other)


def test_unmapped_old_obligation_is_generic_unknown_not_zero(financial_supplier):
    c, g = financial_supplier
    _, first = establish_scope(g)
    register_supplier(g)
    origin = next(p for p in c.s.originals if p["id"] == c.debts[0]["purchase_id"])
    map_origin(g, origin, first)
    with pytest.raises(ScopeMappingRequired) as error:
        calculate(c, g, [first])
    assert not any(p["id"] in str(error.value) for p in c.s.originals)
    assert not any(p["id"] in str(error.value) for p in c.debts)
    assert calculate(c, g)["locally_closed"] is False
    exited = exit_scope(g, first)
    assert exited["obligations_at_exit"]["authority_complete"] is False
    assert exited["obligations_at_exit"]["items"] == []
    with pytest.raises(ScopeMappingRequired):
        g.gov_applied(
            {
                "operation": "exit_close",
                "exit_id": exited["id"],
                "reviewer_user_ids": [g.user.user_id],
                "closure_basis": "缺少原需求正式映射不能核清",
            }
        )


def test_other_scope_mapping_denial_is_not_expanded_or_disclosed(financial_supplier):
    c, g = financial_supplier
    first, second, origins, mappings = scopes(c, g, private_second=True)
    first_debt = next(debt for debt in c.debts if debt["purchase_id"] == origins[0]["id"])
    second_debt = next(debt for debt in c.debts if debt["purchase_id"] == origins[1]["id"])
    AccessPolicy(c.store).save(
        c.user,
        OPERATION_SOURCE["origin_mapping"],
        {"version": 0, "fields": {"supplier_data": {"read": [{"type": "owner"}]}}},
    )
    result = calculate(c, g, [first])
    assert result["authority_complete"] is True
    assert {b["payable_id"] for b in result["local_financial_balances"]} == {first_debt["id"]}
    assert mappings[1]["id"] not in str(result)
    assert second_debt["id"] not in str(result)
    assert (ORIGIN_SCOPES, mappings[0]["id"]) in result["_fact_refs"]
    with pytest.raises(AccessError):
        calculate(c, g, [second])


def test_coupled_unknown_request_and_unassigned_cash_remain_real_obligations(financial_supplier):
    c, g = financial_supplier
    first, second, _, _ = scopes(c, g)
    source = c.service.create_request(c.user, c.request_body())["record"]
    request = c.applied(source, "request")[0]["result"]
    source = c.service.create_execution_observation(
        c.user, {**c.base_body(), "request_id": request["id"], "state": "outcome_unknown"}
    )["record"]
    c.applied(source, "execution")
    cash = c.actual_payment(amount="5", reference="ACTUAL-UNASSIGNED-CASH-" + key()).result["result"]
    for policy in (first, second):
        result = calculate(c, g, [policy])
        assert result["locally_closed"] is False
        assert [r["request_id"] for r in result["items"] if r["type"] == "unknown_execution"] == [
            request["id"]
        ]
        free = [r for r in result["items"] if r["type"] == "unallocated_supplier_cash"]
        assert len(free) == 1 and free[0]["amount"] == "5"
        assert free[0]["scope_status"] == "unassigned" and free[0]["payment_event_id"] == cash["id"]


def test_unrelated_request_execution_unknown_not_moved_into_A(financial_supplier):
    c, g = financial_supplier
    first, second, _, _ = scopes(c, g)
    body = c.request_body()
    body["lines"] = [body["lines"][1]]
    source = c.service.create_request(c.user, body)["record"]
    request = c.applied(source, "request")[0]["result"]
    source = c.service.create_execution_observation(
        c.user, {**c.base_body(), "request_id": request["id"], "state": "outcome_unknown"}
    )["record"]
    c.applied(source, "execution")
    first_result = calculate(c, g, [first])
    assert not any(r["type"] == "unknown_execution" for r in first_result["items"])
    assert request["id"] not in str(first_result)
    other = calculate(c, g, [second])
    assert any(r["type"] == "unknown_execution" and r["request_id"] == request["id"] for r in other["items"])


def test_actual_advance_unknown_is_retained_only_in_original_scope(financial_supplier):
    c, g = financial_supplier
    first, second, _, _ = scopes(c, g)
    payable = c.debts[0]
    source = c.service.create_advance(
        c.user,
        {
            **c.base_body(),
            "purchase_id": payable["purchase_id"],
            "allocation_id": payable["allocation_id"],
            "buyer_id": c.buyer["id"],
            "supplier_profile_id": c.supplier["id"],
            "account_id": c.account["id"],
            "amount": "10",
            "currency": "CNY",
            "due_date": c.today.isoformat(),
            "order_kind": "allocated",
            "issue_id": c.order["id"],
            "terms_evidence": "真实原订单批准预付条款，本地人工对照实际原件",
        },
    )["record"]
    advance = c.applied(source, "advance")[0]["result"]
    source = c.service.create_execution_observation(
        c.user, {**c.base_body(), "advance_id": advance["id"], "state": "outcome_unknown"}
    )["record"]
    c.applied(source, "execution")
    first_result = calculate(c, g, [first])
    assert any(
        row["type"] == "untransferred_advance" and row["amount"] == "10" for row in first_result["items"]
    )
    assert any(
        row["type"] == "unknown_execution" and row["advance_id"] == advance["id"]
        for row in first_result["items"]
    )
    other = calculate(c, g, [second])
    assert advance["id"] not in str(other)


def test_malformed_governance_stamps_on_real_issue_are_rejected_without_writing_facts(financial_supplier):
    """Only negative metadata copies, never fake approved positive writer facts."""
    c, g = financial_supplier
    first, _, origins, _ = scopes(c, g)
    from hive.enterprise.procurement_allocation_effects import ORDER_ISSUES

    before = read_hashes(c)
    with c.store._read_snapshot() as con:
        user = g.governance.base.admit(con, c.user)
        issue = g.governance.base.raw(con, user, ORDER_ISSUES, c.order["id"])

        def null_entry(identifier):
            return {
                "purchase_id": identifier,
                "mapping_id": None,
                "scope_key": None,
                "policy_id": None,
                "admission_id": None,
            }

        for entries in (
            [null_entry(origins[0]["id"])],
            [null_entry([origins[0]["id"]]), null_entry(origins[1]["id"])],
            [{**null_entry(origins[0]["id"]), "scope_key": first["scope_key"]}, null_entry(origins[1]["id"])],
        ):
            corrupt = {
                **issue,
                ORDER_BASIS_FIELD: {
                    "format_version": 1,
                    "protocol": ORDER_BASIS_PROTOCOL,
                    "supplier_id": g.supplier["id"],
                    "scopes": [],
                    "origin_mappings": entries,
                },
            }
            with pytest.raises(ConflictError):
                g.governance.state.historical_mapping(con, user, origins[0]["id"], corrupt)
    assert read_hashes(c) == before
