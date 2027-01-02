"""Isolated scale, failure recovery and soak checks. Never takes a target or credentials."""
from __future__ import annotations

import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager, ExitStack
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import threading
import time

import psutil
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def clean():
    for name in list(os.environ):
        if name.startswith(("HIVE_", "PG")) or name.lower() in {"http_proxy", "https_proxy", "all_proxy"}:
            del os.environ[name]
    os.environ.update(NO_PROXY="127.0.0.1,localhost", PYTHONPATH=str(ROOT), PYTHONDONTWRITEBYTECODE="1")


@contextmanager
def database(run, postgres, report):
    if not postgres:
        yield None
        return
    import pgserver
    import psycopg
    from psycopg.conninfo import conninfo_to_dict

    data = run / "pgdata"
    server = pgserver.get_server(data, cleanup_mode="stop")
    try:
        uri = server.get_uri()
        info = conninfo_to_dict(uri)
        assert info["host"] == "127.0.0.1"
        with psycopg.connect(uri) as conn:
            assert Path(conn.execute("SHOW data_directory").fetchone()[0]).resolve() == data
            assert conn.execute("SHOW listen_addresses").fetchone()[0] == "127.0.0.1"
            report["postgres_version"] = conn.execute("SHOW server_version").fetchone()[0]
        yield uri
    finally:
        server.cleanup()
        with socket.socket() as sock:
            report["postgres_stopped"] = (not (data / "postmaster.pid").exists()
                and sock.connect_ex(("127.0.0.1", int(info["port"]))) != 0)
        assert report["postgres_stopped"]


@contextmanager
def local_model(report):
    calls = Counter()
    lock = threading.Lock()

    class Model(BaseHTTPRequestHandler):
        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            review = "Verify the candidate independently" in json.dumps(body["messages"])
            key = "verification" if review else "generation"
            with lock:
                calls[key] += 1
            reply = {"action": "complete", "summary": "本地模拟响应",
                     "output": {"passed": True, "issues": []} if review else {"answer": 42}}
            payload = json.dumps({"choices": [{"message": {"role": "assistant", "content": json.dumps(reply)},
                                               "finish_reason": "stop"}],
                                  "usage": {"prompt_tokens": 80, "completion_tokens": 20}}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def log_message(self, *args):
            pass

    with ThreadingHTTPServer(("127.0.0.1", 0), Model) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}/v1"
        finally:
            server.shutdown()
            thread.join()
            report["loopback_model_calls"] = dict(calls)


def check(response):
    response.raise_for_status()
    return response.json()


def until(fn, timeout=45):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        result = fn()
        if result:
            return result
        time.sleep(0.2)
    raise TimeoutError("Scale checkpoint timed out")


def start_worker(stack, run, number, uri):
    drain = run / f"drain-{number}"
    env = {**os.environ, "HIVE_DATABASE_URL": uri or ""}
    if env.get("HIVE_CLUSTER_ID"):
        env["HIVE_NODE_ID"] = f"worker-{number}"
        env.pop("HIVE_CLUSTER_BOOTSTRAP", None)
    log = stack.enter_context((run / f"worker-{number}.log").open("w", encoding="utf-8"))
    worker = subprocess.Popen([sys.executable, "-B", "-X", "utf8", "-m", "hive.cli", "worker",
                               "--data-dir", str(run / "state"), "--queues", "tasks",
                               "--drain-file", str(drain)], stdout=log, stderr=log, env=env, cwd=ROOT,
                               creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))

    def stop():
        drain.touch()
        try:
            code = worker.wait(timeout=40)
        except subprocess.TimeoutExpired:
            worker.terminate()
            worker.wait(timeout=10)
            raise
        if code:
            raise RuntimeError(f"Dedicated worker {number} returned {code}")
    stack.callback(stop)
    return worker, drain


