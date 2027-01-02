"""Receiver failure injection across two independent SQL stores and signed HTTP calls."""
import json
from contextlib import closing
import sqlite3

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
import pytest

from scripts.receive_business_events import accept, run_once, signed_ack, signed_result, sha
from scripts.verify_delivery_evidence import verify
from test_platform_external import customer, receiver_company


class LocalPartner:
    """Lose the HTTP response only after the real application has committed."""
    def __init__(self, co, fail_on=None):
        self.co, self.fail_on = co, fail_on
        self.headers = {"Authorization": "Bearer " + co.tokens["receiver"]}

    def get(self, url, **kwargs):
        return self.co.client.get(url, headers=self.headers, **kwargs)

    def post(self, url, headers=None, **kwargs):
        response = self.co.client.post(url, headers={**self.headers, **(headers or {})}, **kwargs)
        if self.fail_on and url.endswith(self.fail_on):
            assert response.is_success, response.text
            self.fail_on = None
            raise ConnectionError("response lost")
        return response


def exercise_result_recovery(co, tmp_path):
    customer(co, "同步测试不用发送名称")
    path = tmp_path / "peer-results.sqlite"
    for failure, state in [("/ack", "ack"), ("/result", "result")]:
        with closing(sqlite3.connect(path)) as db:
            with pytest.raises(ConnectionError):
                run_once(LocalPartner(co, failure), co.identifier, db, co.key, project=True)
            assert db.execute("SELECT state FROM feedback").fetchone()[0] == state
            assert db.execute("SELECT COUNT(*) FROM inbox").fetchone()[0] == 1
            assert db.execute("SELECT COUNT(*) FROM document_index").fetchone()[0] == int(state == "result")
    with closing(sqlite3.connect(path)) as db:
        replay = run_once(LocalPartner(co), co.identifier, db, co.key, project=True)
        assert replay == {"claimed": 0, "confirmed": 0, "results_confirmed": 1}
        assert db.execute("SELECT state FROM feedback").fetchone()[0] == "done"
        assert db.execute("SELECT COUNT(*) FROM document_index").fetchone()[0] == 1
        event, receipt = db.execute("SELECT event,receipt_id FROM inbox").fetchone()
        event = json.loads(event)
        body = json.loads(db.execute("SELECT result FROM feedback").fetchone()[0])
    row, = co.api("receiver", co.path)["items"]
    assert row["state"] == "confirmed" and row["application"]["effect"] == "metadata_index"
    assert row["application"]["outcome"] == "applied"
    base = co.path + "/events/" + event["event_id"]
    proof = co.api("receiver", base + "/evidence")
    assert proof["event"] == event and "同步测试" not in str(proof)
    assert json.loads(proof["acceptance"]["statement"])["receipt_id"] == receipt
    assert proof["application"]["signature"] == body["signature"]
    info = co.api("receiver", co.path)["receiver"]
    fingerprint = info["key_fingerprint"]
    assert verify(proof, fingerprint, event_id=event["event_id"])["application"]["outcome"] == "applied"
    with pytest.raises(ValueError):
        verify(proof, "0" * 64)
    with pytest.raises(ValueError):
        verify({**proof, "event": {**event, "source_version": 9}}, fingerprint)
    with pytest.raises(ValueError):
        verify(proof, fingerprint, event_id="other-event")
    assert co.api("receiver", base + "/result", body) == row["application"]
    co.api("other", base + "/evidence", status=404)
    co.api("receiver", base + "/result", {**body, "outcome": "rejected"}, status=403)
    fraud = signed_result(Ed25519PrivateKey.generate(), event, receipt, "applied", 1, body["effect_digest"])
    co.api("receiver", base + "/result", fraud, status=403)
    conflict = signed_result(co.key, event, receipt, "rejected", 1, sha("already settled"))
    co.api("receiver", base + "/result", conflict, status=409)
    co.api("receiver", co.path + "/disable", {})
    assert co.api("receiver", base + "/evidence") == proof
    co.api("receiver", base + "/result", body, status=409)


