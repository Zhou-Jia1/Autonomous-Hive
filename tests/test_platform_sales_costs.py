"""Signed sales, original net purchase costs, return layers and ledger controls."""
from contextlib import contextmanager
from datetime import date

from hive.platform_v1.records import today
from test_platform_business_purchasing import GR
from test_platform_fulfillment import fulfillment_company, order, approved, SR
from test_platform_finance import ACCOUNTS, PERIODS, VOUCHERS, grant_systems, add_period
from test_platform_payables import AP, RULE, purchase_profile, invoice, doc, post
from test_platform_receivables import deliver, generated

COSTS = "/finance/sales-costs/"


@contextmanager
def cost_company(path, store=None):
    people = {"writer": ["gl_accountant"], "poster": ["gl_accountant"], "director": ["finance_director"],
              "ap": ["ap_accountant"], "auditor": ["finance_director"]}
    with fulfillment_company(path, store=store, extra_positions=people) as co:
        grant_systems(co, people, ["fin"])
        co.publish("fin.voucher", "generic_approval.fin.voucher", approver="auditor")
        co.month = add_period(co, date.fromisoformat(today()))
        co.cost_path = COSTS + co.month["code"]
        co.api("director", RULE, purchase_profile(co), method="PUT")
        co.expense = co.api("writer", ACCOUNTS, {"code": "6401", "name": "销售成本",
                            "type": "expense", "direction": "debit"}, status=201)["id"]
        co.loss = co.api("writer", ACCOUNTS, {"code": "6711", "name": "报废损失",
                         "type": "expense", "direction": "debit"}, status=201)["id"]
        yield co


def receipt(co, qty, price, ref, *, lot="MIX"):
    po = co.order([{"item": co.direct, "qty": qty, "price": price}])
    raw = co.patch("warehouse", GR, co.receive(po), lines=[{"item": co.direct, "qty": qty, "lot": lot}])
    co.action("warehouse", GR, raw, "post", confirm=True)
    return co.action("ap", AP, invoice(co, po, ref=ref), "match")


def returned(co, delivery, quantity="1", disposition="restock"):
    row = co.api("dispatch", SR, {"delivery": delivery["id"], "reason": "客户取消",
                 "lines": [{"item": co.direct, "qty": quantity, "lot": "MIX", "disposition": disposition}]},
                 status=201)
    return co.action("dispatch", SR, approved(co, SR, row, "dispatch"), "complete")


def direct_projection(co):
    from hive.auth import Auth
    from hive.platform_v1.cost_projection import project
    principal = Auth(co.repo.store).authenticate(co.tokens["director"])
    ctx = co.svc.identity.resolve(principal)
    with co.repo.read() as c:
        return project(co.svc.records.finance, c, ctx, co.month["code"])


def test_fifo_by_receipt_same_lot_and_reintake(tmp_path):
    with cost_company(tmp_path) as co:
        first = receipt(co, "3", "3.333", "XA")
        second = receipt(co, "4", "5", "XB")
        shipped = deliver(co, order(co, ("4", "6")))
        # The order is worth 24; no source has been posted yet.
        assert direct_projection(co)["summary"]["net_cost"] is None
        post(co, generated(co, AP, first))
        assert direct_projection(co)["summary"]["unvalued"] == 1
        post(co, generated(co, AP, second))
        assert direct_projection(co)["summary"]["net_cost"] == "15.00"
        returned(co, shipped)
        assert direct_projection(co)["summary"]["net_cost"] == "11.67"
        returned(co, shipped, disposition="scrap")
        costs = direct_projection(co)
        assert costs["summary"]["disposal_loss"] == "3.34"
        assert costs["summary"]["net_cost"] == "8.33"
        deliver(co, order(co, ("4", "6")))
        totals = direct_projection(co)["summary"]
        assert totals["net_cost"] == "26.66" and totals["returned_cost"] == "6.67"


