"""Live TCP load against an ephemeral loopback listener, never an existing deployment."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import socket
import sys
import tempfile
import threading
import time

import httpx
import uvicorn

from soak_runtime import local_only
from verify_scale import clean, until

ENTRIES = {
    "/console/": "console/index.html", "/legacy/": "web/index.html",
    "/assistant/": "web/assistant.html", "/work-screen/": "web/work-screen.html",
    "/security/": "web/security.html", "/platform/": "web/platform.html",
    "/report/": "web/report.html", "/coding/": "web/coding.html", "/enterprise": "web/enterprise.html",
}


@contextmanager
def server(app):
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        host, port = sock.getsockname()
        runner = uvicorn.Server(uvicorn.Config(app, host=host, port=port, access_log=False, log_level="error"))
        thread = threading.Thread(target=runner.run, kwargs={"sockets": [sock]}, daemon=True)
        thread.start()
        try:
            until(lambda: runner.started)
            yield f"http://{host}:{port}"
        finally:
            runner.should_exit = True
            thread.join(timeout=45)
            assert not thread.is_alive()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--release", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--concurrency", type=int, default=12)
    parser.add_argument("--rounds", type=int, default=6)
    opts = parser.parse_args()
    if not __debug__ or min(opts.concurrency, opts.rounds) < 1:
        parser.error("Use positive sizes and enable Python assertions")
    clean()
    sys.addaudithook(local_only)
    release = opts.release.resolve()
    sys.path.insert(0, str(release))
    from hive.api import create_app
    import hive
    assert Path(hive.__file__).resolve() == release / "hive/__init__.py"
    manifest = json.loads((release / "release.json").read_text("utf8"))
    os.environ.update(HIVE_WEB_DIR=str(release / "web"), HIVE_CONSOLE_DIR=str(release / "console"))
    with tempfile.TemporaryDirectory(dir=opts.output.parent) as directory:
        app = create_app(Path(directory))
        with server(app) as origin, httpx.Client(base_url=origin, trust_env=False, timeout=30,
                                                 follow_redirects=True, max_redirects=2) as client:
            client.post("/api/auth/register", json={"email": "stress@local.invalid",
                                                   "password": os.urandom(32).hex()}).raise_for_status()
            until(lambda: client.get("/api/ready").status_code == 200)
            paths = [*ENTRIES, "/api/health", "/api/ready", "/api/metrics", "/api/runtime/workers",
                     "/api/tasks", "/api/providers", "/api/providers/routing/usage"]
            latencies = {path: [] for path in paths}

            def measure(path):
                before = time.perf_counter()
                response = client.get(path)
                assert all(r.url.host == "127.0.0.1" and r.url.port == client.base_url.port
                           for r in [*response.history, response])
                duration = (time.perf_counter() - before) * 1000
                response.raise_for_status()
                if path in ENTRIES:
                    assert hashlib.sha256(response.content).hexdigest() == manifest["files"][ENTRIES[path]]
                else:
                    assert response.json() is not None
                return path, duration

            start = time.perf_counter()
            with ThreadPoolExecutor(opts.concurrency) as pool:
                for path, elapsed in pool.map(measure, paths * (opts.rounds * opts.concurrency)):
                    latencies[path].append(elapsed)
            seconds = time.perf_counter() - start
            p95 = {path: round(sorted(items)[int(len(items) * .95)], 1) for path, items in latencies.items()}
            requests = sum(map(len, latencies.values()))
            result = {"release": manifest["release"], "concurrency": opts.concurrency,
                      "requests": requests, "errors": 0, "elapsed_s": round(seconds, 3),
                      "rps": round(requests / seconds, 2), "p95_ms": p95,
                      "scope": "loopback static HTML and authenticated reads, one isolated account"}
    assert not app.state.runtime.queue_status()["ready"]
    opts.output.write_text(json.dumps(result, indent=2), encoding="utf-8")
    print(result)


if __name__ == "__main__":
    main()
