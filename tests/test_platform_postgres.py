"""Cross-adapter regression of the same authenticated flows, not SQL-only mocks."""
from hive.platform_v1.persistence import PlatformRepository
import test_platform_business_purchasing as purchasing
import test_platform_business_sales as crm
from test_platform_delivery import assert_competing_consumers
from test_postgres import pg_store  # noqa: F401 - shared isolated schema fixture


def test_pg_projection_and_history(pg_store):
    repo = PlatformRepository(pg_store)
    assert not pg_store.ready_tasks(0, ordinary_only=True, worker_id="test", cooling=("cold",))
    assert_competing_consumers(repo)
    with repo.transaction() as c:
        for version in range(1, 13):
            repo.insert(c, "record_history", "org", {"entity": "erp.receipt",
                        "record_id": "a", "record_version": version})
        count, rows = repo.record_history(c, "org", "erp.receipt", "a", 2, 1)
        assert count == 12 and [r["record_version"] for r in rows] == [11, 10]
        assert repo.record_history(c, "elsewhere", "erp.receipt", "a", 2, 1) == (0, [])


def test_pg_bounded_page_and_permission_revalidation(pg_store, tmp_path, monkeypatch):
    from test_platform_read_scaling import exercise_page
    co = purchasing.Company(tmp_path, store=pg_store)
    with co.client:
        exercise_page(co, monkeypatch)


def test_pg_purchase_stock_and_conflict(pg_store, tmp_path):
    company = purchasing.Company(tmp_path, store=pg_store)
    with company.client:
        company.prepare()
        purchasing.test_request_split_company_order_cancellation_and_reorder(company)
        purchasing.test_purchase_to_release_and_nonconformance(company)
        purchasing.test_split_sku_partial_receipts_reverse_original_allocations(company)
        purchasing.test_race_two_receipts_one_order_is_not_double_counted(company)


def test_pg_contract_and_order(pg_store, tmp_path):
    with crm.sales_company(tmp_path, pg_store) as company:
        crm.test_quote_accept_to_signed_order_and_release(company)
        crm.test_expiry_and_incompatible_tax_do_not_claim_a_win(company)


def test_pg_ledger_and_period(pg_store, tmp_path):
    import test_platform_finance as finance
    with finance.ledger_company(tmp_path, pg_store) as co:
        finance.exercise_ledger(co)


def test_pg_fulfillment(pg_store, tmp_path):
    import test_platform_fulfillment as fulfillment
    with fulfillment.fulfillment_company(tmp_path, pg_store) as co:
        fulfillment.exercise_fulfillment(co)
        fulfillment.exercise_release(co)


def test_pg_sales_subledger(pg_store, tmp_path):
    from test_platform_receivables import book, exercise_cycle
    with book(tmp_path, store=pg_store) as co:
        exercise_cycle(co)


def test_pg_bank_statement_evidence(pg_store, tmp_path):
    from test_platform_bank import exercise_bank, book
    with book(tmp_path, store=pg_store) as co:
        exercise_bank(co)


def test_pg_purchase_subledger(pg_store, tmp_path):
    import test_platform_payables as ap
    with ap.company(tmp_path, store=pg_store) as co:
        ap.exercise_payables(co)


def test_pg_concurrent_supplier_payments(pg_store, tmp_path):
    import test_platform_payables as ap
    with ap.company(tmp_path, store=pg_store) as co:
        ap.exercise_concurrency(co)


def test_pg_cost_trace(pg_store, tmp_path):
    import test_platform_lot_cost as lots
    with lots.fulfillment_company(tmp_path, store=pg_store) as co:
        lots.exercise_lot(co)


def test_pg_sales_costs(pg_store, tmp_path):
    import test_platform_sales_costs as costs
    with costs.cost_company(tmp_path, store=pg_store) as co:
        costs.exercise_closing(co)


def test_pg_external_ack(pg_store, tmp_path):
    import test_platform_external as external
    with external.receiver_company(tmp_path, pg_store) as co:
        external.exercise_receipts(co, tmp_path)


