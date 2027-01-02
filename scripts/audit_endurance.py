"""Read-only, independent checks for the isolated local runtime and business probes."""
from __future__ import annotations

import argparse
from collections import Counter
from contextlib import contextmanager, closing
from datetime import datetime
import json
from pathlib import Path
import sqlite3

if __package__:
    from .read_soak import summary
    from .soak_assurance import financial_chain, verified_deliveries
    from .soak_watch import sample_gap
else:
    from read_soak import summary
    from soak_assurance import financial_chain, verified_deliveries
    from soak_watch import sample_gap


def _time(iso):
    value = datetime.fromisoformat(iso)
    if value.tzinfo is None:
        raise ValueError("A UTC offset is required for time correlation")
    return value.timestamp()


def power_windows(entries):
    """Pair only complete standby/resume transitions, never infer an end."""
    windows = []
    start = None
    for item in sorted(entries, key=lambda row: _time(row["at"])):
        at = _time(item["at"])
        if item["id"] in (42, 506):
            if start is None:
                start = at
        elif item["id"] in (107, 507) and start is not None:
            if at > start:
                windows.append((start, at))
            start = None
    return windows


def correlate(gaps, windows):
    # Evidence of overlap is diagnostic only. No gap is removed or excused.
    for gap in gaps:
        start, end = _time(gap["from"]), _time(gap["to"])
        overlap = sum(max(0.0, min(end, b) - max(start, a)) for a, b in windows)
        gap["standby_overlap_s"] = round(overlap, 3)
    return sum(g["standby_overlap_s"] > 0 for g in gaps)


@contextmanager
def snapshot(database):
    with closing(sqlite3.connect(database.resolve(strict=True).as_uri() + "?mode=ro", uri=True)) as c:
        c.execute("PRAGMA query_only=ON")
        c.execute("BEGIN")
        yield c


def _integrity(c):
    return c.execute("PRAGMA integrity_check").fetchall() == [("ok",)] and not c.execute(
        "PRAGMA foreign_key_check").fetchone()


def _count(c, sql):
    return c.execute(sql).fetchone()[0]


def runtime_evidence(c):
    tasks = {key: json.loads(data) for key, data in c.execute(
        "SELECT id,data FROM documents WHERE kind='tasks'")}
    roots = {key: data for key, data in tasks.items() if data.get("title", "").startswith("soak-")}
    artifacts = {key: (task, json.loads(data)) for key, task, data in c.execute(
        "SELECT id,task_id,data FROM documents WHERE kind='artifacts'")}
    calls = Counter()
    expected = Counter()
    for (data,) in c.execute("SELECT data FROM documents WHERE kind='model_call_receipts'"):
        item = json.loads(data)
        calls[item.get("root_task"), item.get("stage"), item.get("source_task"),
              item.get("input_tokens", 0) + item.get("output_tokens", 0)] += 1
    settled = Counter()
    for (data,) in c.execute("SELECT data FROM documents WHERE kind='reservations'"):
        item = json.loads(data)
        settled[item["root_id"], item["status"], item.get("actual_tokens")] += 1

    def committed(key, root):
        owner, result = artifacts.get(root.get("verified_artifact"), (None, {}))
        reviewer, evidence = artifacts.get(result.get("verification_id"), (None, {}))
        expected[key, "work", key, 100] += 1
        expected[key, "review", reviewer, 100] += 1
        return (owner == key and result.get("status") == "verified" and reviewer in tasks and reviewer != key
                and root["status"] == tasks[reviewer]["status"] == "completed" and bool(evidence)
                and root["tokens_used"] == 200 and root["tokens_reserved"] == tasks[reviewer]["tokens_reserved"] == 0
                and settled[key, "settled", 100] == 2)

    n = len(roots)
    deliveries = [tuple(row) for row in c.execute("""
        SELECT e.event_id,o.state,a.record_id,(SELECT count(*) FROM platform_event_receipts r
            WHERE r.tenant_id=e.tenant_id AND r.event_id=e.event_id) AS receipts
        FROM platform_events e LEFT JOIN platform_outbox o
            ON o.tenant_id=e.tenant_id AND o.event_id=e.event_id
        LEFT JOIN platform_activity a ON a.tenant_id=e.tenant_id AND a.event_id=e.event_id
        WHERE e.tenant_id='soak'""")]
    confirmed = sum(committed(key, row) for key, row in roots.items())
    expected_ids = {str(i) for i in range(1, n + 1)}
    events_ok = (len(deliveries) == n and set(deliveries) == {(k, "delivered", k, 1) for k in expected_ids}
                 and _count(c, "SELECT count(*) FROM platform_event_receipts WHERE tenant_id='soak'") == n)
    # Historical releases predate the per-root model receipts. Report their
    # actual evidence level explicitly without waiving the strict current check.
    unbound = Counter({(None, stage, source, qty): count for (_, stage, source, qty), count in expected.items()})
    evidence = ("per_root" if calls and calls == expected else
                "per_task_only" if calls and calls == unbound else "absent" if not calls else "mismatch")
    checks = {"sequence": {row["title"] for row in roots.values()} == {"soak-" + k for k in expected_ids},
              "work_and_review": confirmed == n > 0 and len(tasks) == sum(settled.values()) == n * 2,
              "events_and_receipts": events_ok, "integrity": _integrity(c)}
    return {"root_tasks": n, "committed": confirmed, "consumer_receipts": sum(d[-1] for d in deliveries),
            "model_receipts": sum(calls.values()), "model_evidence": evidence, "checks": checks,
            "consistent": all(checks.values()), "fully_traced": all(checks.values()) and evidence == "per_root"}


