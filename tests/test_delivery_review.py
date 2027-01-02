"""An application verdict is visible only while the underlying source is readable."""
from contextlib import closing
import sqlite3
from unittest.mock import patch

from scripts.partner_record import queue_in_transaction
from scripts.receive_business_events import run_once
from test_partner_record import original
from test_receiver_fairness import LocalPartner, opportunities, receiver_company


def exercise_review(co, tmp_path):
    client = LocalPartner(co)
    create, delete = opportunities(co)
    material = tmp_path / "packing-sheet.bin"
    material.write_bytes(b"local evidence")
    with closing(sqlite3.connect(":memory:")) as db:
        rows = [create(f"接收端第{i}条") for i in range(5)]
        assert run_once(client, co.identifier, db, co.key)["confirmed"] == 5
        with db:
            db.execute("BEGIN IMMEDIATE")
            for i, outcome in enumerate(("applied", "rejected", "applied", "applied")):
                record = original(db, "partner-id-" + str(i), material, i)
                queue_in_transaction(db, co.key, {**record, "outcome": outcome})
        assert run_once(client, co.identifier, db, co.key)["results_confirmed"] == 4
        # Hide an applied result by withdrawing one of the original drafts.
        delete(rows[0])
        assert run_once(client, co.identifier, db, co.key, project=True)["results_confirmed"] == 1
        create("尚未领取")
    path = co.path + "?review="
    assert "review_counts" not in co.api("receiver", co.path)
    co.api("receiver", path + "unknown", status=422)
    co.api("other", path + "partner", status=404)
    # Equal timestamps make a keyset seek depend on the event ID tie-breaker.
    with co.repo.transaction() as c:
        c.execute("UPDATE platform_dispatch SET updated_at=? WHERE tenant_id=?",
                  ("2026-12-12T10:00:00.000000+00:00", co.tenant))
    with patch("hive.platform_v1.delivery_review._PAGE", 2):
        all_rows = co.api("receiver", path + "all")
        assert all_rows["review_counts"] == {
            "all": 7, "indexed": 1, "partner": 2, "rejected": 1, "in_flight": 1, "awaiting": 1,
            "attention": 0, "superseded": 0, "restricted": 1, "cancelled": 0}
        assert all_rows["matched"] == len(all_rows["items"]) == 7
        assert "partner-id" not in str(all_rows)
        hidden, = co.api("receiver", path + "restricted")["items"]
        assert set(hidden) == {"state", "attempts", "created_at", "updated_at"}
        pending, = co.api("receiver", path + "awaiting")["items"]
        assert pending["resource_id"] == rows[4]["id"] and "application" not in pending
        assert co.api("receiver", path + "rejected")["items"][0]["resource_id"] == rows[1]["id"]
        one, two, empty = (co.api("receiver", path + f"partner&limit=1&offset={i}") for i in (0, 1, 2))
        assert all(page["matched"] == 2 and page["review"] == "partner" for page in (one, two, empty))
        assert empty["items"] == []
        visible = one["items"] + two["items"]
        assert [i["event_id"] for i in visible] == sorted(i["event_id"] for i in visible)
        assert {row["resource_id"] for row in visible} == {rows[2]["id"], rows[3]["id"]}
        assert all(r["application"]["effect"] == "partner_record" for r in visible)
        assert rows[0]["id"] not in str(visible)


def test_status_review_in_one_snapshot(tmp_path):
    with receiver_company(tmp_path) as co:
        exercise_review(co, tmp_path)

