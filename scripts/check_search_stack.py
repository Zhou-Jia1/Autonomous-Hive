"""Run real retrieval tools without model calls; persist scoped evidence receipts."""

import argparse
import asyncio
import json
import sys
import time
from pathlib import Path

PROJECT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT))
from hive.auth import SecretVault
from hive.mcp_client import alias
from hive.models import GrantCreate, TaskCreate
from hive.postgres import open_store
from hive.runtime import Runtime


async def check(owner, data_dir):
    store = open_store(data_dir)
    user = store.principal(owner)
    runtime = Runtime(store, SecretVault(data_dir), data_dir)
    server = next(
        s
        for s in store.query("mcp_servers", user, limit=1000)
        if s.get("integration_id") == "local-search-stack" and s["owner_id"] == user.user_id
    )
    names = [alias(server["id"], name) for name in ("search", "read_page", "source_status", "probe_engine")]
    grant = store.create(
        "grants",
        GrantCreate(
            name="Connection check · Local search", tools=["web.search", "web.read", *names], allow_private_network=True
        ).model_dump(),
        user,
    )
    task = runtime.create_task(
        user,
        TaskCreate(
            title="Connection check · Local search stack",
            goal="Manual retrieval verification without model execution",
            grant_id=grant["id"],
        ),
        status="running",
        lease_until=time.time() + 1800,
        next_run_at=time.time() + 1800,
        lease_owner="retrieval-connection-check",
    )
    checks = []

    async def run(label, name, arguments):
        started = time.monotonic()
        receipt = await runtime.tools.execute(user, task, name, arguments, "check-" + label)
        raw = json.loads(runtime.tools.read_receipt(task, receipt))
        result = raw.get("structuredContent", raw)
        operation = store.get("operations", receipt["operation_id"], user)
        checks.append(
            {
                "test": label,
                "tool": name,
                "operation_id": receipt["operation_id"],
                "status": operation["status"],
                "ok": result.get("ok", operation["status"] == "completed"),
                "seconds": round(time.monotonic() - started, 2),
                "engine": result.get("engine"),
                "results": len(result.get("results", [])),
                "characters": len(result.get("content", "")),
                "attempts": result.get("attempts", []),
                "provider": result.get("provider"),
                **({"providers": result["providers"]} if "providers" in result else {}),
            }
        )
        return result

    try:
        await run("services", names[2], {})
        await run("duckduckgo", names[3], {"engine": "duckduckgo", "query": "SearXNG documentation"})
        results = await run(
            "official-search",
            "web.search",
            {"query": "SearXNG documentation", "domains": ["searxng.org"], "max_results": 3},
        )
        if results.get("results"):
            await run("source-read", "web.read", {"url": results["results"][0]["url"], "limit": 2000})
        await run(
            "chinese-search",
            "web.search",
            {"query": "Python documentation tutorial", "domains": ["docs.python.org"], "max_results": 3},
        )
        report = {"checked_at": time.time(), "task_id": task["id"], "model_calls": 0, "checks": checks}
        target = PROJECT / ".hive/integrations/search-stack/verification.json"
        target.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        return report
    finally:
        runtime.control(user, task["id"], "cancel")
        store.update("grants", grant["id"], user, {"revoked": True})
        await runtime.tools.mcp.close()
        if hasattr(store, "close"):
            store.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--owner", required=True)
    parser.add_argument("--data-dir", type=Path, default=PROJECT / ".hive/local")
    args = parser.parse_args()
    print(json.dumps(asyncio.run(check(args.owner, args.data_dir.resolve())), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