def audit(folder, *, power=()):
    status = json.loads((folder / "progress.json").read_text("utf8"))
    if status["state"] == "running" or not status.get("ended"):
        raise ValueError("Use a finished probe directory for reconciliation")
    if "cycles" in status:
        report = business(folder, status)
    else:
        report = summary(folder)
        with snapshot(folder / "state/hive.db") as c:
            report["persistence"] = runtime_evidence(c)
        delta = report["persistence"]["committed"] - report["verified"]
        report["unobserved_commit_delta"] = delta
        report["continuous_pass"] &= report["persistence"]["fully_traced"] and delta == 0
    gaps = report["sample_gaps_over_90s_or_clock_reversals"]
    report.update(started=status["started"], ended=status["ended"], failure=status.get("failure"),
                  gap_count=len(gaps), standby_overlaps=correlate(gaps, power_windows(power)))
    return report


def business_evidence(c, peer, expected, outbox, fingerprint=None):
    from decimal import Decimal
    def rows(collection):
        return {key: json.loads(data) for key, data in c.execute(
            "SELECT id,data FROM platform_documents WHERE collection=?", (collection,))}
    def total(values, field):
        return sum(Decimal(row[field]) for row in values)
    journals = rows("gl_journals")
    vouchers = {k: v for k, v in rows("records.fin.voucher").items() if v["state"] == "posted"}
    invoices = rows("records.fin.ar_invoice")
    refunds = rows("ar_customer_refunds")
    credits = rows("ar_return_credits")
    def matches(k, entry):
        voucher = vouchers.get(k)
        return (voucher and k == entry["voucher_id"] and entry["lines"] == voucher["lines"]
                and voucher["approved_by"] != voucher["created_by"]
                and Decimal(entry["total_debit"]) == total(entry["lines"], "debit")
                == total(entry["lines"], "credit") == Decimal(entry["total_credit"]) > 0
                and all(entry[field] == voucher[field] for field in (
                    "source", "source_ref", "total_credit", "total_debit", "posted_by", "approved_by")))
    receipts = _count(c, "SELECT count(*) FROM platform_event_receipts")
    confirmed = _count(c, "SELECT count(*) FROM platform_dispatch WHERE state='confirmed' AND attempts=1")
    posted = _count(c, """SELECT count(*) FROM platform_receiver_results WHERE outcome='applied'
                          AND effect='metadata_index' AND observed_version IN (1,2)""")
    signed = _count(peer, "SELECT count(*) FROM feedback WHERE state='done' AND result IS NOT NULL")
    checks = {
        "cash_source_chain": financial_chain(rows, expected, vouchers),
        "signed_peer_evidence": verified_deliveries(c, peer, expected, fingerprint),
        "journals": len(journals) == len(vouchers) == 4 * expected and all(matches(k, r) for k, r in journals.items()),
        "balances": len(invoices) == len(refunds) == len(credits) == expected
            and all(Decimal(i["open_amount"]) == 0 and Decimal(i["paid_amount"]) == 9
                    and Decimal(i["total"]) == 18 and Decimal(i["credited_amount"]) == 9
                    for i in invoices.values())
            and all(Decimal(i["amount"]) == 3 and i["state"] == "matched" for i in refunds.values())
            and all(Decimal(i["amount"]) == 9 and Decimal(i["released"]) == 3
                    and Decimal(i["offset"]) == 6 for i in credits.values()),
        "outbox": _count(c, "SELECT count(*) FROM platform_events") == receipts == outbox
            == _count(c, "SELECT count(*) FROM platform_outbox WHERE state='delivered'")
            == _count(c, "SELECT sum(total) FROM platform_event_totals")
            == _count(c, """SELECT count(*) FROM platform_events e JOIN platform_outbox o
                         ON e.tenant_id=o.tenant_id AND e.event_id=o.event_id AND o.state='delivered'
                         WHERE 1=(SELECT count(*) FROM platform_event_receipts a
                                  WHERE a.tenant_id=e.tenant_id AND a.event_id=e.event_id)"""),
        "peer": signed == posted == confirmed == 2 * expected == _count(peer, "SELECT count(*) FROM inbox")
            and expected == _count(peer, "SELECT count(*) FROM document_index WHERE version=2"),
        "integrity": _integrity(c) and _integrity(peer),
    }
    return {"posted_vouchers": len(vouchers), "event_receipts": receipts, "confirmed": confirmed,
            "net_collected": str(total(invoices.values(), "paid_amount")), "checks": checks,
            "consistent": all(checks.values())}


