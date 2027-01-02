"""Check delivery without any remote writes: partner uses a separate local SQLite database."""
import json
import os
from pathlib import Path
import socket
import sqlite3
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from threading import Thread
from time import monotonic, sleep

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
import pytest
import uvicorn

from hive.platform_v1.delivery import EventDelivery
from hive.platform_v1.external import ROOT, LEASE
from scripts.receive_business_events import accept, public_key, signed_ack
from test_platform_business_purchasing import Company
from test_platform_finance import grant_systems


@contextmanager
def receiver_company(path, store=None):
    co = Company(path, store=store, extra_positions={
        "receiver": ["sales_rep", "it_operator"], "other": ["sales_rep", "it_operator"]})
    with co.client:
        grant_systems(co, ["receiver", "other"], ["ext"])
        co.key = Ed25519PrivateKey.generate()
        data = {"entity": "mdm.customer", "public_key": public_key(co.key), "label": "客户资料接收测试"}
        co.api("buyer", ROOT, data, status=403)
        co.identifier = co.api("receiver", ROOT, data, status=201, key="customer")["id"]
        co.path = ROOT + "/" + co.identifier
        assert co.api("receiver", ROOT, data, status=201, key="customer")["id"] == co.identifier
        co.api("other", co.path, status=404)
        yield co


def customer(co, name, actor="receiver"):
    return co.api(actor, "/mdm/customers", {"name": name, "type": "enterprise"}, status=201)


def exercise_receipts(co, tmp_path):
    customer(co, "不可见", "other")
    assert co.api("receiver", co.path)["counts"] == {}
    with pytest.raises(RuntimeError), co.repo.transaction() as c:
        row = c.execute("SELECT * FROM platform_receivers WHERE id=?", (co.identifier,)).fetchone()
        co.repo.append_event(c, co.tenant, co.ids["receiver"], "mdm.customer.updated", "not-saved",
            {"entity": "mdm.customer", "record_id": "not-saved"}, source_version=2,
            company_id=row["company_id"], dept_id=row["dept_id"])
        raise RuntimeError("rollback")
    row = customer(co, "客户姓名不出站")
    EventDelivery(co.repo).pump(500)
    assert co.api("receiver", co.path)["counts"] == {"pending": 1}
    claim = co.path + "/claim"
    with ThreadPoolExecutor(2) as pool:
        batches = list(pool.map(lambda i: co.api("receiver", claim, {"limit": 1}, key=f"batch-{i}"), range(2)))
    assert sorted(map(len, batches)) == [0, 1]
    index = 0 if batches[0] else 1
    item, = batches[index]
    assert "客户姓名" not in str(item) and item["event"]["resource_id"] == row["id"]
    assert co.api("receiver", claim, {"limit": 1}, key=f"batch-{index}") == [item]
    co.api("receiver", claim, {"limit": 2}, key=f"batch-{index}", status=409)
    path = co.path + "/events/" + item["event"]["event_id"] + "/ack"
    co.api("receiver", path, signed_ack(Ed25519PrivateKey.generate(), item, "bad"), status=403)
    co.api("receiver", path, signed_ack(co.key, {**item, "digest": "0" * 64}, "bad"), status=409)
    db = sqlite3.connect(tmp_path / "receiver.sqlite")
    try:
        lost = accept(db, co.identifier, item, co.key)
        receivers = co.svc.receivers
        clock = receivers._clock
        receivers._clock = lambda c: clock(c) + LEASE + 2
        co.api("receiver", path, lost, status=409)
        replacement, = co.api("receiver", claim, {})
        assert replacement["challenge"] != item["challenge"]
        assert replacement["idempotency_key"] == item["idempotency_key"]
        co.api("receiver", path, lost, status=409)
        ack = accept(db, co.identifier, replacement, co.key)
        assert ack["receipt_id"] == lost["receipt_id"]
        assert db.execute("SELECT count(*) FROM inbox").fetchone()[0] == 1
        response = co.api("receiver", path, ack)
        assert response["state"] == "confirmed" and co.api("receiver", path, ack) == response
        assert co.api("receiver", co.path)["counts"] == {"confirmed": 1}
        co.api("receiver", path[:-3] + "redrive", {}, status=409)
        customer(co, "另一条")
        # Neither the original claim nor a concurrent empty claim may
        # accidentally lease a new event on a late HTTP retry.
        for old in ("batch-0", "batch-1"):
            assert co.api("receiver", claim, {"limit": 1}, key=old) == []
        new, = co.api("receiver", claim, {})
        path = co.path + "/events/" + new["event"]["event_id"] + "/"
        co.api("receiver", path + "ack", signed_ack(co.key, new, ack["receipt_id"]), status=409)
        retry = signed_ack(co.key, new, "retry-1", "retry")
        assert co.api("receiver", path + "ack", retry)["state"] == "retry"
        assert not co.api("receiver", claim, {})
        receivers._clock = lambda c: clock(c) + LEASE + 22
        retried, = co.api("receiver", claim, {})
        rejected = signed_ack(co.key, retried, "rejected-1", "rejected")
        assert co.api("receiver", path + "ack", rejected)["state"] == "dead"
        co.api("receiver", path + "redrive", {})
        pending, = co.api("receiver", claim, {})
        co.api("receiver", co.path + "/disable", {})
        co.api("receiver", path + "ack", signed_ack(co.key, pending, "too-late"), status=409)
        customer(co, "停用后新增")
        assert co.api("receiver", co.path)["counts"] == {"confirmed": 1, "cancelled": 1}
    finally:
        db.close()


