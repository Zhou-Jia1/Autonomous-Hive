"""Bounded, offline endurance run against an immutable local release and a blank database."""
from __future__ import annotations

import argparse
from contextlib import closing
from datetime import UTC, datetime, timedelta
import ipaddress
import json
import os
from pathlib import Path
import shutil
import sys
import time

import psutil
from fastapi.testclient import TestClient

from verify_scale import check, clean, local_model, until
from soak_watch import observe, result_state, wait_for_commit


def stamp():
    return datetime.now(UTC).isoformat(timespec="seconds")


def local_only(event, args):
    if event == "socket.connect" and isinstance(args[1], tuple):
        if not ipaddress.ip_address(args[1][0]).is_loopback:
            raise PermissionError("Endurance tests only allow loopback connections")


def publish(folder, status):
    tmp = folder / "progress.tmp"
    tmp.write_text(json.dumps(status, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, folder / "progress.json")


def exercise(app, directory, model, options, report):
    proc = psutil.Process()
    started = time.monotonic()
    finish = started + options.seconds
    report.update(started=stamp(), expected_end=(datetime.now(UTC) +
                  timedelta(seconds=options.seconds)).isoformat(timespec="seconds"))
    instrumented = app.state.runtime
    repo = app.state.platform.repo
    with TestClient(app) as client:
        check(client.post("/api/auth/register", json={
            "email": "local@soak.invalid", "password": os.urandom(32).hex()}))
        provider = check(client.post("/api/providers", json={
            "name": "loopback", "model": "fixture", "base_url": model}))
        grant = check(client.post("/api/grants", json={"name": "read-only", "tools": ["files.read"]}))
        until(lambda: client.get("/api/ready").status_code == 200, 60)
        report["queue_names"] = sorted(instrumented.queue_status()["queues"])
        assert {"platform.outbox", "hive", "hive.maintenance"} <= set(report["queue_names"])
        deadline = started
        while True:
            if (directory / "STOP").exists():
                report["state"] = "stopped"
                return
            if shutil.disk_usage(directory).free < 2 * 1024**3:
                raise OSError("Disk reserve reached")
            ready = client.get("/api/ready")
            if ready.status_code != 200:
                report["readiness_failures"] += 1
                until(lambda: client.get("/api/ready").status_code == 200, 90)
            if time.monotonic() >= deadline:
                tick = time.monotonic()
                idx = report["verified"] + 1
                task = check(client.post("/api/tasks", json={"title": f"soak-{idx}", "goal": "核对本机回执",
                    "provider_id": provider["id"], "grant_id": grant["id"]}))
                with repo.transaction() as c:
                    repo.append_event(c, "soak", "soak", "oa.notice.create", str(idx),
                        {"entity": "oa.notice", "record_id": str(idx)}, event_id=str(idx))

                def complete():
                    item = check(client.get("/api/tasks/" + task["id"]))
                    if item["status"] in {"blocked", "failed", "cancelled"}:
                        raise AssertionError("Delivery did not complete")
                    return item if item["status"] == "completed" else None

                item = wait_for_commit(complete, report)
                assert item["verified_artifact"] and item["tokens_reserved"] == 0 and item["tokens_used"] == 200
                with repo.read() as c:
                    for table in ("platform_event_receipts", "platform_activity"):
                        assert c.execute("SELECT count(*) AS n FROM " + table +
                                         " WHERE tenant_id='soak'").fetchone()["n"] == idx
                report["verified"] = idx
                report["last_task_s"] = round(time.monotonic() - tick, 2)
                report["max_task_s"] = max(report["last_task_s"], report.get("max_task_s", 0))
                deadline = tick + options.interval
            row = {"at": stamp(), "verified": report["verified"], "rss_mb": round(proc.memory_info().rss / 2**20, 1),
                   "threads": proc.num_threads(), "handles": proc.num_handles() if os.name == "nt" else proc.num_fds(),
                   "recoveries": sum(q["recoveries"] for q in instrumented.queue_status()["queues"].values())}
            observe(report, row["at"])
            report["last_sample"] = row
            report["peak_rss_mb"] = max(row["rss_mb"], report.get("peak_rss_mb", 0))
            report["elapsed_s"] = round(time.monotonic() - started, 1)
            with (directory / "samples.jsonl").open("a", encoding="utf-8") as log:
                print(json.dumps(row), file=log)
            publish(directory, report)
            if time.monotonic() >= finish:
                break
            time.sleep(min(30, max(0, min(deadline, finish) - time.monotonic())))
    assert all(q["state"] == "stopped" for q in instrumented.queue_status()["queues"].values())
    import sqlite3
    with closing(sqlite3.connect(directory / "state/hive.db")) as db:
        assert db.execute("PRAGMA integrity_check").fetchall() == [("ok",)]
    report["integrity"] = "ok"


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--release", type=Path)
    parser.add_argument("--seconds", type=int, default=86400)
    parser.add_argument("--interval", type=int, default=300)
    options = parser.parse_args()
    if not __debug__ or min(options.interval, options.seconds) < 1:
        parser.error("Positive durations and active Python assertions required")
    clean()
    sys.addaudithook(local_only)
    if options.release:
        release = options.release.resolve(strict=True)
        sys.path.insert(0, str(release))
        os.environ.update(HIVE_WEB_DIR=str(release / "web"), HIVE_CONSOLE_DIR=str(release / "console"))
    from hive.api import create_app
    import hive
    if options.release:
        assert Path(hive.__file__).resolve() == release / "hive/__init__.py"
    directory = options.output.resolve()
    directory.mkdir(exist_ok=False, parents=True)
    report = {"state": "running", "verified": 0, "readiness_failures": 0, "pid": os.getpid(),
              "sample_gaps": 0, "deadline_misses": 0, "late_commits": 0, "interval": options.interval,
              "source": str(Path(hive.__file__).resolve().parent), "seconds": options.seconds}
    publish(directory, report)
    try:
        with local_model(report) as url:
            exercise(create_app(directory / "state"), directory, url, options, report)
        if report["state"] != "stopped":
            assert report["loopback_model_calls"] == {"generation": report["verified"],
                                                     "verification": report["verified"]}
            report["state"] = result_state(report)
    except BaseException as error:
        report.update(state="failed", failure=type(error).__name__)
        raise
    finally:
        report["ended"] = stamp()
        publish(directory, report)


if __name__ == "__main__":
    main()
