"""Test the optional, permission-scoped browser transport using real service routes."""
from contextlib import contextmanager
from datetime import date

from hive.platform_v1.api import PREFIX
from hive.platform_v1.records import today
from test_platform_finance import ACCOUNTS, VOUCHERS, add_period, grant_systems, draft
from test_platform_fulfillment import DN, ORDER, fulfillment_company, incoming, order


@contextmanager
def business_company(root, store=None, *, extra_positions=None, approver="director"):
    with fulfillment_company(root, store=store, extra_positions={
        "writer": ["gl_accountant"], "director": ["finance_director"], "poster": ["gl_accountant"],
        "receiver": ["sales_rep", "it_operator"],
        **(extra_positions or {}),
    }) as co:
        grant_systems(co, ["director", "poster", "writer", *(extra_positions or {})], ["fin"])
        grant_systems(co, ["receiver"], ["ext"])
        co.approver = approver
        co.publish("fin.voucher", "generic_approval.fin.voucher", approver=approver)
        co.cash = co.api("writer", ACCOUNTS, {"code": "1001", "name": "现金", "type": "asset", "direction": "debit"}, status=201)
        co.rev = co.api("writer", ACCOUNTS, {"code": "6001", "name": "收入", "type": "revenue", "direction": "credit"}, status=201)
        co.day = date.fromisoformat(today())
        co.month = add_period(co, co.day)
        co.voucher = draft(co)
        incoming(co, "WH-A", "3")
        co.sales_order = order(co, ("2", "9"))
        yield co


def view(co, name, path, status=200):
    res = co.client.get(PREFIX + path, headers={
        "Authorization": "Bearer " + co.tokens[name], "X-Platform-View": "workspace"})
    assert res.status_code == status, res.text
    return res.json()


def test_workspace_actions_are_projected_and_rechecked(tmp_path):
    with business_company(tmp_path) as co:
        path = VOUCHERS + "/" + co.voucher["id"]
        assert "_actions" not in co.api("writer", path)
        assert view(co, "writer", VOUCHERS + "?state=posted")["state_counts"] == {"draft": 1}
        assert not view(co, "writer", VOUCHERS + "?state=posted")["items"]
        assert view(co, "writer", VOUCHERS + "?search=no-such-record")["state_counts"] == {}
        row = view(co, "writer", path)
        assert row["_title"] == row["code"] and "lines" in row["_editable"]
        assert row["_titles"]["fin.account:" + co.cash["id"]]
        co.action("writer", VOUCHERS, row, "submit")
        # The sales-return default and finance-specific definition coexist.
        task, = co.api("director", "/inbox")["tasks"]
        assert task["entity"] == "fin.voucher"
        co.api("director", f"/workflow/tasks/{task['id']}/decision", {"decision": "approve", "version": task["data_version"]})
        maker = view(co, "writer", path)
        actions = {x["action"]: x for x in maker["_actions"]}
        assert not actions["post"]["allowed"] and not maker["_editable"]
        co.action("writer", VOUCHERS, maker, "post", status=403, confirm=True)
        poster = view(co, "poster", path)
        act = next(x for x in poster["_actions"] if x["action"] == "post")
        assert act["sensitive"] and act["allowed"]
        co.action("poster", VOUCHERS, poster, "post", confirm=True)
        assert view(co, "poster", VOUCHERS)["state_counts"] == {"posted": 1}
        view(co, "outside", path, 403)
        so = view(co, "dispatch", ORDER + "/" + co.sales_order["id"])
        assert next(x for x in so["_actions"] if x["action"] == "ship")["allowed"]
        assert "invoice" not in {x["action"] for x in so["_actions"]}  # not shipped yet
        derived = co.action("dispatch", ORDER, so, "ship")
        dn = view(co, "dispatch", DN + "/" + derived["links"][-1]["id"])
        assert not dn["_can"]["delete"] and "carrier" in dn["_editable"]
        assert dn["_titles"]["mdm.item:" + co.direct]
        assert view(co, "dispatch", DN)["items"][0]["_title"] == dn["code"]
        edited = co.patch("dispatch", DN, dn, carrier="self")
        picked = co.action("dispatch", DN, edited, "pick")
        shipped = co.action("dispatch", DN, picked, "ship", confirm=True)
        proof = view(co, "dispatch", DN + "/" + shipped["id"])
        assert next(x for x in proof["_actions"] if x["action"] == "deliver")["reason"]
        after = view(co, "dispatch", ORDER + "/" + so["id"])
        assert not next(x for x in after["_actions"] if x["action"] == "invoice")["allowed"]