def test_pg_permission_filtered_export(pg_store, tmp_path):
    from test_platform_outputs import exercise_outputs
    co = purchasing.Company(tmp_path, store=pg_store)
    with co.client:
        exercise_outputs(co)


def test_pg_receiver_application_recovery(pg_store, tmp_path):
    from test_platform_application_results import receiver_company, exercise_result_recovery
    with receiver_company(tmp_path, pg_store) as co:
        exercise_result_recovery(co, tmp_path)


def test_pg_receiver_claim_recovery(pg_store, tmp_path):
    from test_receiver_recovery import receiver_company, exercise_claim_recovery
    with receiver_company(tmp_path, pg_store) as co:
        exercise_claim_recovery(co, tmp_path)


def test_pg_receiver_fairness_after_deletion(pg_store, tmp_path):
    from test_receiver_fairness import receiver_company, exercise_fair_dispatch
    with receiver_company(tmp_path, pg_store) as co:
        exercise_fair_dispatch(co, tmp_path)


def test_pg_receiver_partner_record(pg_store, tmp_path):
    from test_partner_record import receiver_company, exercise_record
    with receiver_company(tmp_path, pg_store) as co:
        exercise_record(co, tmp_path)


def test_pg_receiver_review(pg_store, tmp_path):
    from test_delivery_review import receiver_company, exercise_review
    with receiver_company(tmp_path, pg_store) as co:
        exercise_review(co, tmp_path)


def _model_account(pg_store, tmp_path):
    from hive.auth import Auth, SecretVault
    actor, _ = Auth(pg_store).register("owner@example.test", "long fixture password", "Owner")
    vault = SecretVault(tmp_path)
    grant = pg_store.create("grants", {"name": "Test", "tools": ["*"], "domains": [],
                            "daily_tokens": 1000000, "revoked": False}, actor)
    model = pg_store.create("providers", {"name": "Test", "model": "test",
                            "api_key": vault.seal(""), "base_url": "http://127.0.0.1:1",
                            "max_output_tokens": 1024}, actor)
    return pg_store, actor, vault, grant, model


async def test_pg_invoice_reconciliation(pg_store, tmp_path):
    from test_billing import exercise_billing
    await exercise_billing(_model_account(pg_store, tmp_path))


async def test_pg_whole_task_cost(pg_store, tmp_path):
    from test_billing_runs import exercise_full_cost
    await exercise_full_cost(_model_account(pg_store, tmp_path))


def test_pg_cost_correction_crosses_month(pg_store, tmp_path):
    from test_platform_period_reversals import exercise_month
    from test_platform_sales_costs import cost_company
    with cost_company(tmp_path, store=pg_store) as co:
        exercise_month(co)


def test_pg_customer_refund_registration(pg_store, tmp_path):
    from test_platform_refunds import book, exercise_refund
    with book(tmp_path, pg_store, extra_positions={"reviewer": ["finance_director"]}) as co:
        exercise_refund(co)


def test_pg_paid_return_to_refund_and_close(pg_store, tmp_path):
    from test_platform_return_credits import credit_company, close_credit_sale
    with credit_company(tmp_path, pg_store) as co:
        close_credit_sale(co)


def test_pg_staged_returns_over_multiple_collections(pg_store, tmp_path):
    from test_platform_return_credits import credit_company, exercise_staged_returns
    with credit_company(tmp_path, pg_store) as co:
        exercise_staged_returns(co)


def test_pg_advance_sale_credit_payment_and_close(pg_store, tmp_path):
    from test_platform_advances import credit_company, exercise_advance_return
    with credit_company(tmp_path, pg_store) as co:
        exercise_advance_return(co)


def test_pg_advance_correction_and_close(pg_store, tmp_path):
    from test_platform_advances import credit_company, exercise_correction
    with credit_company(tmp_path, pg_store) as co:
        exercise_correction(co)


def test_pg_advance_concurrent_refund_and_replay(pg_store, tmp_path):
    from test_platform_advances import credit_company, exercise_concurrency
    with credit_company(tmp_path, pg_store) as co:
        exercise_concurrency(co)