def test_lost_receipt_and_application_replies(tmp_path):
    with receiver_company(tmp_path) as co:
        exercise_result_recovery(co, tmp_path)


def test_stale_index_update_cannot_replace_a_newer_document(tmp_path):
    with receiver_company(tmp_path) as co, closing(sqlite3.connect(tmp_path / "partner.sqlite")) as db:
        first = customer(co, "更新前")
        old, = co.api("receiver", co.path + "/claim", {})
        co.patch("receiver", "/mdm/customers", first, name="更新后")
        assert run_once(LocalPartner(co), co.identifier, db, co.key, project=True)["results_confirmed"] == 1
        assert db.execute("SELECT version FROM document_index").fetchone() == (2,)
        accept(db, co.identifier, old, co.key, project=True)
        assert run_once(LocalPartner(co), co.identifier, db, co.key)["results_confirmed"] == 1
        assert db.execute("SELECT version FROM document_index").fetchall() == [(2,)]
        states = {r["source_version"]: r["application"]["outcome"] for r in co.api("receiver", co.path)["items"]}
        assert states == {1: "superseded", 2: "applied"}
        evidence = co.api("receiver", co.path + "/events/" + old["event"]["event_id"] + "/evidence")
        fingerprint = co.api("receiver", co.path)["receiver"]["key_fingerprint"]
        proof = verify(evidence, fingerprint, event_id=old["event"]["event_id"])
        assert proof["superseded_by"]["source_version"] == 2
        assert proof["superseded_by"]["application"]["outcome"] == "applied"
        with pytest.raises(ValueError):
            verify({k:v for k, v in evidence.items() if k != "superseded_by"}, fingerprint)
        with pytest.raises(ValueError):
            verify({**evidence, "superseded_by": evidence}, fingerprint)
        with pytest.raises(ValueError):
            verify({**evidence, "superseded_by": {**evidence["superseded_by"], "application": None}}, fingerprint)
        different = customer(co, "另一份记录")
        co.patch("receiver", "/mdm/customers", different, name="同一接收方的另一个对象")
        run_once(LocalPartner(co), co.identifier, db, co.key, project=True)
        other = next(r for r in co.api("receiver", co.path)["items"]
                     if r["source_version"] == 2 and r["event_id"] != proof["superseded_by"]["event_id"])
        successor = co.api("receiver", co.path + "/events/" + other["event_id"] + "/evidence")
        with pytest.raises(ValueError):
            verify({**evidence, "superseded_by": successor}, fingerprint)


def test_partner_outcome_requires_the_matching_durable_receipt(tmp_path):
    with receiver_company(tmp_path) as co:
        customer(co, "独立接收方")
        item, = co.api("receiver", co.path + "/claim", {})
        event = item["event"]
        base = co.path + "/events/" + event["event_id"]
        result = signed_result(co.key, event, "confirmed-1", "applied", 1,
                               sha({"partner_row": "test-01"}), effect="partner_record")
        co.api("receiver", base + "/result", result, status=409)
        co.api("receiver", base + "/evidence", status=409)
        co.api("receiver", base + "/ack", signed_ack(co.key, item, "confirmed-1"))
        assert co.api("receiver", base + "/evidence")["application"] is None
        for receipt, status, version in [("unrelated", "applied", 1), ("confirmed-1", "applied", 2),
                                         ("confirmed-1", "superseded", 9), ("confirmed-1", "applied", 1)]:
            invalid = signed_result(co.key, event, receipt, status, version, sha("wrong"))
            co.api("receiver", base + "/result", invalid, status=409)
        saved = co.api("receiver", base + "/result", result)
        assert saved["effect"] == "partner_record" and saved["outcome"] == "applied"
        assert co.api("receiver", base + "/result", result) == saved
        with co.repo.transaction() as c:
            c.execute("UPDATE platform_receiver_results SET outcome='rejected' WHERE event_id=?", (event["event_id"],))
        co.api("receiver", base + "/evidence", status=409)