def events(repo, count, report):
    from hive.platform_v1.delivery import EventDelivery

    start = time.monotonic()
    for offset in range(0, count, 100):
        with repo.transaction() as c:
            for i in range(offset, min(offset + 100, count)):
                repo.append_event(c, "local-" + str(i % 3), "fixture", "oa.notice.create", str(i),
                                  {"entity": "oa.notice", "record_id": str(i)}, event_id=str(i))
    written = time.monotonic()

    def consume(_):
        worker = EventDelivery(repo)
        total = 0
        while n := worker.pump():
            total += n
        return total

    with ThreadPoolExecutor(3) as pool:
        counts = list(pool.map(consume, range(3)))
    end = time.monotonic()
    with repo.read() as c:
        report["outbox_states"] = {r["state"]: r["n"] for r in c.execute(
            "SELECT state,count(*) AS n FROM platform_outbox GROUP BY state")}
        for table in ("platform_event_receipts", "platform_activity", "platform_events"):
            measured = c.execute("SELECT count(*) AS n FROM " + table).fetchone()["n"]
            assert measured == count, (table, measured, count)
        assert c.execute("SELECT sum(total) AS n FROM platform_event_totals").fetchone()["n"] == count
        assert c.execute("SELECT count(*) AS n FROM platform_outbox WHERE state<>'delivered'").fetchone()["n"] == 0
    assert sum(counts) == count
    report["events"] = {"total": count, "consumer_rows": counts, "write_seconds": round(written - start, 3),
                        "drain_seconds": round(end - written, 3), "receipts_and_totals_verified": True}