def business(folder, status):
    def read(name):
        with (folder / name).open(encoding="utf8") as stream:
            yield from (json.loads(line) for line in stream)
    last, gaps = status["started"], []
    samples, prior, observed = 0, 0, set()
    monotone = True
    for row in read("samples.jsonl"):
        gap = sample_gap(last, row["timestamp"])
        if gap:
            gaps.append(gap)
        last = row["timestamp"]
        monotone &= prior <= row["verified"] <= status["verified"]
        prior = row["verified"]
        observed.add(prior)
        samples += 1
    # The final write may cross a one-second timestamp boundary after
    # recording ended. Do not hide a pause between the last cycle and exit.
    end = max((status["ended"], status.get("updated", status["ended"])), key=_time)
    tail = sample_gap(last, end)
    if tail:
        gaps.append({**tail, "terminal": True})
    cycles = list(read("cycles.jsonl"))
    if not cycles:
        raise ValueError("No committed business cycle to reconcile")
    correct = all((row["seq"], row["ledger_cents"], row["posted_vouchers"], row["confirmed"],
                   row["indexed"]) == (seq, 900 * seq, 4 * seq, 2 * seq, seq)
                  for seq, row in enumerate(cycles, 1))
    expected = len(cycles)
    timeline = (monotone and observed == set(range(expected + 1)) and prior == expected
                and cycles[-1] == status.get("last") and _time(status["ended"]) >= _time(cycles[-1]["ended"]))
    reference = _time(status["started"])
    for cycle in cycles:
        start, stop = _time(cycle["started"]), _time(cycle["ended"])
        timeline &= reference <= start <= stop
        reference = stop
    with snapshot(folder / "state/hive.db") as c, snapshot(folder / "peer.sqlite") as peer:
        data = business_evidence(c, peer, expected, cycles[-1]["events"], status.get("receiver_fingerprint"))
    data["receiver_key_source"] = "probe_and_database" if status.get("receiver_fingerprint") else "database_only"
    checked = (correct and status["cycles"] == status["verified"] == expected and data["consistent"])
    return {"probe_state": status["state"], "verified": status["verified"], "all_cycles_reconciled": checked,
            "timeline_complete": timeline,
            "samples": samples, "missed_intervals": status["missed_intervals"],
            "sample_gaps_over_90s_or_clock_reversals": gaps, "persistence": data,
            "continuous_pass": bool(checked and timeline and samples and not gaps and not status["missed_intervals"]
                                    and status["state"] == "passed" and status.get("integrity") == "ok")}


def main():
    parser = argparse.ArgumentParser(description="核对本机长稳测试记录和独立数据库，保留中断证据")
    parser.add_argument("folder", type=Path)
    parser.add_argument("--power", type=Path, help="可选的待机时间记录 JSON，只有 id 和 at 两个字段")
    args = parser.parse_args()
    power = json.loads(args.power.read_text("utf-8-sig")) if args.power else ()
    outcome = audit(args.folder, power=power)
    print(json.dumps(outcome, indent=2))
    if not outcome["continuous_pass"]:
        raise SystemExit(2)


if __name__ == "__main__":
    main()

