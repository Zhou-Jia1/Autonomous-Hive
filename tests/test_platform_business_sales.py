"""CRM and sales through the real platform router, with no external signing or messaging."""
from datetime import date, timedelta
from contextlib import contextmanager

import pytest

from hive.platform_v1.records import today
from test_platform_business_purchasing import Company


OPP = "/crm/opportunities"
QUOTE = "/crm/quotes"
CONTRACT = "/crm/contracts"
ORDER = "/erp/sales-orders"


@pytest.fixture(scope="module")
def sales(tmp_path_factory):
    with sales_company(tmp_path_factory.mktemp("sales")) as co:
        yield co


@contextmanager
def sales_company(path, store=None):
    co = Company(path, store=store, extra_positions={"sales": ["sales_rep"], "chief": ["sales_director"]})
    with co.client:
        co.publish("crm.quote", "quote_discount", approver="chief")
        co.publish("crm.contract", "contract_review", approver="chief")
        customer = co.api("sales", "/mdm/customers", {"name": "客户一", "type": "enterprise"}, status=201)
        co.customer = co.action("sales", "/mdm/customers", customer, "activate")["id"]
        item = co.api("engineer", "/mdm/items", {"name": "商品", "type": "finished"}, status=201)
        co.item = co.action("engineer", "/mdm/items", item, "activate")["id"]
        wh = co.api("warehouse", "/mdm/warehouses", {"code": "W2", "name": "成品库", "type": "finished"}, status=201)
        co.wh = co.action("warehouse", "/mdm/warehouses", wh, "activate")["id"]
        yield co


def approved(co, path, row):
    co.action("sales", path, row, "submit")
    task, = co.api("chief", "/workflow/tasks")
    co.api("chief", f"/workflow/tasks/{task['id']}/decision",
           {"decision": "approve", "version": task["data_version"]})
    result = co.api("sales", path + "/" + row["id"])
    assert result["state"] == "approved"
    return result


def proposal(co, name, *, tax=13, until=None):
    opportunity = co.api("sales", OPP, {"name": name, "customer": co.customer, "amount": "85",
                                        "expected_close": today()}, status=201)
    for _ in range(2):
        opportunity = co.action("sales", OPP, opportunity, "advance")
    assert opportunity["state"] == "proposal"
    quote = co.api("sales", QUOTE, {"customer": co.customer, "opportunity": opportunity["id"],
                 "valid_until": until or today(), "tax_rate": tax, "lines": [
                     {"item": co.item, "qty": "3", "price": "20.01", "discount": "12.5"},
                     {"item": co.item, "qty": "1", "price": "10.1"}]}, status=201)
    return opportunity, approved(co, QUOTE, quote)


def test_quote_accept_to_signed_order_and_release(sales):
    co = sales
    opp, quote = proposal(co, "试单")
    assert (quote["subtotal"], quote["tax"], quote["total"]) == ("62.63", "8.14", "70.77")
    co.action("sales", QUOTE, quote, "send", status=422)
    sent = co.action("sales", QUOTE, quote, "send", reason="送达记录 A")
    co.action("buyer", QUOTE, sent, "accept", reason="越权", status=403)
    accepted = co.action("sales", QUOTE, sent, "accept", key="accepted", reason="客户确认 A")
    assert accepted == co.action("sales", QUOTE, sent, "accept", key="accepted", reason="客户确认 A")
    assert co.api("sales", OPP + "/" + opp["id"])["state"] == "won"
    contract = co.api("sales", CONTRACT + "/" + accepted["links"][0]["id"])
    assert contract["state"] == "draft" and contract["total"] == quote["total"]
    co.patch("sales", CONTRACT, contract, lines=[{"item": co.item, "qty": "4", "price": "20"}], status=409)
    reviewed = approved(co, CONTRACT, contract)
    signed = co.action("sales", CONTRACT, reviewed, "sign", reason="签署凭据 A")
    assert signed["signed_at"] == today()
    converted = co.action("sales", CONTRACT, signed, "to_order")
    assert converted["ordered_amount"] == "70.77"
    order = co.api("sales", ORDER + "/" + converted["links"][-1]["id"])
    assert order["total"] == "70.77" and order["state"] == "draft" and order["warehouse"] == co.wh
    co.action("sales", CONTRACT, converted, "to_order", status=422)
    co.action("sales", CONTRACT, converted, "terminate", reason="仍占用", confirm=True, status=409)
    co.action("sales", ORDER, order, "submit", status=409)
    assert co.api("sales", ORDER + "/" + order["id"])["state"] == "draft"
    co.api("sales", ORDER + "/" + order["id"] + "?version=1", method="DELETE", status=409)
    co.action("sales", ORDER, order, "cancel", confirm=True, reason="取消预定")
    released = co.api("sales", CONTRACT + "/" + converted["id"])
    assert released["ordered_amount"] == "0"
    assert co.action("sales", CONTRACT, released, "terminate", reason="客户终止", confirm=True)["state"] == "terminated"


def test_expiry_and_incompatible_tax_do_not_claim_a_win(sales):
    co = sales
    yesterday = (date.fromisoformat(today()) - timedelta(days=1)).isoformat()
    _, expired = proposal(co, "过期", until=yesterday)
    assert co.action("sales", QUOTE, expired, "send", reason="过期记录", status=409)["error"]["code"] == "QUOTE_EXPIRED"
    opp, quote = proposal(co, "税率差异", tax=9)
    sent = co.action("sales", QUOTE, quote, "send", reason="回执 B")
    assert co.action("sales", QUOTE, sent, "accept", reason="确认 B", status=409)["error"]["code"] == "CONTRACT_TAX_MISMATCH"
    assert co.api("sales", OPP + "/" + opp["id"])["state"] == "proposal"
    assert co.api("sales", QUOTE + "/" + sent["id"])["links"] == []