def exercise_closing(co):
    from concurrent.futures import ThreadPoolExecutor
    path = co.cost_path
    co.api("ap", path, status=403)
    assert co.api("director", path)["summary"]["status"] == "disabled"
    mapping = {"cost": co.expense, "loss": co.loss}
    body = {"version": 0, "enabled": True, "accounts": mapping}
    co.api("director", path, {**body, "accounts": {"cost": co.expense, "loss": co.expense}}, method="PUT", status=422)
    saved = co.api("director", path, body, method="PUT", key="monthly-rule")
    assert saved["version"] == 1 and saved["enabled"]
    co.api("director", path, body, method="PUT", status=409)
    inv = receipt(co, "5", "2.5", "BATCH-1")
    source = deliver(co, order(co, ("2", "7")))
    initial = co.api("director", path)
    assert initial["summary"]["status"] == "unvalued"
    assert initial["items"][0]["amount"] is None
    co.api("director", path + "/prepare", {"preview": initial["preview"], "confirmed": True}, status=409)
    post(co, generated(co, AP, inv))
    first = co.api("director", path)
    assert first["summary"]["net_cost"] == "5.00" and first["summary"]["status"] == "ready"
    origins = path + "/sources/erp.delivery/" + source["id"] + "?preview=" + first["preview"]
    evidence, = co.api("director", origins)["items"]
    assert evidence["lot"] == "MIX" and evidence["cost"] == "5.00" and evidence["qty"] == "2"
    assert evidence["documents"][0]["invoice"]["id"] == inv["id"]
    assert evidence["documents"][0]["voucher"]["id"] == generated(co, AP, inv)["id"]
    co.api("ap", origins, status=403)
    stale = {"preview": first["preview"], "confirmed": True}
    deliver(co, order(co, ("1", "4")))
    co.api("director", origins, status=409)
    co.api("director", path + "/prepare", stale, status=409)
    fresh = {"preview": co.api("director", path)["preview"], "confirmed": True}
    with ThreadPoolExecutor(2) as pool:
        one, two = pool.map(lambda _: co.api("director", path + "/prepare", fresh, key="monthly-1"), range(2))
    assert one == two and one["state"] == "draft"
    co.api("director", path + "/prepare", fresh, status=409)
    assert co.action("director", AP, inv, "reverse", confirm=True, reason="重复录入", status=409)["error"]["code"] == "COST_APPLIED"
    draft = co.api("writer", VOUCHERS + "/" + one["voucher_id"])
    assert draft["source"] == "inventory" and draft["total_debit"] == "7.5"
    co.patch("writer", VOUCHERS, draft, type="transfer", status=409)
    returned(co, source)
    changed = co.api("director", path)
    assert changed["summary"]["status"] == "stale"
    assert co.action("writer", VOUCHERS, draft, "submit", status=409)["error"]["code"] == "COST_STALE"
    cancel = {"preview": changed["preview"], "confirmed": True, "reason": "计入新退货"}
    assert co.api("director", path + "/reverse", cancel)["state"] == "cancelled"

    def finalize(key):
        data = co.api("director", path)
        assert data["summary"]["status"] == "ready"
        result = co.api("director", path + "/prepare", {"preview": data["preview"], "confirmed": True}, key=key)
        return post(co, co.api("writer", VOUCHERS + "/" + result["voucher_id"]))

    posted = finalize("monthly-2")
    assert posted["state"] == "posted" and posted["total_debit"] == "5"
    co.action("director", VOUCHERS, posted, "reverse", confirm=True, reason="不能绕过成本结转", status=409)
    returned(co, source, disposition="scrap")
    close = co.action("director", PERIODS, co.month, "start_close")
    assert close["close_checks"]["costs"]["status"] == "stale"
    co.action("director", PERIODS, close, "close", confirm=True, status=409)
    co.month = co.action("director", PERIODS, close, "reopen", reason="补记报废", confirm=True)
    revision = co.api("director", path)
    correction = {"preview": revision["preview"], "confirmed": True, "reason": "计入报废"}
    assert co.api("director", path + "/reverse", correction)["state"] == "reversed"
    current = finalize("monthly-3")
    assert [l["account"] for l in current["lines"][:2]] == [co.expense, co.loss]
    closing = co.action("director", PERIODS, co.month, "start_close")
    summary = closing["close_checks"]["costs"]
    assert summary["net_cost"] == "2.50" and summary["disposal_loss"] == "2.50"
    assert summary["status"] == "posted" and not closing["close_checks"]["blocking"]
    assert co.action("director", PERIODS, closing, "close", confirm=True)["state"] == "closed"


def test_cost_voucher_preparation_and_corrections(tmp_path):
    with cost_company(tmp_path) as co:
        exercise_closing(co)


