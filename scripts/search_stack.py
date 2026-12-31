"""Manage the fixed local retrieval helpers and register them for one Hive user."""

import argparse
import asyncio
import json
import os
import secrets as secure_random
import shutil
import subprocess
import sys
import time
from pathlib import Path

import httpx
import psutil

PROJECT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT))

from hive.auth import SecretVault
from hive.mcp_client import alias
from hive.models import MCPServerCreate
from hive.postgres import open_store
from hive.runtime import Runtime

STATE = PROJECT / ".hive/integrations/search-stack"
CONFIG = STATE / "config.json"
PIDS = STATE / "processes.json"


def configure(data_dir):
    STATE.mkdir(parents=True, exist_ok=True)
    env_file = STATE / ".env"
    if not env_file.exists():
        env_file.write_text(
            "SEARXNG_PORT=8889\nSEARXNG_SECRET=" + secure_random.token_hex(32) + "\n", encoding="utf-8"
        )
    path = STATE / "credentials.sealed"
    vault = SecretVault(data_dir)
    if not path.exists():
        credentials = {
            name: secure_random.token_urlsafe(48) for name in ("gateway_key", "fast_admin", "mrkrsl_key")
        }
        path.write_text(vault.seal(json.dumps(credentials)), encoding="utf-8")
    config = {
        "data_dir": str(data_dir),
        "secrets_file": str(path),
        "port": 8899,
        "endpoints": {
            "searxng": "http://127.0.0.1:8889",
            "fast": "http://127.0.0.1:8897",
            "mrkrsl": "http://127.0.0.1:8898",
            "firecrawl": "http://127.0.0.1:3002",
        },
    }
    if CONFIG.exists() and Path(json.loads(CONFIG.read_text(encoding="utf-8"))["data_dir"]) != data_dir:
        raise ValueError("This local search stack is already configured for another Hive data directory")
    if not CONFIG.exists():
        CONFIG.write_text(json.dumps(config, indent=2), encoding="utf-8")
    return load()


def load():
    config = json.loads(CONFIG.read_text(encoding="utf-8"))
    credentials = json.loads(
        SecretVault(config["data_dir"]).open(Path(config["secrets_file"]).read_text(encoding="utf-8"))
    )
    return config, credentials


def save_credentials(config, credentials):
    Path(config["secrets_file"]).write_text(
        SecretVault(config["data_dir"]).seal(json.dumps(credentials)), encoding="utf-8"
    )


def owned_process(record):
    try:
        process = psutil.Process(record["pid"])
        return (
            process
            if abs(process.create_time() - record["created_at"]) < 0.01
            and record["marker"] in " ".join(process.cmdline())
            else None
        )
    except (psutil.NoSuchProcess, psutil.AccessDenied):
        return None


def start():
    config, credentials = load()
    records = json.loads(PIDS.read_text()) if PIDS.exists() else {}
    env = {
        **os.environ,
        "PYTHONUTF8": "1",
        "BROWSER_POOL_SIZE": "2",
        "BROWSER_MAX_POOL_SIZE": "4",
        "BROWSER_HUMANIZE": "0",
        "BROWSER_GEO_FINGERPRINT": "0",
        "ADMIN_TOKEN": credentials["fast_admin"],
        "WSM_DB_PATH": str(STATE / "fast.db"),
        "HIVE_SEARCH_BRIDGE_KEY": credentials["mrkrsl_key"],
        "MAX_BROWSERS": "2",
    }
    repo = PROJECT / ".hive/integrations"
    helpers = {
        "fast": [
            str(
                repo / "web-search-fast/.venv/Scripts/python.exe"
                if os.name == "nt"
                else repo / "web-search-fast/.venv/bin/python"
            ),
            str(PROJECT / "integrations/search/fast_launcher.py"),
            "--repo",
            str(repo / "web-search-fast"),
        ],
        "mrkrsl": [
            shutil.which("node") or "node",
            str(PROJECT / "integrations/search/mrkrsl_bridge.mjs"),
            str(repo / "web-search-mcp"),
            "8898",
        ],
        "gateway": [sys.executable, "-m", "hive.search_service", "--config", str(CONFIG)],
    }
    for name, command in helpers.items():
        if name in records and owned_process(records[name]):
            continue
        marker = command[2] if name == "gateway" else command[1]
        with (STATE / (name + ".log")).open("ab") as log:
            process = subprocess.Popen(
                command,
                cwd=PROJECT,
                env=env,
                stdin=subprocess.DEVNULL,
                stdout=log,
                stderr=log,
                creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
                start_new_session=os.name != "nt",
            )
        records[name] = {
            "pid": process.pid,
            "created_at": psutil.Process(process.pid).create_time(),
            "marker": marker,
        }
        PIDS.write_text(json.dumps(records, indent=2), encoding="utf-8")
        if name == "fast":
            deadline = time.monotonic() + 50
            with httpx.Client(timeout=2, trust_env=False) as client:
                while time.monotonic() < deadline:
                    try:
                        response = client.get(config["endpoints"]["fast"] + "/health")
                        if response.status_code == 200 and response.json().get("browser"):
                            if not credentials.get("fast_key"):
                                key = client.post(
                                    config["endpoints"]["fast"] + "/admin/api/keys",
                                    headers={"Authorization": "Bearer " + credentials["fast_admin"]},
                                    json={"name": "Hive retrieval search", "call_limit": 0},
                                )
                                key.raise_for_status()
                                credentials["fast_key"] = key.json()["key"]
                                save_credentials(config, credentials)
                            break
                    except (httpx.HTTPError, ValueError):
                        pass
                    if process.poll() is not None:
                        raise RuntimeError("fast helper exited; inspect its local log")
                    time.sleep(0.5)
                else:
                    print("fast: browser startup not ready; gateway will use other sources")
    return {name: bool(owned_process(record)) for name, record in records.items()}