def test_signed_delivery(tmp_path):
    with receiver_company(tmp_path) as co:
        exercise_receipts(co, tmp_path)


def test_revoke_business_read_after_claim(tmp_path):
    with receiver_company(tmp_path) as co:
        customer(co, "权限撤销")
        message, = co.api("receiver", co.path + "/claim", {})
        with co.repo.transaction() as c:
            position = co.repo.get(c, "org_positions", co.tenant, "receiver")
            co.repo.replace(c, "org_positions", co.tenant, "receiver", {**position, "roles": ["it_operator"]},
                            expected_version=position["data_version"])
        path = co.path + "/events/" + message["event"]["event_id"] + "/ack"
        co.api("receiver", path, signed_ack(co.key, message, "r-1"), status=403)
        co.api("receiver", co.path, status=403)
        assert not co.api("receiver", co.path + "/disable", {})["active"]


def test_process_boundary(tmp_path):
    with receiver_company(tmp_path) as co, socket.socket() as sock:
        customer(co, "收件箱独立进程")
        key = tmp_path / "private.key"
        key.write_bytes(co.key.private_bytes_raw())
        database = tmp_path / "inbox.sqlite"
        sock.bind(("127.0.0.1", 0))
        base = "http://127.0.0.1:" + str(sock.getsockname()[1])
        server = uvicorn.Server(uvicorn.Config(co.client.app, log_level="error", lifespan="off"))
        thread = Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
        thread.start()
        try:
            deadline = monotonic() + 10
            while not server.started and monotonic() < deadline:
                sleep(0.02)
            assert server.started
            for expected in [1, 0]:
                result = subprocess.run([sys.executable, "-B", "-X", "utf8",
                    str(Path(__file__).resolve().parents[1] / "scripts/receive_business_events.py"),
                    "--key", str(key), "--base", base, "--receiver", co.identifier, "--database", str(database)],
                    env={**os.environ, "HIVE_RECEIVER_TOKEN": co.tokens["receiver"]}, timeout=30,
                    check=True, capture_output=True)
                assert json.loads(result.stdout) == {"claimed": expected, "confirmed": expected}
            assert co.api("receiver", co.path)["counts"] == {"confirmed": 1}
        finally:
            server.should_exit = True
            thread.join(timeout=10)
            assert not thread.is_alive()

