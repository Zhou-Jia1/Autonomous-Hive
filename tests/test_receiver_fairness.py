"""Deleted drafts and delayed proofs must not hide other eligible business events."""
from contextlib import closing
from datetime import date
import json
import sqlite3
from unittest.mock import patch

import httpx
import pytest

from scripts.receive_business_events import accept, public_key, run_batches, run_once
from test_platform_application_results import LocalPartner
from test_platform_external import ROOT, customer, receiver_company


def opportunities(co):
    account = customer(co, "商机签收竞态")
    account = co.action("receiver", "/mdm/customers", account, "activate")
    co.identifier = co.api("receiver", ROOT, {"entity": "crm.opportunity",
        "label": "商机处理系统", "public_key": public_key(co.key)}, status=201)["id"]
    co.path = ROOT + "/" + co.identifier

    def create(name):
        return co.api("receiver", "/crm/opportunities", {"name": name, "customer": account["id"],
            "amount": "8.50", "expected_close": date.today().isoformat()}, status=201)

    def delete(row):
        co.api("receiver", f"/crm/opportunities/{row['id']}?version={row['version']}", method="DELETE")

    return create, delete


def exercise_fair_dispatch(co, tmp_path):
    create, delete = opportunities(co)
    with closing(sqlite3.connect(tmp_path / "fair.sqlite")) as db:
        first = create("已领取")
        original, = co.api("receiver", co.path + "/claim", {})
        ack = accept(db, co.identifier, original, co.key, project=True)
        delete(first)
        delete(create("失效草稿"))
        current = create("仍需接收")
        progress = run_batches(LocalPartner(co), co.identifier, db, co.key, limit=1, batches=8, project=True)
        assert progress == {"claimed": 3, "confirmed": 3, "results_confirmed": 3, "blocked_ack": 1,
                            "polls": 4, "last_poll_empty": True}
        assert json.loads(db.execute("SELECT ack FROM feedback WHERE state='held_ack'").fetchone()[0]) == ack
        visible = [json.loads(row[0]) for row in db.execute("SELECT entry FROM document_index")]
        assert len(visible) == 3 and sum(bool(row["deleted"]) for row in visible) == 2
        assert any(not item["deleted"] and item["resource_id"] == current["id"] for item in visible)
        assert run_once(LocalPartner(co), co.identifier, db, co.key, retry_blocked=True) == {
            "claimed": 0, "confirmed": 0, "blocked_ack": 1}
        masked = [row for row in co.api("receiver", co.path)["items"] if "event_id" not in row]
        assert len(masked) == 2 and all("resource_id" not in row and "application" not in row for row in masked)


def test_deleted_after_claim_and_before_claim_do_not_stop_progress(tmp_path):
    with receiver_company(tmp_path) as co:
        exercise_fair_dispatch(co, tmp_path)


def test_empty_scan_page_not_misreported_as_drained(tmp_path):
    with receiver_company(tmp_path) as co, closing(sqlite3.connect(":memory:")) as db:
        create, delete = opportunities(co)
        delete(create("跨页"))
        with patch("hive.platform_v1.external.CLAIM_SCAN_SIZE", 1), patch("hive.platform_v1.external.CLAIM_SCAN_PAGES", 1):
            progress = run_batches(LocalPartner(co), co.identifier, db, co.key, limit=1, batches=5)
        assert progress == {"claimed": 1, "confirmed": 1, "polls": 3, "last_poll_empty": True}
        assert co.api("receiver", co.path)["counts"] == {"blocked": 1, "confirmed": 1}


def test_held_results_are_rechecked_explicitly_without_resigning(tmp_path):
    class PauseOne(LocalPartner):
        denied, sends = None, 0

        def post(self, url, **kwargs):
            if url.endswith("/result"):
                self.denied = self.denied or url
                if self.denied == url:
                    self.sends += 1
                    return httpx.Response(404, json={"error": {"code": "DELIVERY_MISSING"}})
            return super().post(url, **kwargs)

    with receiver_company(tmp_path) as co, closing(sqlite3.connect(":memory:")) as db:
        peer = PauseOne(co)
        customer(co, "暂时不可见")
        customer(co, "另一条仍能交付")
        result = run_batches(peer, co.identifier, db, co.key, batches=4, project=True, limit=1)
        assert result == {"claimed": 2, "confirmed": 2, "blocked_result": 1, "results_confirmed": 1,
                          "polls": 3, "last_poll_empty": True}
        assert peer.sends == 1
        identity, proof = db.execute("SELECT id,result FROM feedback WHERE state='held_result'").fetchone()
        assert run_once(LocalPartner(co), co.identifier, db, co.key)["blocked_result"] == 1
        assert run_once(LocalPartner(co), co.identifier, db, co.key, retry_blocked=True) == {
            "claimed": 0, "confirmed": 0, "results_confirmed": 1}
        assert db.execute("SELECT state,result FROM feedback WHERE id=?", (identity,)).fetchone() == ("done", proof)


def test_global_permission_or_unknown_failures_stop_without_altering_queue(tmp_path):
    with receiver_company(tmp_path) as co, closing(sqlite3.connect(":memory:")) as db:
        customer(co, "等待全局恢复")
        message, = co.api("receiver", co.path + "/claim", {})
        accept(db, co.identifier, message, co.key)
        for status, code in ((403, "INVALID_SIGNATURE"), (404, "RECEIVER_MISSING"), (503, "TEMPORARY")):
            peer = LocalPartner(co)
            failure = httpx.Response(status, json={"error": {"code": code}}, request=httpx.Request("POST", "https://test"))
            with patch.object(peer, "post", return_value=failure), pytest.raises(httpx.HTTPStatusError):
                run_once(peer, co.identifier, db, co.key)
            assert db.execute("SELECT state FROM feedback").fetchall() == [("ack",)]
        assert run_once(LocalPartner(co), co.identifier, db, co.key) == {"claimed": 0, "confirmed": 1}


def test_interrupted_newer_proof_is_a_dependency_not_a_terminal_failure(tmp_path):
    class PendingNewer(LocalPartner):
        def post(self, url, **kwargs):
            if url.endswith("/result") and kwargs["json"]["outcome"] == "applied":
                return httpx.Response(404, json={"error": {"code": "DELIVERY_MISSING"}})
            return super().post(url, **kwargs)

    with receiver_company(tmp_path) as co, closing(sqlite3.connect(":memory:")) as db:
        first = customer(co, "版本一")
        old, = co.api("receiver", co.path + "/claim", {})
        co.patch("receiver", "/mdm/customers", first, name="版本二")
        assert run_once(PendingNewer(co), co.identifier, db, co.key, project=True)["blocked_result"] == 1
        accept(db, co.identifier, old, co.key, project=True)
        customer(co, "独立新事件")
        partial = run_once(LocalPartner(co), co.identifier, db, co.key, project=True)
        assert partial == {"claimed": 1, "confirmed": 2, "results_confirmed": 1,
                           "waiting_for_newer": 1, "blocked_result": 1}
        assert co.api("receiver", co.path + "?review=awaiting")["matched"] == 2
        done = run_once(LocalPartner(co), co.identifier, db, co.key, retry_blocked=True)
        assert done == {"claimed": 0, "confirmed": 0, "results_confirmed": 2}
        review = co.api("receiver", co.path + "?review=superseded")
        assert review["matched"] == 1 and review["review_counts"]["indexed"] == 2
        assert review["items"][0]["source_version"] == 1
        assert review["items"][0]["application"]["observed_version"] == 2


