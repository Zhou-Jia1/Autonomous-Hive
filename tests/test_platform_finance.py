"""Posting, protected reads and month-end reconciliation through the real platform routes."""
from calendar import monthrange
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import date, timedelta

from hive.platform_v1.finance import JOURNALS
from hive.platform_v1.records import today
from test_platform_business_purchasing import Company

ACCOUNTS = "/fin/accounts"
PERIODS = "/fin/periods"
VOUCHERS = "/fin/vouchers"
TRIAL = "/finance/trial-balance"
LEDGER = "/finance/ledger"


def grant_systems(co, names, systems):
    with co.repo.transaction() as c:
        for name in names:
            position = co.repo.get(c, "org_positions", co.tenant, name)
            dept = co.repo.get(c, "org_departments", co.tenant, position["dept_id"])
            co.repo.replace(c, "org_departments", co.tenant, dept["id"],
                            {**dept, "systems": sorted(set(dept["systems"]) | set(systems))},
                            expected_version=dept["data_version"])


def add_period(co, day):
    return co.api("director", PERIODS, {"code": day.isoformat()[:7], "start": day.replace(day=1).isoformat(),
                  "end": day.replace(day=monthrange(day.year, day.month)[1]).isoformat()}, status=201)


@contextmanager
def ledger_company(path, store=None):
    co = Company(path, store=store, extra_positions={"writer": ["gl_accountant"],
                 "director": ["finance_director"], "poster": ["gl_accountant"]})
    with co.client:
        grant_systems(co, ["writer", "director", "poster"], ["fin"])
        co.publish("fin.voucher", "generic_approval", approver="director")
        co.cash = co.api("writer", ACCOUNTS, {"code": "1001", "name": "现金", "type": "asset", "direction": "debit"}, status=201)
        co.rev = co.api("writer", ACCOUNTS, {"code": "6001", "name": "收入", "type": "revenue", "direction": "credit"}, status=201)
        co.day = date.fromisoformat(today())
        co.month = add_period(co, co.day)
        yield co


def draft(co, amount="10.05", credit=None, day=None, status=201, **kwargs):
    return co.api("writer", VOUCHERS, {"date": (day or co.day).isoformat(), "lines": [
        {"summary": "入账", "account": co.cash["id"], "debit": amount},
        {"summary": "收入", "account": co.rev["id"], "credit": credit or amount}], **kwargs}, status=status)


def approve(co, voucher):
    co.action("writer", VOUCHERS, voucher, "submit")
    task, = co.api("director", "/workflow/tasks")
    co.api("director", f"/workflow/tasks/{task['id']}/decision", {"decision": "approve", "version": task["data_version"]})
    result = co.api("writer", VOUCHERS + "/" + voucher["id"])
    assert result["state"] == "approved"
    return result