def stop():
    records = json.loads(PIDS.read_text()) if PIDS.exists() else {}
    for record in reversed(list(records.values())):
        process = owned_process(record)
        if process:
            # Only descendants of a recorded, identity-checked helper belong to this stack.
            children = process.children(recursive=True)
            process.terminate()
            for child in children:
                try:
                    child.terminate()
                except psutil.NoSuchProcess:
                    pass
    PIDS.write_text("{}", encoding="utf-8")
    return {"stopped": True}


async def register(owner, grant_id=None):
    config, credentials = load()
    store = open_store(config["data_dir"], os.environ.get("HIVE_DATABASE_URL"))
    user = store.principal(owner)
    vault = SecretVault(config["data_dir"])
    runtime = Runtime(store, vault, config["data_dir"])
    existing = store.query("mcp_servers", user, filters={"integration_id": "local-search-stack"}, limit=10)
    existing = [item for item in existing if item["owner_id"] == user.user_id]
    body = MCPServerCreate(
        name="Local web search · SearXNG / Browser / Firecrawl",
        url="http://127.0.0.1:8899/mcp",
        allow_private_network=True,
        timeout_seconds=65,
        allowed_tools=["search", "read_page", "source_status", "probe_engine"],
        retrieval={"search_tool": "search", "read_tool": "read_page", "priority": 10},
    )
    values = {
        **body.model_dump(exclude={"headers", "env", "scope"}),
        "integration_id": "local-search-stack",
        "secrets_configured": True,
        "encrypted_secrets": vault.seal(
            json.dumps({"headers": {"Authorization": "Bearer " + credentials["gateway_key"]}, "env": {}})
        ),
    }
    server = (
        store.update("mcp_servers", existing[0]["id"], user, values)
        if existing
        else store.create("mcp_servers", {**values, "tools": []}, user)
    )
    try:
        server = await runtime.tools.mcp.discover(user, server["id"])
        if grant_id:
            grant = store.get("grants", grant_id, user)
            tools = list(
                dict.fromkeys(
                    [*grant["tools"], alias(server["id"], "search"), alias(server["id"], "read_page")]
                )
            )
            store.update("grants", grant_id, user, {"tools": tools, "allow_private_network": True})
        return {
            "server_id": server["id"],
            "tools": [tool["name"] for tool in server["tools"]],
            "grant_updated": bool(grant_id),
        }
    finally:
        await runtime.tools.mcp.close()
        if hasattr(store, "close"):
            store.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["configure", "start", "stop", "status", "register"])
    parser.add_argument("--data-dir", type=Path, default=PROJECT / ".hive/local")
    parser.add_argument("--owner")
    parser.add_argument("--grant")
    args = parser.parse_args()
    if args.action == "configure":
        configure(args.data_dir.resolve())
        result = {"configured": True, "config": str(CONFIG)}
    elif args.action == "start":
        result = start()
    elif args.action == "stop":
        result = stop()
    elif args.action == "register":
        if not args.owner:
            parser.error("register requires --owner USER_ID")
        result = asyncio.run(register(args.owner, args.grant))
    else:
        from hive.search_service import SearchService

        config, credentials = load()
        result = asyncio.run(SearchService(config["endpoints"], credentials).status())
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
