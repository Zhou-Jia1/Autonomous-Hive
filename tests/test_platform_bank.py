"""Imported CSV evidence and receipt matching through real scoped HTTP routes."""
from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta

from hive.platform_v1.bank import MATCHES
from hive.platform_v1.records import today
from test_platform_finance import PERIODS
from test_platform_receivables import (
    INVOICE, RECEIPT, book, configure, deliver, doc, invoice, receipt,
)

BANK = "/fin/bank-statements"
BATCH = "/finance/bank-statements"
HEADER = "流水号,日期,方向,金额,对方户名,摘要\r\n"


def preview(co, csv, status=200):
    return co.api("director", BATCH + "/preview", {"csv": csv}, status=status)


def exercise_bank(co):
    configure(co)
    so = co.sales_order
    deliver(co, so)
    a = co.action("credit", INVOICE, invoice(co, so), "issue", confirm=True)
    deposit = receipt(co, so["customer"], "18", "REF-1", (a, "18"))
    day = today()
    csv = "\ufeff" + HEADER + f'REF-1,{day},收入,18.00,某公司,"批次一,合同款"\r\nOUT-1,{day},支出,9,乙公司,手续费\r\n'
    co.api("credit", BATCH + "/preview", {"csv": csv}, status=403)
    p = preview(co, csv)
    assert p["new"] == 2 and p["income"] == "18.00" and p["expense"] == "9.00" and not p["saved"]
    assert co.api("director", BANK)["total"] == 0
    body = {"csv": csv, "preview": p["preview"]}
    assert co.api("director", BATCH + "/import", {**body, "csv": csv.replace("18.00", "12.00")},
                  status=409)["error"]["code"] == "PREVIEW_OUTDATED"
    assert co.api("director", BANK)["total"] == 0
    with ThreadPoolExecutor(2) as pool:
        first, second = pool.map(lambda _: co.api("director", BATCH + "/import", body, key="batch"), range(2))
    assert first == second and first["saved"]
    co.api("director", BATCH + "/import", body, status=409)
    repeated = preview(co, csv)
    assert repeated["new"] == 0 and repeated["skipped"] == 2 and repeated["income"] == "0.00"
    co.api("director", BATCH + "/import", {**body, "preview": repeated["preview"]})
    assert preview(co, csv.replace("18.00", "12.00"), 409)["error"]["code"] == "STATEMENT_CONFLICT"
    rows = {row["ref"]: row for row in co.api("director", BANK)["items"]}
    assert len(rows) == 2
    entry = rows["REF-1"]
    # Neither a pending receipt nor an outgoing statement is proof of a matched deposit.
    co.action("credit", BANK, entry, "match", status=409)
    co.action("director", BANK, rows["OUT-1"], "match", status=409)
    confirmed = co.action("credit", RECEIPT, deposit, "confirm", confirm=True)
    with ThreadPoolExecutor(2) as pool:
        linked, repeated = pool.map(lambda _: co.action("credit", BANK, entry, "match", key="link"), range(2))
    assert linked == repeated and linked["matched_ref"] == confirmed["code"]
    assert linked["links"][0]["id"] == confirmed["id"]
    current = doc(co, RECEIPT, confirmed, "director")
    assert current["version"] == confirmed["version"] + 1 and current["state"] == "confirmed"
    error = co.action("director", RECEIPT, current, "reverse", status=409, reason="核对", confirm=True)
    assert error["error"]["code"] == "RECEIPT_RECONCILED"
    closing = co.action("director", PERIODS, co.month, "start_close")
    assert closing["close_checks"]["bank"] == {"matched": 1, "unmatched": 1, "income": "18.00",
        "expense": "9.00", "verified_income": "18.00", "receipts_without_statement": 0}
    assert "bank" not in doc(co, PERIODS, closing, "writer")["close_checks"]
    co.action("director", BANK, linked, "unmatch", reason="关账中", status=409)
    co.action("director", PERIODS, closing, "reopen", reason="继续处理", confirm=True)
    co.action("credit", BANK, linked, "unmatch", reason="非出纳", status=403)
    co.action("director", BANK, linked, "unmatch", status=422)
    unlinked = co.action("director", BANK, linked, "unmatch", reason="更正银行对账")
    assert unlinked["state"] == "unmatched" and not unlinked["links"]
    co.action("director", RECEIPT, doc(co, RECEIPT, confirmed, "director"), "reverse",
              reason="收款更正", confirm=True)
    co.action("director", BANK, unlinked, "match", status=409)
    with co.repo.read() as c:
        binding, = co.repo.list(c, MATCHES, co.tenant)
        assert not binding["active"] and binding["data_version"] == 2


def test_bank_import_match_and_reverse(tmp_path):
    with book(tmp_path) as co:
        exercise_bank(co)


def test_bank_rejects_bad_rows_and_cross_amount(tmp_path):
    with book(tmp_path) as co:
        day = today()
        later = (date.fromisoformat(day) + timedelta(days=1)).isoformat()
        first = HEADER + f"TX001,{day},in,10.00,,\n"
        for invalid in [f"TX002,{day},in,10.001,,", f"TX002,{day},in,0,,",
                        f"TX002,{later},in,2.50,,", f"TX002,{day},error,3,,", "TX002,missing"]:
            preview(co, first + invalid, 422)
        preview(co, first + f"tx001,{day},in,2,,", 409)
        assert co.api("director", BANK)["total"] == 0
        configure(co)
        entry = co.api("director", BANK, {"ref": "TX001", "date": day, "direction": "in", "amount": "10"}, status=201)
        deposit = receipt(co, co.sales_order["customer"], "9", "TX001")
        co.action("credit", RECEIPT, deposit, "confirm", confirm=True)
        co.action("director", BANK, entry, "match", status=409)
        assert doc(co, BANK, entry, "director")["state"] == "unmatched"