def exercise_ledger(co):
    assert draft(co, "0", status=422)["error"]["code"]
    unbalanced = draft(co, credit="1")
    co.action("writer", VOUCHERS, unbalanced, "submit", status=422)
    closing = co.action("director", PERIODS, co.month, "start_close")
    assert closing["close_checks"]["unposted_vouchers"] == 1
    co.action("director", PERIODS, closing, "close", confirm=True, status=409)
    draft(co, status=409)
    period = co.action("director", PERIODS, closing, "reopen", reason="完成凭证审核", confirm=True)
    co.action("writer", VOUCHERS, unbalanced, "cancel", reason="金额需更正")
    row = approve(co, draft(co))
    co.action("writer", VOUCHERS, row, "post", confirm=True, status=403)
    co.action("poster", VOUCHERS, row, "post", status=422)
    with ThreadPoolExecutor(2) as pool:
        first, second = pool.map(lambda _: co.action("poster", VOUCHERS, row, "post", confirm=True, key="posting"), range(2))
    assert first == second and first["state"] == "posted"
    co.patch("writer", VOUCHERS, first, date=today(), status=409)
    co.action("poster", VOUCHERS, row, "post", confirm=True, status=409)
    co.api("buyer", TRIAL, status=403)
    co.api("poster", TRIAL + "?company=other", status=403)
    trial = co.api("poster", TRIAL)
    assert trial["statements"] == {"assets": "10.05", "liabilities": "0.00", "equity": "10.05",
           "revenue": "10.05", "expense": "0.00", "profit": "10.05", "balanced": True}
    assert len(co.api("poster", LEDGER + "?account=" + co.cash["id"])) == 1
    co.api("writer", ACCOUNTS, {"code": "100101", "name": "零钞", "type": "asset", "direction": "debit"}, status=409)
    co.patch("writer", ACCOUNTS, co.cash, type="expense", status=409)
    co.action("poster", VOUCHERS, first, "reverse", confirm=True, status=422)
    reversed_v = co.action("poster", VOUCHERS, first, "reverse", confirm=True, reason="复核原单", key="reverse")
    assert reversed_v["state"] == "reversed"
    assert reversed_v == co.action("poster", VOUCHERS, first, "reverse", confirm=True, reason="复核原单", key="reverse")
    rev = co.api("poster", VOUCHERS + "/" + reversed_v["reversal_id"])
    assert rev["state"] == "posted" and rev["reversal_of"] == first["id"]
    assert rev["lines"][0]["credit"] == "10.05"
    co.action("poster", VOUCHERS, rev, "reverse", confirm=True, reason="禁止二次冲销", status=409)
    assert co.api("poster", TRIAL)["statements"]["assets"] == "0.00"
    assert len(co.api("poster", LEDGER + "?account=" + co.cash["id"])) == 2
    row = approve(co, draft(co, "0.01"))
    posted = co.action("poster", VOUCHERS, row, "post", confirm=True)
    closing = co.action("director", PERIODS, period, "start_close")
    closed = co.action("director", PERIODS, closing, "close", confirm=True)
    assert closed["close_checks"]["posted_vouchers"] == 3
    assert closed["close_checks"]["debit"] == "20.11"
    co.action("poster", VOUCHERS, posted, "reverse", confirm=True, reason="不得改已关账期间", status=409)
    draft(co, status=409)
    next_month = (co.day.replace(day=1) + timedelta(days=32)).replace(day=1)
    add_period(co, next_month)
    tb = co.api("poster", TRIAL + "?period=" + next_month.isoformat()[:7])
    assert tb["statements"]["assets"] == "0.01" and tb["statements"]["profit"] == "0.00"
    assert tb["rows"][0]["opening"] == tb["rows"][0]["closing"] == "0.01"
    with co.repo.transaction() as c:
        rule = co.repo.insert(c, "iam_field_rules", co.tenant, {
            "entity": "fin.voucher", "field": "debit", "role_id": "gl_accountant", "access": "mask"})
    co.api("writer", TRIAL, status=403)
    with co.repo.transaction() as c:
        co.repo.replace(c, "iam_field_rules", co.tenant, rule["id"], {**rule, "access": "read"},
                        expected_version=rule["data_version"])
        assert len(co.repo.list(c, JOURNALS, co.tenant)) == 3
        c.execute("DELETE FROM platform_documents WHERE tenant_id=? AND collection=? AND id=?",
                  (co.tenant, JOURNALS, posted["id"]))
    assert co.api("director", TRIAL, status=409)["error"]["code"] == "LEDGER_INCONSISTENT"


def test_finance_ledger(tmp_path):
    with ledger_company(tmp_path) as co:
        exercise_ledger(co)

def test_period_evidence_obeys_current_subledger_and_field_permissions(tmp_path):
    with ledger_company(tmp_path) as co:
        draft(co)
        period = co.action("director", PERIODS, co.month, "start_close", key="close-evidence")
        path = PERIODS + "/" + period["id"]
        assert "sales" in period["close_checks"]
        checks = co.api("writer", path)["close_checks"]
        assert checks["unposted_vouchers"] == 1 and "sales" not in checks
        assert "sales" not in co.api("writer", PERIODS)["items"][0]["close_checks"]
        with co.repo.transaction() as c:
            co.repo.insert(c, "iam_field_rules", co.tenant, {"role_id": "finance_director",
                "entity": "fin.receipt", "field": "amount", "access": "mask"})
        assert "sales" not in co.api("director", path)["close_checks"]
        replay = co.action("director", PERIODS, co.month, "start_close", key="close-evidence")
        assert "sales" not in replay["close_checks"]
        denied = co.action("director", PERIODS, period, "close", confirm=True, status=409)
        assert "sales" not in denied["error"]["details"]
        # The director inherits GL rights. A restriction on that role also
        # protects the snapshot for every inheriting role.
        with co.repo.transaction() as c:
            co.repo.insert(c, "iam_field_rules", co.tenant, {"role_id": "gl_accountant",
                "entity": "fin.voucher", "field": "debit", "access": "mask"})
        for name in ("writer", "director"):
            assert "close_checks" not in co.api(name, path)
        co.api("writer", TRIAL, status=403)


