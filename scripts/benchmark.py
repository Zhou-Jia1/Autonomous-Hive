"""Measure durable scheduling and event delivery without consuming model API tokens."""

import argparse
import json
import statistics
import tempfile
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import psutil

from hive.auth import Auth, SecretVault
from hive.models import TaskCreate
from hive.postgres import open_store
from hive.runtime import Runtime


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--tasks", type=int, default=500)
    parser.add_argument("--concurrency", type=int, default=16)
    parser.add_argument("--database-url")
    parser.add_argument("--output", default="output/benchmark.json")
    args = parser.parse_args()
    if args.tasks < 1 or args.concurrency < 1:
        parser.error("Task count and concurrency must be positive")
    with tempfile.TemporaryDirectory(prefix="hive-benchmark-") as directory:
        store = open_store(directory, args.database_url)
        user, _ = Auth(store).register(
            f"benchmark-{uuid.uuid4().hex}@example.com", uuid.uuid4().hex, "Capacity benchmark"
        )
        runtime = Runtime(store, SecretVault(directory), directory)
        started = time.perf_counter()
        tasks = [
            runtime.create_task(user, TaskCreate(title=f"Benchmark {index}", goal="Measure scheduling"))
            for index in range(args.tasks)
        ]
        creation_seconds = time.perf_counter() - started
        started = time.perf_counter()
        ready = store.ready_tasks(time.time(), limit=min(args.tasks, 5000))
        ready_query_ms = (time.perf_counter() - started) * 1000

        def execute(task):
            began = time.perf_counter()
            claimed = runtime.claim(user, task["id"])
            runtime.commit(
                user, claimed, {"status": "sleeping", "lease_until": 0, "next_run_at": time.time() + 3600}
            )
            return (time.perf_counter() - began) * 1000

        started = time.perf_counter()
        with ThreadPoolExecutor(max_workers=args.concurrency) as pool:
            latencies = sorted(pool.map(execute, tasks))
        execution_seconds = time.perf_counter() - started
        cursor, count = 0, 0
        started = time.perf_counter()
        while records := store.events(user, after=cursor, limit=1000):
            cursor = records[-1]["id"]
            count += len(records)
        delivery_seconds = time.perf_counter() - started
        report = {
            "storage": "postgresql" if args.database_url else "sqlite",
            "tasks": args.tasks,
            "concurrency": args.concurrency,
            "task_creation_per_second": round(args.tasks / creation_seconds, 2),
            "ready_query_ms": round(ready_query_ms, 2),
            "ready_tasks_returned": len(ready),
            "claim_and_checkpoint_per_second": round(args.tasks / execution_seconds, 2),
            "claim_and_checkpoint_p50_ms": round(statistics.median(latencies), 2),
            "claim_and_checkpoint_p95_ms": round(
                latencies[min(len(latencies) - 1, int(len(latencies) * 0.95))], 2
            ),
            "events_delivered": count,
            "event_delivery_per_second": round(count / max(delivery_seconds, 0.000001), 2),
            "process_rss_bytes": psutil.Process().memory_info().rss,
            "scope": "Storage, task ownership and event delivery. Model quality and latency require separate evaluation.",
        }
        output = Path(args.output)
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(json.dumps(report, indent=2), encoding="utf-8")
        print(json.dumps(report, indent=2))
        if hasattr(store, "close"):
            store.close()


if __name__ == "__main__":
    main()
