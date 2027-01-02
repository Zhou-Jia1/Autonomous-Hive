"""Durable, replayable polling against the real platform on independent connections."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from threading import Barrier
import json
import sqlite3

import httpx
import pytest

from scripts.receive_business_events import run_once
from test_platform_application_results import LocalPartner
from test_platform_external import customer, receiver_company


def exercise_claim_recovery(co, tmp_path):
    path = tmp_path / "partner-claim.sqlite"
    customer(co, "领取1")
    customer(co, "领取2")
    with closing(sqlite3.connect(path)) as db:
        with pytest.raises(ConnectionError):
            run_once(LocalPartner(co, "/claim"), co.identifier, db, co.key, project=True, limit=1)
        assert db.execute("SELECT batch_size, project FROM claim_intents").fetchall() == [(1, 1)]
        assert db.execute("SELECT count(*) FROM inbox").fetchone()[0] == 0
    # A restarted process uses the recorded limit and projection policy of
    # the interrupted call. A fresh call can pick up new settings afterwards.
    with closing(sqlite3.connect(path)) as db:
        result = run_once(LocalPartner(co), co.identifier, db, co.key, limit=10)
        assert result == {"claimed": 1, "confirmed": 1, "results_confirmed": 1}
        assert db.execute("SELECT count(*) FROM claim_intents").fetchone()[0] == 0
        assert db.execute("SELECT count(*) FROM document_index").fetchone()[0] == 1
        assert run_once(LocalPartner(co), co.identifier, db, co.key) == {"claimed": 1, "confirmed": 1}
        assert db.execute("SELECT count(*) FROM inbox").fetchone()[0] == 2
        assert db.execute("SELECT count(*) FROM document_index").fetchone()[0] == 1
    rows = co.api("receiver", co.path)["items"]
    assert all(row["attempts"] == 1 and row["state"] == "confirmed" for row in rows)


def test_reopen_after_lost_claim_reply_reuses_prior_batch(tmp_path):
    with receiver_company(tmp_path) as co:
        exercise_claim_recovery(co, tmp_path)


def test_partial_or_corrupt_claim_never_persists_half_a_batch(tmp_path):
    class DamagedReply(LocalPartner):
        def post(self, url, **kwargs):
            result = super().post(url, **kwargs)
            if url.endswith("/claim"):
                data = result.json()
                assert len(data) == 2
                data[-1]["event"]["source_version"] += 1
                return httpx.Response(200, request=result.request, json=data)
            return result

    with receiver_company(tmp_path) as co, closing(sqlite3.connect(tmp_path / "peer.db")) as db:
        customer(co, "先到")
        customer(co, "后到")
        with pytest.raises(ValueError):
            run_once(DamagedReply(co), co.identifier, db, co.key, project=True)
        assert db.execute("SELECT count(*) FROM inbox").fetchone() == (0,)
        assert db.execute("SELECT count(*) FROM claim_intents").fetchone() == (1,)
        assert run_once(LocalPartner(co), co.identifier, db, co.key) == {
            "claimed": 2, "confirmed": 2, "results_confirmed": 2}
        assert all(row["attempts"] == 1 for row in co.api("receiver", co.path)["items"])


def test_two_pollers_replaying_same_intent_share_one_spool(tmp_path):
    gate = Barrier(2, timeout=15)
    intents = []

    class Simultaneous(LocalPartner):
        def post(self, url, **kwargs):
            if url.endswith("/claim"):
                intents.append(kwargs["headers"]["Idempotency-Key"])
                gate.wait()
            response = super().post(url, **kwargs)
            if url.endswith("/claim"):
                gate.wait()
            return response

    with receiver_company(tmp_path) as co:
        for i in range(3):
            customer(co, "并行客商" + str(i))
        def run(_):
            with closing(sqlite3.connect(tmp_path / "single-spool.sqlite", timeout=15)) as db:
                return run_once(Simultaneous(co), co.identifier, db, co.key, project=True)
        with ThreadPoolExecutor(2) as pool:
            results = list(pool.map(run, range(2)))
        assert len(set(intents)) == 1
        for counter in ("claimed", "confirmed", "results_confirmed"):
            assert sum(s[counter] for s in results) == 3
        with closing(sqlite3.connect(tmp_path / "single-spool.sqlite")) as db:
            assert db.execute("SELECT state,count(*) FROM feedback GROUP BY state").fetchall() == [("done", 3)]
            assert db.execute("SELECT count(*) FROM document_index").fetchone()[0] == 3
            assert len({json.loads(item[0])["result_id"] for item in db.execute("SELECT result FROM feedback")}) == 3
        assert co.api("receiver", co.path)["counts"] == {"confirmed": 3}


def test_cli_restart_and_two_processes_share_claim_after_server_commit(tmp_path):
    """Stop one disposable client while its committed HTTP response is in flight."""
    import asyncio
    import os
    from pathlib import Path
    import socket
    import subprocess
    import sys
    from threading import Event, Thread
    from time import monotonic, sleep

    import uvicorn

    with receiver_company(tmp_path) as co, socket.socket() as sock:
        for i in range(5):
            customer(co, "独立进程" + str(i))
        key, database = tmp_path / "key", tmp_path / "peer.db"
        key.write_bytes(co.key.private_bytes_raw())
        sock.bind(("127.0.0.1", 0))
        base = "http://127.0.0.1:" + str(sock.getsockname()[1])
        committed, release = Event(), Event()
        replayed = asyncio.Event()
        claims = []

        async def relay(scope, receive, send):
            if scope["type"] != "http" or not scope["path"].endswith("/claim"):
                return await co.client.app(scope, receive, send)
            async def hold(message):
                if message["type"] == "http.response.start" and message["status"] == 200:
                    claims.append(dict(scope["headers"])[b"idempotency-key"])
                    if len(claims) == 1:
                        committed.set()
                        assert await asyncio.to_thread(release.wait, 20)
                    elif len(claims) <= 3:
                        if len(claims) == 3:
                            replayed.set()
                        await asyncio.wait_for(replayed.wait(), 15)
                await send(message)
            await co.client.app(scope, receive, hold)

        server = uvicorn.Server(uvicorn.Config(relay, log_level="error", access_log=False, lifespan="off"))
        thread = Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
        jobs = []

        def poll(*args):
            cmd = [sys.executable, "-B", "-X", "utf8", str(Path(__file__).resolve().parents[1] /
                   "scripts/receive_business_events.py"), "--key", str(key), "--base", base, "--receiver",
                   co.identifier, "--database", str(database), "--apply-index", *args]
            env = {k:v for k,v in os.environ.items() if not k.startswith("HIVE_")}
            env["HIVE_RECEIVER_TOKEN"] = co.tokens["receiver"]
            job = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env,
                                   creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            jobs.append(job)
            return job

        def outcome(job):
            out, err = job.communicate(timeout=35)
            assert job.returncode == 0, err.decode("utf-8")
            return json.loads(out)

        thread.start()
        try:
            deadline = monotonic() + 10
            while not server.started and monotonic() < deadline:
                sleep(.02)
            assert server.started
            first = poll("--batch-size", "3")
            assert committed.wait(15) and first.poll() is None
            first.kill()
            first.communicate(timeout=5)
            release.set()
            with closing(sqlite3.connect(database)) as db:
                assert db.execute("SELECT count(*) FROM inbox").fetchone() == (0,)
                assert db.execute("SELECT batch_size FROM claim_intents").fetchall() == [(3,)]
            second, third = poll(), poll()
            a, b = outcome(second), outcome(third)
            assert len(claims) == 3 and len(set(claims)) == 1
            for k in ("claimed", "confirmed", "results_confirmed"):
                assert a[k] + b[k] == 3
            assert outcome(poll("--batch-size", "1", "--batches", "4")) == {
                "claimed":2, "confirmed":2, "results_confirmed":2, "polls":3, "last_poll_empty":True}
            with closing(sqlite3.connect(database)) as db:
                assert db.execute("PRAGMA integrity_check").fetchall() == [("ok",)]
                assert db.execute("SELECT count(*) FROM claim_intents").fetchone() == (0,)
                assert db.execute("SELECT count(DISTINCT receipt_id) FROM inbox").fetchone() == (5,)
                assert db.execute("SELECT state,count(*) FROM feedback GROUP BY state").fetchall() == [("done", 5)]
                assert db.execute("SELECT count(*) FROM document_index").fetchone() == (5,)
            status = co.api("receiver", co.path)
            assert status["counts"] == {"confirmed": 5}
            assert all(entry["attempts"] == 1 and entry["application"]["outcome"] == "applied"
                       for entry in status["items"])
        finally:
            release.set()
            for job in jobs:
                if job.poll() is None:
                    job.kill()
                job.communicate(timeout=5)
            server.should_exit = True
            thread.join(timeout=20)
            assert not thread.is_alive()


