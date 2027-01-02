"""Deadline and sampling checks for the offline endurance harness.

The deadline for reporting an SLA miss never moves. A final read after a long
sampling gap can identify a committed task without submitting a second task.
The caller always records the miss, even when recovery was successful.
"""
from __future__ import annotations

from datetime import datetime
import time

SAMPLE_LIMIT = 90


def wait_for_commit(read, report, *, timeout=120.0, grace=60.0, clock=time.monotonic,
                    sleep=time.sleep, poll=0.2):
    start = previous = clock()
    deadline = start + timeout
    delayed = gap = False
    while True:
        # In particular, re-read a pending task after a suspended runner returns.
        # Never substitute an acknowledgement, requeue a task, or create a new one.
        value = read()
        now = clock()
        gap = gap or now - previous > SAMPLE_LIMIT
        if now < previous:
            raise RuntimeError("Probe clock moved backwards")
        previous = now
        if now >= deadline and not delayed:
            delayed = True
            report["deadline_misses"] = report.get("deadline_misses", 0) + 1
            if gap:
                deadline = now + grace
        if value:
            if delayed:
                report["late_commits"] = report.get("late_commits", 0) + 1
            return value
        if now >= deadline:
            raise TimeoutError("Local delivery did not finish within the observation window")
        sleep(min(poll, deadline - now))


def elapsed(start, end):
    return (datetime.fromisoformat(end) - datetime.fromisoformat(start)).total_seconds()


def sample_gap(start, end):
    seconds = elapsed(start, end)
    if seconds > SAMPLE_LIMIT or seconds < 0:
        return {"from": start, "to": end, "seconds": seconds}
    return None


def observe(report, stamp):
    before = report.get("last_sample", {}).get("at", report["started"])
    gap = sample_gap(before, stamp)
    if gap:
        report["sample_gaps"] = report.get("sample_gaps", 0) + 1
        report["last_gap"] = gap
    return gap


def result_state(report):
    return "degraded" if any(report.get(name, 0) for name in (
        "readiness_failures", "sample_gaps", "deadline_misses")) else "passed"