def exercise(run, uri, url, options, report):
    from hive.api import create_app

    if getattr(options, "cluster", False):
        os.environ.update(HIVE_CLUSTER_ID="isolated-probe", HIVE_NODE_ID="api", HIVE_CLUSTER_BOOTSTRAP="1")
    app = create_app(run / "state", run_workers=False, database_url=uri)
    os.environ.pop("HIVE_CLUSTER_BOOTSTRAP", None)
    store = app.state.store
    credentials = {"email": "soak@local.test", "password": "isolated-scale-credential"}
    with TestClient(app) as api, ExitStack() as stack:
        check(api.post("/api/auth/register", json=credentials))
        grant = check(api.post("/api/grants", json={"name": "local", "tools": ["files.read"]}))
        provider = check(api.post("/api/providers", json={"name": "local", "base_url": url, "model": "fixture"}))
        def create(i):
            return check(api.post("/api/tasks", json={"title": f"soak-{i}", "goal": "本机回执验证",
                "grant_id": grant["id"], "provider_id": provider["id"]}))
        def nodes():
            return check(api.get("/api/runtime/workers"))["items"]

        # Crash before executing any external effect. Preserve a real, live lease.
        orphan = create("crash")
        child = """import os, sys
from hive.auth import SecretVault
from hive.postgres import open_store
from hive.runtime import Runtime
root, owner, task = sys.argv[1:]
store = open_store(root, os.environ.get('HIVE_DATABASE_URL') or None)
node = Runtime(store, SecretVault(root), root)
node.claim(store.principal(owner), task)
os._exit(17)
"""
        crash = subprocess.run([sys.executable, "-B", "-X", "utf8", "-c", child, str(run / "state"),
                                orphan["owner_id"], orphan["id"]], env={**os.environ, "HIVE_DATABASE_URL": uri or "",
                                    **({"HIVE_NODE_ID": "lost-worker"} if os.environ.get("HIVE_CLUSTER_ID") else {})},
                               cwd=ROOT, timeout=45, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        assert crash.returncode == 17
        actor = store.principal(orphan["owner_id"])
        lost = store.get("tasks", orphan["id"], actor)
        assert lost["status"] == "running" and lost["lease_until"] > time.time()
        start = time.monotonic()
        first, stop_first = start_worker(stack, run, 1, uri)
        one = until(nodes)[0]["worker_id"]
        second, _ = start_worker(stack, run, 2, uri)
        two = until(lambda: next((m["worker_id"] for m in nodes() if m["worker_id"] != one), None))
        report["nodes"] = [1, 2]
        if os.environ.get("HIVE_CLUSTER_ID"):
            view = check(api.get("/api/runtime/cluster"))
            assert view["enabled"] and view["local_node"] == "api"
            assert {n["node_id"] for n in view["workers"]} == {"worker-1", "worker-2"}
            report["cluster"] = {"topology": "one_host_multiple_processes", "release_sha": view["release_sha"],
                                 "members": [n["node_id"] for n in view["members"]]}
        ack = check(api.post("/api/tasks/" + lost["id"] + "/handoff",
                             json={"worker_id": two, "version": lost["version"]}))
        assert ack["state"] == "requested"
        if not options.real_expiry:
            store.mutate("tasks", lost["id"], actor, lambda _: {"lease_until": time.time() - 1})
        report["natural_lease_expiration"] = options.real_expiry
        events(app.state.platform.repo, options.events, report)
        completed, peak, latency, batches = 0, 0, [], []
        initial = time.monotonic()
        while True:
            submitted = time.monotonic()
            jobs = [create(completed + i) for i in range(options.batch)]
            def finished():
                nonlocal peak
                workers = [psutil.Process(w.pid) for w in (first, second) if w.poll() is None]
                # Windows venv executables may be launchers with a child interpreter.
                # Short-lived tool subprocesses may exit between enumeration
                # and sampling. A missing worker itself remains a hard failure.
                rss = 0
                for worker in workers:
                    rss += worker.memory_info().rss
                    for child_process in worker.children(recursive=True):
                        try:
                            rss += child_process.memory_info().rss
                        except psutil.NoSuchProcess:
                            continue
                peak = max(peak, rss)
                started = time.monotonic()
                states = {r["id"]: r for r in check(api.get("/api/tasks"))}
                latency.append(time.monotonic() - started)
                if any(states[t["id"]]["status"] in {"blocked", "failed", "cancelled"} for t in jobs):
                    raise AssertionError("Unexpected terminal state")
                return all(states[t["id"]]["status"] == "completed" for t in jobs)
            until(finished, 150)
            for job in jobs:
                current = check(api.get("/api/tasks/" + job["id"]))
                assert current["tokens_reserved"] == 0 and current["tokens_used"] == 200
                assert current["verified_artifact"] and len(current["artifacts"]) == 1
            completed += len(jobs)
            batches.append(round(time.monotonic() - submitted, 3))
            if first.poll() is None:
                stop_first.touch()
                assert first.wait(timeout=40) == 0
                assert [item["worker_id"] for item in nodes()] == [two]
                report["nodes"].append(1)
            report.update(verified=completed, batches_seconds=batches, peak_worker_rss_mb=round(peak / 2**20, 2))
            (run / "progress.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
            if len(batches) >= 2 and time.monotonic() - initial >= options.seconds:
                break
        def recovered():
            doc = store.get("tasks", orphan["id"], actor)
            return doc if doc["status"] == "completed" else None
        done = until(recovered, timeout=225)
        assert done.get("handoff_state") == "accepted" and done["lease_epoch"] == lost["lease_epoch"] + 1
        assert done["tokens_used"] == 200 and not done["tokens_reserved"]
        assert done["verified_artifact"]
        report.update(orphan_recovered_once=True, elapsed_seconds=round(time.monotonic() - start, 3),
                      task_list_samples=len(latency), task_list_p95_ms=round(1000 * sorted(latency)[int(.95*len(latency))], 2))
        (run / "progress.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
    with TestClient(create_app(run / "state", run_workers=False, database_url=uri)) as reopened:
        check(reopened.post("/api/auth/login", json=credentials))
        assert not check(reopened.get("/api/runtime/workers"))["items"]
        assert check(reopened.get("/api/tasks/" + orphan["id"]))["verified_artifact"] == done["verified_artifact"]
        report["restart_verified"] = True


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--output", type=Path, required=True)
    p.add_argument("--postgres", action="store_true")
    p.add_argument("--cluster", action="store_true", help="Exercise PostgreSQL membership and storage witnesses")
    p.add_argument("--real-expiry", action="store_true")
    p.add_argument("--batch", type=int, default=4)
    p.add_argument("--seconds", type=int, default=0)
    p.add_argument("--events", type=int, default=1000)
    args = p.parse_args()
    if args.cluster and not args.postgres:
        p.error("--cluster requires --postgres")
    if not __debug__ or min(args.batch, args.events) <= 0 or args.seconds < 0:
        p.error("Use normal Python, positive sample counts and non-negative duration")
    clean()
    args.output.mkdir(parents=True, exist_ok=True)
    run = Path(tempfile.mkdtemp(dir=args.output.resolve(), prefix="probe-"))
    print(run, flush=True)
    report = {"ok": False, "backend": "postgres" if args.postgres else "sqlite"}
    try:
        with database(run, args.postgres, report) as uri, local_model(report) as url:
            exercise(run, uri, url, args, report)
        assert report["loopback_model_calls"] == {"generation": report["verified"] + 1,
                                                 "verification": report["verified"] + 1}
        report["ok"] = True
    finally:
        (run / "result.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
        print(report, flush=True)


if __name__ == "__main__":
    main()
