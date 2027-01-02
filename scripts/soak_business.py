"""Sustained in-process HTTP business verification, in a new local ledger.

Run from a development checkout with test dependencies installed. This reuses
the same business fixtures, permissions and signed receipts as the integration
suite. No production URL, account, model, data directory or bank connection is
accepted. Never share or publish the generated test database.
"""
from __future__ import annotations

import argparse
from contextlib import closing
from datetime import UTC, datetime
from decimal import Decimal
import hashlib
import ipaddress
import json
import os
from pathlib import Path
import sqlite3
import sys
import time

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
import psutil

ROOT = Path(__file__).resolve().parents[1]


def stamp():
    return datetime.now(UTC).isoformat(timespec="seconds")


def guard_network(event, args):
    # Windows asyncio implements its own wakeup pipe via a loopback socketpair.
    if event not in {"socket.connect", "socket.getaddrinfo"}:
        return
    host = args[1][0] if event == "socket.connect" else args[0]
    if host and not ipaddress.ip_address(host).is_loopback:
        raise PermissionError("Only local event-loop connections are allowed")


def save(folder, report):
    temp = folder / "progress.tmp"
    temp.write_text(json.dumps(report, indent=2), encoding="utf-8")
    os.replace(temp, folder / "progress.json")


def record(folder, name, row):
    with (folder / name).open("a", encoding="utf-8") as log:
        log.write(json.dumps(row) + "\n")


def cash_cycle(co, seq):
    from test_platform_fulfillment import incoming, order, used
    from test_platform_return_credits import (
        BANK, INVOICE, PERIODS, RECEIPT, SR, TRIAL, VOUCHERS, collect, configure, deliver, doc,
        endpoint, generated, intake, invoice, post, preview, refund, settle, statement,
    )
    if seq == 1:
        configure(co)
        co.action("writer", VOUCHERS, co.voucher, "cancel", reason="本轮不使用手工凭证")
        so = co.sales_order
    else:
        co.month = co.action("director", PERIODS, co.month, "reopen", reason="验证下一轮收付", confirm=True)
        incoming(co, "LOT-" + str(seq), "2")
        so = order(co, ("2", "9"))
    delivery = deliver(co, so)
    issued = co.action("credit", INVOICE, invoice(co, so), "issue", confirm=True)
    post(co, generated(co, INVOICE, issued))
    receipt = collect(co, issued, "12", f"IN-{seq}")
    physical = intake(co, delivery)
    plan = preview(co, physical)
    assert plan["amount"] == "9.00" and plan["offset"] == "6.00" and plan["released"] == "3.00"
    credited = settle(co, physical, plan, key=f"credit-{seq}")
    assert credited == settle(co, physical, plan, key=f"credit-{seq}")
    assert used(co) == 0
    post(co, generated(co, SR, credited))
    current = doc(co, RECEIPT, receipt)
    refund(co, current, "3", f"OUT-{seq}")
    debit = statement(co, f"OUT-{seq}", "3")
    co.action("director", BANK, debit, "match", confirm=True)
    cash = co.api("director", endpoint(receipt))
    assert cash["refunded"] == "3.00" and cash["available"] == cash["held"] == "0.00"
    post(co, co.api("writer", VOUCHERS + "/" + cash["items"][0]["voucher_id"]))
    trial = co.api("poster", TRIAL)
    amounts = {row["account_id"]: Decimal(row["closing"]) for row in trial["rows"]}
    assert amounts[co.ar] == amounts[co.advance] == 0
    assert amounts[co.bank] == amounts[co.tax] + amounts[co.rev["id"]] == seq * 9
    started = time.perf_counter()
    stage = co.action("director", PERIODS, co.month, "start_close")
    checks = stage["close_checks"]
    assert not checks["blocking"] and checks["debit"] == checks["credit"]
    assert checks["posted_vouchers"] == seq * 4
    assert Decimal(checks["sales"]["return_credit"]) == seq * 9
    assert Decimal(checks["sales"]["refunds"]) == Decimal(checks["bank"]["verified_expense"]) == seq * 3
    assert Decimal(checks["bank"]["verified_income"]) == seq * 12
    co.month = co.action("director", PERIODS, stage, "close", confirm=True)
    assert co.month["state"] == "closed"
    return {"ledger_cents": seq * 900, "posted_vouchers": checks["posted_vouchers"],
            "close_ms": round(1000 * (time.perf_counter() - started), 2)}


