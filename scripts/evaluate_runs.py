"""Evaluate historical runs for CI. Never submit tasks or repeat model calls."""

from __future__ import annotations

import argparse
import json
import os
import re
from pathlib import Path
from urllib.parse import urlsplit

import httpx


def cases(path):
    raw = path.read_bytes()
    if len(raw) > 1_000_000:
        raise ValueError("Evaluation file is too large.")
    data = json.loads(raw)
    if not isinstance(data, list) or not data:
        raise ValueError("Provide a nonempty array of evaluation cases.")
    for item in data:
        if (
            not isinstance(item, dict)
            or set(item) - {"id", "check"}
            or not isinstance(item.get("id"), str)
            or not re.fullmatch(r"[A-Za-z0-9_-]{1,160}", item["id"])
            or not isinstance(item.get("check", {}), dict)
        ):
            raise ValueError("Use a native root id and a check object for every case.")
    return data


def run(client, batch):
    rows = []
    for case in batch:
        task = case["id"]
        row = {"id": task, "passed": False}
        try:
            response = client.post(f"/api/tasks/{task}/evaluate", json=case.get("check", {}))
            if response.status_code != 200:
                row["http"] = response.status_code
            else:
                result = response.json()
                current = result["run"]
                if (
                    result["schema"] != "hive.eval.v1"
                    or current["id"] != task
                    or type(result["passed"]) is not bool
                    or not isinstance(current["checks"], dict)
                    or not isinstance(current["metrics"], dict)
                ):
                    raise ValueError("Incompatible response")
                row.update(
                    checks=current["checks"],
                    metrics=current["metrics"],
                    passed=result["passed"]
                    and current["checks"].get("verified_delivery") is True
                    and all(value is True for value in current["checks"].values()),
                )
                if case.get("check", {}).get("baseline_id"):
                    row["passed"] &= (
                        result.get("comparable") is True
                        and (result.get("baseline") or {}).get("id") == case["check"]["baseline_id"]
                    )
                    row.update(
                        delta=result.get("delta"),
                        cost_delta=result.get("cost_delta"),
                        same_output=result.get("same_output"),
                        comparable=result.get("comparable"),
                    )
        except (httpx.HTTPError, ValueError, TypeError, KeyError, AttributeError):
            row = {"id": task, "passed": False, "error": "unavailable_or_incompatible"}
        rows.append(row)
    return {"passed": bool(rows) and all(r["passed"] for r in rows), "runs": rows}


def endpoint(value):
    parsed = urlsplit(value)
    local = parsed.hostname in {"127.0.0.1", "localhost", "::1"}
    if (
        not parsed.hostname
        or parsed.username is not None
        or parsed.password is not None
        or parsed.path not in {"", "/"}
        or parsed.query
        or parsed.fragment
        or "\\" in value
        or not (parsed.scheme == "https" or (parsed.scheme == "http" and local))
    ):
        raise ValueError("Provide a trusted HTTPS origin or loopback HTTP origin.")
    return value.rstrip("/")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("cases", type=Path)
    parser.add_argument("--origin", default="http://127.0.0.1:8000")
    args = parser.parse_args()
    token = os.environ.get("HIVE_EVAL_SESSION")
    if not token:
        parser.error("Set HIVE_EVAL_SESSION to a valid session in your CI secret store.")
    try:
        batch = cases(args.cases)
        origin = endpoint(args.origin)
    except (ValueError, OSError):
        parser.error("Invalid evaluation file or trusted origin.")
    with httpx.Client(
        base_url=origin,
        trust_env=False,
        follow_redirects=False,
        timeout=90,
        headers={"Authorization": "Bearer " + token},
    ) as client:
        report = run(client, batch)
    print(json.dumps(report, ensure_ascii=True, sort_keys=True, allow_nan=False))
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
