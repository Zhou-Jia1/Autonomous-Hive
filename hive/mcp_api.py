"""User-owned MCP configuration; secret fields are write-only."""

import asyncio
import json
from urllib.parse import urlsplit

from fastapi import Depends

from hive.models import MCPServerCreate


def safe_server(server):
    return {key: value for key, value in server.items() if key != "encrypted_secrets"} | {
        "has_secrets": bool(server.get("secrets_configured"))
    }


def validate_server(configuration):
    if configuration.transport != "stdio":
        try:
            parsed = urlsplit(configuration.url)
            _ = parsed.port
        except ValueError as error:
            raise ValueError("Invalid MCP address.") from error
        if (
            parsed.scheme not in {"http", "https"}
            or not parsed.hostname
            or parsed.username is not None
            or parsed.password is not None
            or parsed.query
            or parsed.fragment
        ):
            raise ValueError("Use an HTTP(S) address without credentials or query parameters. Put secrets in headers.")


def install_mcp_routes(app, store, vault, runtime, principal):
    @app.get("/api/mcp/servers")
    def servers(user=Depends(principal)):
        return [safe_server(server) for server in store.query("mcp_servers", user, limit=1000)]

    @app.post("/api/mcp/servers")
    def create(body: MCPServerCreate, user=Depends(principal)):
        validate_server(body)
        secrets = {"headers": body.headers or {}, "env": body.env or {}}
        data = body.model_dump(exclude={"headers", "env", "scope"})
        data.update(
            encrypted_secrets=vault.seal(json.dumps(secrets)),
            secrets_configured=any(secrets.values()),
            tools=[],
            discovery_status="unknown",
        )
        return safe_server(store.create("mcp_servers", data, user, scope=body.scope))

    @app.patch("/api/mcp/servers/{server_id}")
    async def update(server_id: str, body: dict, version: int | None = None, user=Depends(principal)):
        existing = await asyncio.to_thread(store.get, "mcp_servers", server_id, user)
        current = {
            key: existing[key]
            for key in MCPServerCreate.model_fields
            if key in existing and key not in {"headers", "env"}
        }
        configuration = MCPServerCreate.model_validate({**current, **body})
        validate_server(configuration)
        secrets = json.loads(vault.open(existing["encrypted_secrets"]))
        for field in ("headers", "env"):
            if field in body and body[field] is not None:
                secrets[field] = getattr(configuration, field)
        data = configuration.model_dump(exclude={"headers", "env"})
        data.update(
            encrypted_secrets=vault.seal(json.dumps(secrets)), secrets_configured=any(secrets.values())
        )
        connection_fields = {
            "url",
            "transport",
            "command",
            "args",
            "env",
            "headers",
            "image",
            "allow_private_network",
        }
        if connection_fields & set(body):
            data.update(tools=[], discovery_status="unknown", last_error=None)
        saved = await asyncio.to_thread(
            store.update, "mcp_servers", server_id, user, data, expected_version=version
        )
        await runtime.tools.mcp.invalidate(server_id)
        return safe_server(saved)

    @app.delete("/api/mcp/servers/{server_id}")
    async def delete(server_id: str, user=Depends(principal)):
        await asyncio.to_thread(store.delete, "mcp_servers", server_id, user)
        await runtime.tools.mcp.invalidate(server_id)
        return {"ok": True}

    @app.post("/api/mcp/servers/{server_id}/discover")
    async def discover(server_id: str, user=Depends(principal)):
        return safe_server(await runtime.tools.mcp.discover(user, server_id))

    @app.patch("/api/tasks/{task_id}/mcp-access")
    def task_access(task_id: str, body: dict, user=Depends(principal)):
        if set(body) != {"server_ids"} or (
            body["server_ids"] is not None
            and (
                not isinstance(body["server_ids"], list)
                or not all(isinstance(value, str) for value in body["server_ids"])
            )
        ):
            raise ValueError("Use a list of server IDs for server_ids or null to inherit the parent scope.")
        for server_id in body["server_ids"] or []:
            store.get("mcp_servers", server_id, user)

        def restrict(task):
            if task["status"] in {"completed", "cancelled", "failed"}:
                raise ValueError("Cannot change access for a worker that has finished.")
            return {
                "mcp_server_ids": body["server_ids"],
                "lease_epoch": task.get("lease_epoch", 0) + 1,
                "lease_until": 0,
                "step": task.get("step", 0) + 1,
                "status": "queued" if task["status"] == "running" else task["status"],
            }

        return store.mutate("tasks", task_id, user, restrict)
