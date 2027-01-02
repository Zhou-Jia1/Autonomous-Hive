"""Counter-examples keep the long-run auditor independent of probe success flags."""
from contextlib import closing
from datetime import datetime, timedelta
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys

import pytest

from scripts.audit_endurance import audit, correlate, power_windows, snapshot


@pytest.fixture(scope="module")
def business_run(tmp_path_factory):
    root = Path(__file__).resolve().parents[1]
    folder = tmp_path_factory.mktemp("independent-ledger") / "sample"
    env = {key: value for key, value in os.environ.items() if not key.startswith(("HIVE_", "PG"))}
    env["PYTHONPATH"] = str(root)
    result = subprocess.run([sys.executable, "-B", "-X", "utf8", "scripts/soak_business.py",
                             "--cycles", "2", "--output", str(folder)], cwd=root,
                            capture_output=True, env=env, timeout=210, encoding="utf8", errors="replace")
    assert result.returncode == 0, result.stderr[-1400:]
    return folder


@pytest.fixture
def probe(business_run, tmp_path):
    for name in ("progress.json", "cycles.jsonl", "samples.jsonl"):
        shutil.copyfile(business_run / name, tmp_path / name)
    (tmp_path / "state").mkdir()
    for name in ("state/hive.db", "peer.sqlite"):
        with snapshot(business_run / name) as origin, closing(sqlite3.connect(tmp_path / name)) as target:
            origin.backup(target)
    return tmp_path


def test_closed_business_probe_is_reconciled_read_only(business_run):
    report = audit(business_run)
    data = report["persistence"]
    assert report["timeline_complete"] and report["all_cycles_reconciled"] and report["continuous_pass"]
    assert all(data["checks"].values()) and data["receiver_key_source"] == "probe_and_database"
    assert data["posted_vouchers"] == 8 and data["confirmed"] == 4 and data["net_collected"] == "18.00"
    with snapshot(business_run / "peer.sqlite") as c:
        with pytest.raises(sqlite3.OperationalError):
            c.execute("DELETE FROM feedback")


@pytest.mark.parametrize("name,command,check", [
    ("peer.sqlite", "UPDATE feedback SET result=(SELECT result FROM feedback LIMIT 1)", "signed_peer_evidence"),
    ("peer.sqlite", "UPDATE document_index SET entry=(SELECT entry FROM document_index LIMIT 1)", "signed_peer_evidence"),
    ("state/hive.db", "UPDATE platform_receiver_results SET signature=(SELECT signature FROM platform_receiver_results LIMIT 1)",
        "signed_peer_evidence"),
    ("state/hive.db", "UPDATE platform_documents SET data=json_set(data,'$.ref','IN-2') WHERE collection='records.fin.bank_statement' AND json_extract(data,'$.ref')='IN-1'",
        "cash_source_chain"),
    ("state/hive.db", "UPDATE platform_documents SET data=json_set(data,'$.amount','2.99') WHERE collection='ar_refund_settlements'",
        "cash_source_chain"),
    ("state/hive.db", "UPDATE platform_documents SET data=json_set(data,'$.state','open') WHERE collection='records.fin.period'",
        "cash_source_chain"),
])
def test_evidence_substitution_with_identical_counts_is_rejected(probe, name, command, check):
    with closing(sqlite3.connect(probe / name)) as c, c:
        assert c.execute(command).rowcount > 0
    report = audit(probe)
    data = report["persistence"]
    assert data["posted_vouchers"] == 8 and data["confirmed"] == 4 and data["checks"]["integrity"]
    assert not data["checks"][check] and not report["all_cycles_reconciled"] and not report["continuous_pass"]


def test_pinned_fingerprint_and_timeline_are_independent(probe):
    path = probe / "progress.json"
    status = json.loads(path.read_text("utf8"))
    def update(**changes):
        path.write_text(json.dumps({**status, **changes}), encoding="utf8")
        return audit(probe)
    with pytest.raises(ValueError, match="finished"):
        update(state="running")
    report = update(receiver_fingerprint="0" * 64)
    assert not report["persistence"]["checks"]["signed_peer_evidence"]
    assert not report["continuous_pass"]
    gap = update(ended=(datetime.fromisoformat(status["ended"]) + timedelta(minutes=5)).isoformat())
    assert gap["all_cycles_reconciled"] and not gap["continuous_pass"]
    assert gap["sample_gaps_over_90s_or_clock_reversals"][-1]["terminal"]
    samples = probe / "samples.jsonl"
    text = samples.read_text("utf8").splitlines()
    samples.write_text("\n".join(x for x in text if json.loads(x)["verified"] != 1) + "\n", encoding="utf8")
    missing = update()
    assert not missing["timeline_complete"] and not missing["continuous_pass"]


def test_power_correlation_never_erases_a_gap_or_invents_an_end():
    def at(h): return "2026-12-13T" + str(h).zfill(2) + ":00:00+00:00"
    gaps = [{"from": at(1), "to": at(3)}, {"from": at(5), "to": at(6)}]
    windows = power_windows([{"id": 507, "at": at(4)}, {"id": 506, "at": at(2)},
                             {"id": 506, "at": at(5)}, {"id": 42, "at": at(3)}])
    assert correlate(gaps, windows) == 1
    assert [g["standby_overlap_s"] for g in gaps] == [3600, 0]

