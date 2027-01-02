"""Physical flow from real procurement receipts to order lots, dispatch and returns."""
from contextlib import contextmanager
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
from uuid import uuid4

from hive.platform_v1.api import PREFIX
from hive.platform_v1.records import today
from test_platform_business_purchasing import Company, GR
from test_platform_business_sales import ORDER

DN = "/erp/deliveries"
SR = "/erp/sales-returns"
CUST = "/mdm/customers"


@contextmanager
def fulfillment_company(path, store=None, *, extra_positions=None):
    co = Company(path, store=store, extra_positions={"sales": ["sales_rep"], "chief": ["sales_director", "return_checker"],
                 "dispatch": ["warehouse_manager", "dispatch_reader"], "credit": ["ar_accountant"],
                 **(extra_positions or {})})
    with co.client:
        with co.repo.transaction() as c:
            for key, perms in [("dispatch_reader", ["erp.sales_order:read", "erp.sales_return:read,create,update,submit,complete"]),
                               ("return_checker", ["erp.sales_return:read,approve,reject"])]:
                co.repo.insert(c, "iam_roles", co.tenant, {"name": key, "scope": "company", "systems": ["erp"],
                                                          "perms": perms}, document_id=key)
        co.prepare()
        co.publish("erp.sales_order", "sales_order_credit", approver="chief")
        co.publish("erp.sales_return", "generic_approval", approver="chief")
        customer = co.api("sales", CUST, {"name": "测试客户", "type": "enterprise"}, status=201)
        customer = co.patch("credit", CUST, customer, credit_limit="25")
        co.customer = co.action("sales", CUST, customer, "activate")["id"]
        yield co


def incoming(co, lot, qty):
    po = co.order([{"item": co.direct, "qty": qty, "price": "2"}])
    receipt = co.receive(po)
    receipt = co.patch("warehouse", GR, receipt, lines=[{"item": co.direct, "qty": qty, "lot": lot}])
    return co.action("warehouse", GR, receipt, "post", confirm=True)


def approved(co, path, row, actor):
    pending = co.action(actor, path, row, "submit")
    task, = co.api("chief", "/workflow/tasks")
    co.api("chief", f"/workflow/tasks/{task['id']}/decision", {"decision": "approve", "version": task["data_version"]})
    doc = co.api(actor, path + "/" + row["id"])
    assert doc["state"] == "approved"
    if pending.get("credit_hold"):
        assert doc["credit_approved_by"] == co.ids["chief"]
    return doc


def order(co, *lines):
    row = co.api("sales", ORDER, {"customer": co.customer, "warehouse": co.warehouse, "delivery_date": today(),
                 "lines": [{"item": co.direct, "qty": qty, "price": price} for qty, price in lines]}, status=201)
    return approved(co, ORDER, row, "sales")


def dispatch(co, so):
    result = co.action("dispatch", ORDER, so, "ship")
    return result, co.api("dispatch", DN + "/" + result["links"][-1]["id"])


def current(co, so):
    return co.api("sales", ORDER + "/" + so["id"])


def used(co):
    return Decimal(co.api("credit", CUST + "/" + co.customer)["credit_used"])