def delivery_cycle(co, path, seq):
    from hive.platform_v1.delivery import EventDelivery
    from hive.platform_v1.external import ROOT as RECEIVERS
    from scripts.receive_business_events import public_key, run_once
    from scripts.verify_delivery_evidence import verify
    from test_platform_application_results import LocalPartner
    from test_platform_external import customer
    if seq == 1:
        co.key = Ed25519PrivateKey.generate()
        data = {"entity": "mdm.customer", "public_key": public_key(co.key), "label": "长时本地收件箱"}
        co.identifier = co.api("receiver", RECEIVERS, data, status=201)["id"]
        co.path = RECEIVERS + "/" + co.identifier
    row = customer(co, f"独立对象{seq}")
    co.patch("receiver", "/mdm/customers", row, name=f"对象已修订{seq}")
    with closing(sqlite3.connect(path, timeout=10)) as db:
        partner = LocalPartner(co)
        result = run_once(partner, co.identifier, db, co.key, project=True)
        assert result == {"claimed": 2, "confirmed": 2, "results_confirmed": 2}
        assert db.execute("SELECT count(*) FROM feedback WHERE state='done'").fetchone() == (seq * 2,)
        assert db.execute("SELECT count(*) FROM document_index WHERE version=2").fetchone() == (seq,)
        assert db.execute("PRAGMA quick_check").fetchall() == [("ok",)]
    status = co.api("receiver", co.path)
    assert status["counts"] == {"confirmed": 2 * seq}
    entries = [r for r in status["items"] if r["resource_id"] == row["id"]]
    assert len(entries) == 2
    fingerprint = hashlib.sha256(co.key.public_key().public_bytes_raw()).hexdigest()
    for entry in entries:
        assert entry["attempts"] == 1
        bundle = co.api("receiver", co.path + "/events/" + entry["event_id"] + "/evidence")
        assert verify(bundle, fingerprint, event_id=entry["event_id"])["application"]["outcome"] == "applied"
    delivery = EventDelivery(co.repo)
    while delivery.pump(250):
        pass
    with co.repo.read() as c:
        total = c.execute("SELECT COUNT(*) AS n FROM platform_events").fetchone()["n"]
        delivered = c.execute("SELECT COUNT(*) AS n FROM platform_outbox WHERE state='delivered'").fetchone()["n"]
        counters = c.execute("SELECT SUM(total) AS n FROM platform_event_totals").fetchone()["n"]
        assert total == delivered == counters and total > 0
    return {"events": total, "confirmed": 2 * seq, "indexed": seq}


def main():
    parser = argparse.ArgumentParser(description="本地销售收付、退货、凭证与签收连续回归")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--release", type=Path)
    parser.add_argument("--cycles", type=int, default=3)
    parser.add_argument("--interval", type=int, default=0, help="每轮开始时刻的最小间隔秒数")
    options = parser.parse_args()
    if not __debug__ or options.cycles < 1 or options.interval < 0:
        parser.error("轮数为正，间隔非负，需启用断言")
    for name in list(os.environ):
        if name.startswith(("HIVE_", "PG")):
            os.environ.pop(name)
    sys.addaudithook(guard_network)
    sys.path[:0] = [str(ROOT), str(ROOT / "tests")]
    location, release_hash = ROOT, None
    if options.release:
        from scripts.build_runtime_release import verify_release
        location = options.release.resolve(strict=True)
        verify_release(location)
        release_hash = hashlib.sha256((location / "release.json").read_bytes()).hexdigest()
        sys.path.insert(0, str(location))
    import hive
    from test_platform_return_credits import credit_company
    assert Path(hive.__file__).resolve() == location / "hive/__init__.py"
    folder = options.output.resolve()
    folder.mkdir(exist_ok=False, parents=True)
    proc = psutil.Process()
    start = time.monotonic()
    report = {"state":"running", "pid":os.getpid(), "started":stamp(), "cycles":options.cycles,
              "interval":options.interval, "source":str(location), "manifest_sha256":release_hash,
              "verified":0, "missed_intervals":0, "peak_rss_mb":0, "max_cycle_s":0,
              "harness_sha256":hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
              "scope":"test_asgi_sqlite_and_separate_receiver_spool", "external_connections_allowed":False}

    def update():
        rss = round(proc.memory_info().rss / 1048576, 2)
        report.update(updated=stamp(), peak_rss_mb=max(report["peak_rss_mb"], rss),
                      elapsed_s=round(time.monotonic() - start, 2))
        record(folder, "samples.jsonl", {"timestamp": report["updated"], "rss_mb":rss,
               "verified":report["verified"], "threads":proc.num_threads()})
        save(folder, report)

    update()
    try:
        with credit_company(folder / "state") as co:
            assert co.repo.store.db_path.resolve() == folder / "state/hive.db"
            due = time.monotonic()
            for seq in range(1, options.cycles + 1):
                while (remaining := due - time.monotonic()) > 0:
                    time.sleep(min(30, remaining))
                    if remaining > 30:
                        update()
                current = time.monotonic()
                lag = current - due
                if options.interval and lag > max(1, options.interval * .05):
                    report["missed_intervals"] += 1
                item = {"seq":seq, "started":stamp(), "lag_s":round(lag, 2)}
                item.update(cash_cycle(co, seq))
                item.update(delivery_cycle(co, folder / "peer.sqlite", seq))
                # Record only the public verification key's hash outside the
                # two databases. An offline audit can now detect key drift.
                fingerprint = hashlib.sha256(co.key.public_key().public_bytes_raw()).hexdigest()
                assert report.setdefault("receiver_fingerprint", fingerprint) == fingerprint
                with closing(sqlite3.connect(co.repo.store.db_path)) as db:
                    assert db.execute("PRAGMA quick_check").fetchall() == [("ok",)]
                    assert db.execute("PRAGMA foreign_key_check").fetchall() == []
                seconds = round(time.monotonic() - current, 3)
                item.update(ended=stamp(), seconds=seconds, db_bytes=co.repo.store.db_path.stat().st_size)
                record(folder, "cycles.jsonl", item)
                report.update(last=item, verified=seq, max_cycle_s=max(seconds, report["max_cycle_s"]))
                update()
                due = current + options.interval
            with closing(sqlite3.connect(co.repo.store.db_path)) as db:
                assert db.execute("PRAGMA integrity_check").fetchall() == [("ok",)]
        report.update(integrity="ok", state="degraded" if report["missed_intervals"] else "passed")
    except BaseException as error:
        report.update(state="failed", failure=type(error).__name__)
        raise
    finally:
        report["ended"] = stamp()
        update()
        print(json.dumps(report))


if __name__ == "__main__":
    main()


