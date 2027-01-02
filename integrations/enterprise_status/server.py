"""Optional read-only MCP sidecar for the full deployment. No hive imports.

Each process serves one source identity. A client sees only aliases explicitly
selected by the operator. The upstream session never crosses the MCP boundary.
"""

from __future__ import annotations

import argparse
import hmac
import json
import os
import re
import sys
from pathlib import Path
from typing import Annotated, Literal
from urllib.parse import urlsplit

import httpx
import uvicorn
from mcp.server.fastmcp import FastMCP
from mcp.types import ToolAnnotations
from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator
from starlette.responses import PlainTextResponse

Identifier = Annotated[str, Field(pattern=r"^[a-zA-Z0-9_-]{1,160}$")]
Alias = Annotated[str, Field(pattern=r"^[a-zA-Z0-9_-]{1,64}$")]
Version = Annotated[int, Field(strict=True, ge=1)]
Kind = Literal["fulfillment", "reconciliation", "work_item"]
MAX_RESPONSE = 2 * 1024 * 1024
PATHS = {
    "fulfillment": "/api/enterprise/fulfillment/records/",
    "reconciliation": "/api/enterprise/reconciliation/cases/",
    "work_item": "/api/enterprise/work-items/",
}


class Target(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    kind: Kind
    id: Identifier
    plan_id: Identifier | None = None

    @model_validator(mode="after")
    def pin_scope(self):
        if (self.kind == "fulfillment") != (self.plan_id is not None):
            raise ValueError("Pin one plan per fulfillment record. Other sources do not use plan_id.")
        return self


class Config(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    origin: str
    aliases: dict[Alias, Target] = Field(min_length=1)

    @model_validator(mode="after")
    def local_origin(self):
        # Do not forward a session to a URL obtained from a model or a redirect.
        if not re.fullmatch(r"http://127\.0\.0\.1:[1-9][0-9]{0,4}", self.origin):
            raise ValueError("Use a fixed loopback origin with an explicit port.")
        if not urlsplit(self.origin).port:
            raise ValueError("An upstream port is required.")
        return self


class Status(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)
    alias: Alias
    kind: Kind
    version: Version
    state: Literal[
        "open",
        "in_progress",
        "awaiting_acceptance",
        "completed",
        "blocked",
        "completion_invalidated",
        "cancelled",
        "closed",
        "resolved",
    ]
    record_version: Version | None = None
    due: Literal["upcoming", "due", "overdue"] | None = None
    resolution_valid: bool | None = None
    pending_fact_refresh: bool | None = None


def _strict_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Ambiguous response")
        result[key] = value
    return result


def project(alias: str, target: Target, raw: dict) -> Status:
    """Whitelist fields and lifecycle values. Never return an upstream error or raw payload."""
    if not isinstance(raw, dict):
        raise TypeError("Unexpected source format")
    common = {"alias": alias, "kind": target.kind}
    if target.kind == "fulfillment":
        plans = raw.get("plans")
        if not isinstance(plans, list) or any(not isinstance(row, dict) for row in plans):
            raise ValueError("Missing plan")
        matches = [r for r in plans if r.get("id") == target.plan_id]
        if len(matches) != 1 or matches[0].get("record_id") != target.id:
            raise ValueError("Missing plan")
        row = matches[0]
        done = row.get("state") in ("completed", "cancelled")
        if not done and row.get("state") not in (
            "open",
            "in_progress",
            "awaiting_acceptance",
            "blocked",
            "completion_invalidated",
        ):
            raise ValueError("Unexpected plan state")
        if row.get("record_version") is None or (not done and row.get("due_state") is None):
            raise ValueError("Missing plan revision or deadline status")
        return Status(
            **common,
            version=row["version"],
            state=row["state"],
            record_version=row["record_version"],
            due=None if done else row["due_state"],
        )
    if target.kind == "reconciliation":
        row = raw.get("case")
        if not isinstance(row, dict) or row.get("id") != target.id:
            raise ValueError("Missing case")
        valid, pending = row.get("resolution_valid"), row.get("pending_fact_refresh")
        if (
            row.get("state") not in ("open", "in_progress", "resolved")
            or type(valid) is not bool
            or type(pending) is not bool
            or (row["state"] == "resolved") != valid
            or (valid and pending)
        ):
            raise ValueError("Inconsistent case")
        return Status(
            **common,
            version=row["version"],
            state=row["state"],
            resolution_valid=valid,
            pending_fact_refresh=pending,
        )
    if raw.get("id") != target.id or raw.get("state") not in ("open", "closed"):
        raise ValueError("Missing work item")
    return Status(**common, version=raw["version"], state=raw["state"])


def read(config: Config, session: str, alias: str, *, transport=None) -> Status:
    """No cache or fallback. The source rechecks current membership and object access."""
    target = config.aliases.get(alias)
    if target is None:
        raise ValueError("Unknown alias")
    url = config.origin + PATHS[target.kind] + target.id
    data = bytearray()
    headers = {
        "Authorization": "Bearer " + session,
        "Accept": "application/json",
        "Accept-Encoding": "identity",
    }
    with (
        httpx.Client(transport=transport, follow_redirects=False, trust_env=False, timeout=8.0) as client,
        client.stream("GET", url, headers=headers) as response,
    ):
        if (
            response.status_code != 200
            or response.headers.get("Content-Type", "").partition(";")[0].strip().lower()
            != "application/json"
            or response.headers.get("Content-Encoding", "identity").lower() != "identity"
        ):
            raise ValueError("Source unavailable")
        for chunk in response.iter_bytes():
            if len(data) + len(chunk) > MAX_RESPONSE:
                raise ValueError("Source reply too large")
            data.extend(chunk)
    return project(alias, target, json.loads(data, object_pairs_hook=_strict_object))


class _LocalGate:
    """Require a separate bearer for all protocol operations, including discovery."""

    def __init__(self, app, key):
        self._app = app
        self._key = b"Bearer " + key.encode("ascii")

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http":
            headers = scope.get("headers", ())
            auth = [v for k, v in headers if k.lower() == b"authorization"]
            if (
                len(auth) != 1
                or not hmac.compare_digest(auth[0], self._key)
                or any(k.lower() == b"origin" for k, _ in headers)
            ):
                await PlainTextResponse("Access denied", 401, headers={"Cache-Control": "no-store"})(
                    scope, receive, send
                )
                return
            scope = {**scope, "headers": [(k, v) for k, v in headers if k.lower() != b"authorization"]}
        await self._app(scope, receive, send)


def build(config: Config, session: str, bridge_key: str):
    if (
        not re.fullmatch(r"[A-Za-z0-9._~-]{20,512}", session)
        or not re.fullmatch(r"[A-Za-z0-9_-]{32,256}", bridge_key)
        or hmac.compare_digest(session, bridge_key)
    ):
        raise ValueError("Provide an independent bridge key and a source session.")
    config = config.model_copy(deep=True)
    server = FastMCP(
        "Enterprise status", host="127.0.0.1", log_level="WARNING", json_response=True, stateless_http=True
    )

    @server.tool(
        annotations=ToolAnnotations(
            readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False
        )
    )
    def business_status(alias: Alias) -> Status:
        """Read one published alias. The result is a current status, not an approval or posting receipt."""
        try:
            return read(config, session, alias)
        except (httpx.HTTPError, ValueError, KeyError, TypeError, RecursionError, OverflowError):
            pass
        # Raise outside the exception context so upstream payloads stay out of MCP diagnostics.
        raise ValueError("Status unavailable. Check the published reference and current access.")

    return _LocalGate(server.streamable_http_app(), bridge_key)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("config", type=Path)
    parser.add_argument("--port", type=int, default=8785)
    args = parser.parse_args()
    try:
        config = Config.model_validate(json.loads(args.config.read_bytes(), object_pairs_hook=_strict_object))
        if not 1 <= args.port <= 65535 or args.port == urlsplit(config.origin).port:
            raise ValueError("Invalid bridge port.")
        app = build(config, os.environ.pop("HIVE_STATUS_SESSION", ""), os.environ.pop("HIVE_STATUS_KEY", ""))
    except (OSError, TypeError, ValueError, ValidationError):
        print("Check configuration, port and distinct credentials.", file=sys.stderr)
        return 2
    uvicorn.run(
        app,
        host="127.0.0.1",
        port=args.port,
        access_log=False,
        proxy_headers=False,
        ws="none",
        log_level="warning",
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