def exercise_fulfillment(co):
    receipt = incoming(co, "A", "4")
    incoming(co, "B", "1")
    so = order(co, ("3", "10.005"), ("3", "20.01"))
    assert so["shortage"] and used(co) == Decimal("90.05")
    assert [l["reserved_qty"] for l in so["lines"]] == ["3", "2"]
    assert co.stock("A")[0]["reserved"] == "4"
    co.action("warehouse", GR, receipt, "reverse", reason="已占用", confirm=True, status=409)
    co.action("sales", ORDER, so, "ship", status=403)
    co.api("outside", ORDER + "/" + so["id"], status=403)
    so, dn = dispatch(co, so)
    assert [l["lot"] for l in dn["lines"]] == ["A", "A", "B"]
    assert dn["customer"] == co.customer
    co.action("dispatch", ORDER, so, "ship", status=409)
    co.patch("dispatch", DN, dn, lines=[{**dn["lines"][0], "qty": "5"}], status=422)
    co.action("dispatch", DN, dn, "pick", status=422)
    part = co.patch("dispatch", DN, dn, carrier="self", lines=[{**dn["lines"][0], "qty": "1"}])
    picked = co.action("dispatch", DN, part, "pick")
    held = co.action("chief", ORDER, so, "hold", reason="复核")
    co.action("dispatch", DN, picked, "ship", confirm=True, status=409)
    co.action("chief", ORDER, held, "release_hold", confirm=True)
    url = PREFIX + DN + "/" + picked["id"] + "/actions/ship"
    def send(_):
        return co.client.post(url, json={"version": picked["version"], "confirm": True},
            headers={"Authorization": "Bearer " + co.tokens["dispatch"], "Idempotency-Key": uuid4().hex})
    with ThreadPoolExecutor(2) as pool:
        responses = sorted(pool.map(send, range(2)), key=lambda res: res.status_code)
    assert [r.status_code for r in responses] == [200, 409], [r.text for r in responses]
    shipped = responses[0].json()
    so = current(co, so)
    assert so["state"] == "partially_shipped" and so["shipped_amount"] == "10.01"
    co.action("chief", ORDER, so, "short_close", reason="先签收", confirm=True, status=409)
    held = co.action("chief", ORDER, so, "hold", reason="暂停")
    so = co.action("chief", ORDER, held, "release_hold", confirm=True)
    assert so["state"] == "partially_shipped"
    co.action("dispatch", DN, shipped, "deliver", status=422)
    co.action("dispatch", DN, shipped, "deliver", reason="签收凭据 1")
    incoming(co, "C", "1")
    so, dn = dispatch(co, so)
    assert not so["shortage"]
    dn = co.patch("dispatch", DN, dn, carrier="sf", tracking_no="TEST-001")
    shipped = co.action("dispatch", DN, co.action("dispatch", DN, dn, "pick"), "ship", confirm=True)
    co.action("dispatch", DN, shipped, "deliver", reason="签收凭据 2")
    so = current(co, so)
    assert so["state"] == "shipped" and so["shipped_amount"] == so["total"]
    assert all(not co.stock(lot) for lot in ("A", "B", "C"))
    assert co.action("chief", ORDER, so, "close")["state"] == "closed"
    def start_return(qty, lot, status=201):
        return co.api("dispatch", SR, {"delivery": dn["id"], "reason": "检验退货",
                      "lines": [{"item": co.direct, "qty": qty, "lot": lot}]}, status=status)
    start_return("5", "A", status=409)
    start_return("1", None, status=422)
    first = approved(co, SR, start_return("3", "A"), "dispatch")
    second = approved(co, SR, start_return("3", "A"), "dispatch")
    result = co.action("dispatch", SR, first, "complete", key="returned")
    assert result["credit_amount"] == "40.02"
    assert co.action("dispatch", SR, first, "complete", key="returned") == result
    co.action("dispatch", SR, second, "complete", status=409)
    assert co.stock("A")[0]["quarantine"] == "3"
    assert used(co) == Decimal("90.05")  # Physical receipt is not a refund.
    assert sum(m["reason"] == "销售退货" for m in co.moves("A")) == 1


def exercise_release(co):
    incoming(co, "D", "4")
    so = order(co, ("4", "9"))
    credit = used(co)
    so, dn = dispatch(co, so)
    co.action("sales", ORDER, so, "cancel", reason="仍有发货单", confirm=True, status=409)
    co.action("dispatch", DN, dn, "cancel", reason="未发运")
    co.action("sales", ORDER, current(co, so), "cancel", reason="撤销", confirm=True)
    assert used(co) == credit - 36
    assert co.stock("D")[0]["available"] == "4"
    so = order(co, ("8", "2"))
    so, dn = dispatch(co, so)
    dn = co.patch("dispatch", DN, dn, carrier="own", lines=[{**dn["lines"][0], "qty": "1"}])
    dn = co.action("dispatch", DN, co.action("dispatch", DN, dn, "pick"), "ship", confirm=True)
    co.action("dispatch", DN, dn, "deliver", reason="自提 1")
    closed = co.action("chief", ORDER, current(co, so), "short_close", reason="短交", confirm=True)
    assert closed["state"] == "closed" and used(co) == credit - 34
    assert co.stock("D")[0]["available"] == "3"


def test_sales_and_returns(tmp_path):
    with fulfillment_company(tmp_path) as co:
        exercise_fulfillment(co)
        exercise_release(co)

