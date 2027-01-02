"""Exercise a partner transaction, its signed feedback, and separate offline evidence."""
from contextlib import closing
import hashlib
import json
from pathlib import Path
import sqlite3
import subprocess
import sys

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
import pytest

from scripts.partner_record import queue_in_transaction, read_record
from scripts.receive_business_events import run_once
from scripts.verify_delivery_evidence import verify_partner
from test_platform_application_results import LocalPartner
from test_platform_external import customer, receiver_company

ROOT = Path(__file__).resolve().parents[1]


def original(db, counter, file, seq=0):
    raw, receipt = db.execute("SELECT event,receipt_id FROM inbox ORDER BY rowid LIMIT 1 OFFSET ?", (seq,)).fetchone()
    event = json.loads(raw)
    return {"schema":"hive.partner.v1", "tenant_id":event["tenant_id"], "receiver_id":event["receiver_id"],
            "event_id":event["event_id"], "entity":event["entity"], "resource_id":event["resource_id"],
            "source_version":event["source_version"], "receipt_id":receipt, "reference":counter,
            "recorded_at":"2026-12-12T18:32:00+08:00", "outcome":"applied",
            "evidence_sha256":hashlib.sha256(file.read_bytes()).hexdigest()}


def exercise_record(co, tmp_path):
    material = tmp_path / "original.txt"
    material.write_bytes("接收单位留存的签收依据，禁止回传原文".encode())
    db_path = tmp_path / "peer.sqlite"
    assert customer(co, "只在原公司保存")["id"]
    client = LocalPartner(co)
    with closing(sqlite3.connect(db_path)) as db:
        assert run_once(client, co.identifier, db, co.key) == {"claimed":1, "confirmed":1}
        body = original(db, "partner-private-788", material)
        key = co.key
        db.execute("CREATE TABLE deliveries (reference TEXT PRIMARY KEY, state TEXT)")
        with pytest.raises(RuntimeError, match="事务"):
            queue_in_transaction(db, key, body)
        with pytest.raises(RuntimeError, match="rollback"), db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("INSERT INTO deliveries VALUES (?,?)", (body["reference"], "applied"))
            assert queue_in_transaction(db, key, body)["queued"]
            raise RuntimeError("rollback after staging before commit")
        assert not db.execute("SELECT * FROM deliveries").fetchall()
        assert db.execute("SELECT state,result FROM feedback").fetchall() == [("done",None)]
        before, = co.api("receiver", co.path)["items"]
        assert not before.get("application")
        with db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("INSERT INTO deliveries VALUES (?,?)", (body["reference"], "applied"))
            first = queue_in_transaction(db, key, body)
            assert first["queued"] and not first["confirmed"]
        with pytest.raises(ConnectionError):
            run_once(LocalPartner(co, "/result"), co.identifier, db, key)
        assert db.execute("SELECT state FROM feedback").fetchone() == ("result",)
    with closing(sqlite3.connect(db_path)) as db:
        assert run_once(client, co.identifier, db, key)["results_confirmed"] == 1
        assert db.execute("SELECT count(*) FROM deliveries").fetchone() == (1,)
        with db:
            db.execute("BEGIN IMMEDIATE")
            assert queue_in_transaction(db, key, body) == {
                "result_id": first["result_id"], "queued":False, "confirmed":True}
        for altered in [{**body, "outcome":"rejected"}, {**body, "receipt_id":"wrong"},
                        {**body, "source_version":2}, {**body, "tenant_id":"other"},
                        {**body, "recorded_at":"2026-12-12T13:00:00"}]:
            with pytest.raises(ValueError), db:
                db.execute("BEGIN IMMEDIATE")
                queue_in_transaction(db, key, altered)
        with pytest.raises(InvalidSignature), db:
            db.execute("BEGIN IMMEDIATE")
            queue_in_transaction(db, Ed25519PrivateKey.generate(), body)
        bundle = co.api("receiver", co.path + "/events/" + body["event_id"] + "/evidence")
        assert body["reference"] not in str(bundle) and "接收单位" not in str(bundle)
        fingerprint = co.api("receiver", co.path)["receiver"]["key_fingerprint"]
        local = tmp_path / "record.json"
        local.write_text(json.dumps(body), encoding="utf-8")
        checked = verify_partner(bundle, fingerprint, local, material)
        assert checked["application"]["result_id"] == first["result_id"] and checked["material_matched"]
        material.write_bytes(b"different file")
        with pytest.raises(ValueError):
            verify_partner(bundle, fingerprint, local, material)


def test_partner_effect_and_signed_feedback_commit_together(tmp_path):
    with receiver_company(tmp_path) as co:
        exercise_record(co, tmp_path)


def test_offline_cli_and_rejected_partner_action_do_not_claim_completion(tmp_path):
    with receiver_company(tmp_path) as co:
        material = tmp_path / "source.txt"
        material.write_bytes(b"partner rejection 19")
        db_path = tmp_path / "peer.sqlite"
        key_path, record_path = tmp_path / "receiver.key", tmp_path / "receipt.json"
        key_path.write_bytes(co.key.private_bytes_raw())
        customer(co, "对方退回")
        with closing(sqlite3.connect(db_path)) as db:
            run_once(LocalPartner(co), co.identifier, db, co.key)
            body = {**original(db, "partner-note-19", material), "outcome":"rejected"}
        record_path.write_text(json.dumps(body), encoding="utf-8-sig")
        cmd = [sys.executable, "-B", "-X", "utf8", str(ROOT / "scripts/partner_record.py"),
               "--database", str(db_path), "--key", str(key_path), "--record", str(record_path),
               "--material", str(material)]
        first = subprocess.run(cmd, timeout=20, capture_output=True, check=True)
        assert json.loads(first.stdout)["queued"] is True
        second = subprocess.run(cmd, timeout=20, capture_output=True, check=True)
        assert json.loads(second.stdout)["queued"] is False
        with closing(sqlite3.connect(db_path)) as db:
            run_once(LocalPartner(co), co.identifier, db, co.key)
        proof = co.api("receiver", co.path + "/events/" + body["event_id"] + "/evidence")
        item, = co.api("receiver", co.path)["items"]
        assert item["state"] == "confirmed" and item["application"]["outcome"] == "rejected"
        fingerprint = co.api("receiver", co.path)["receiver"]["key_fingerprint"]
        path = tmp_path / "bundle.json"
        path.write_text(json.dumps(proof), encoding="utf-8")
        verify = [*cmd[:4], str(ROOT / "scripts/verify_delivery_evidence.py"), str(path), "--fingerprint",
                  fingerprint, "--partner-record", str(record_path), "--material", str(material)]
        answer = subprocess.run(verify, timeout=20, capture_output=True, check=True)
        output = json.loads(answer.stdout)
        assert output["application"]["outcome"] == "rejected" and output["material_matched"]
        assert output["material_event_id"] == body["event_id"]
        path.write_text('{"algorithm":"bad",' + json.dumps(proof)[1:], encoding="utf-8")
        assert subprocess.run(verify, timeout=20, capture_output=True).returncode != 0
        path.write_text(json.dumps(proof), encoding="utf-8")
        material.write_text("modified", encoding="utf-8")
        assert subprocess.run(verify, timeout=20, capture_output=True).returncode != 0
        assert subprocess.run(cmd, timeout=20, capture_output=True).returncode != 0
        record_path.write_text('{"reference":"x","reference":"y"}', encoding="utf-8")
        with pytest.raises(ValueError, match="重复"):
            read_record(record_path)


def test_different_events_cannot_reuse_one_external_receipt_or_replace_an_index(tmp_path):
    with receiver_company(tmp_path) as co, closing(sqlite3.connect(tmp_path / "spool.sqlite")) as db:
        material = tmp_path / "original.txt"
        material.write_bytes(b"one signed parcel")
        for n in range(3):
            customer(co, "客户" + str(n))
        client = LocalPartner(co)
        run_once(client, co.identifier, db, co.key, limit=2)
        run_once(client, co.identifier, db, co.key, project=True)
        with db:
            db.execute("BEGIN IMMEDIATE")
            queue_in_transaction(db, co.key, original(db, "shared-ref", material))
        for index, label in ((1, "shared-ref"), (2, "new-ref")):
            with pytest.raises(ValueError), db:
                db.execute("BEGIN IMMEDIATE")
                queue_in_transaction(db, co.key, original(db, label, material, index))
        assert db.execute("SELECT count(*) FROM partner_effects").fetchone() == (1,)


def test_material_for_superseded_partner_receipt_is_bound_to_newer_effect(tmp_path):
    from scripts.receive_business_events import sha, signed_result
    with receiver_company(tmp_path) as co, closing(sqlite3.connect(":memory:")) as db:
        first = customer(co, "供应方V1")
        co.patch("receiver", "/mdm/customers", first, name="供应方V2")
        assert run_once(LocalPartner(co), co.identifier, db, co.key)["confirmed"] == 2
        material = tmp_path / "actual.pdf"
        material.write_bytes(b"superseding business proof")
        record = original(db, "partner-14", material, 1)
        record_path = tmp_path / "business.json"
        record_path.write_text(json.dumps(record), encoding="utf-8")
        with db:
            db.execute("BEGIN IMMEDIATE")
            queue_in_transaction(db, co.key, record)
        assert run_once(LocalPartner(co), co.identifier, db, co.key)["results_confirmed"] == 1
        raw, receipt = db.execute("SELECT event,receipt_id FROM inbox ORDER BY rowid LIMIT 1").fetchone()
        old = json.loads(raw)
        prior = co.path + "/events/" + old["event_id"]
        co.api("receiver", prior + "/result", signed_result(co.key, old, receipt, "superseded", 2,
               sha(record), effect="partner_record"))
        bundle = co.api("receiver", prior + "/evidence")
        fingerprint = co.api("receiver", co.path)["receiver"]["key_fingerprint"]
        result = verify_partner(bundle, fingerprint, record_path, material, event_id=old["event_id"])
        assert result["material_matched"] and result["material_event_id"] == record["event_id"]
        assert result["application"]["outcome"] == "superseded"
        assert result["superseded_by"]["application"]["outcome"] == "applied"
        record_path.write_text(json.dumps(original(db, "partner-14", material, 0)), encoding="utf-8")
        with pytest.raises(ValueError):
            verify_partner(bundle, fingerprint, record_path, material, event_id=old["event_id"])


