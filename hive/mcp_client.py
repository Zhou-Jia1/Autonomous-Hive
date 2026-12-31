"""Scoped MCP sessions and real SDK transports. No host command execution fallback."""

import asyncio
import hashlib
import json
import os
import re
import shutil
import tempfile
import time
from contextlib import AsyncExitStack
from datetime import timedelta
from pathlib import Path

import httpx
from jsonschema import ValidationError, validate
from mcp import ClientSession, StdioServerParameters
from mcp.client.sse import sse_client
from mcp.client.stdio import stdio_client
from mcp.client.streamable_http import streamable_http_client

from hive.models import MCPToolSchema
from hive.store import AccessError, NotFoundError


class MCPError(RuntimeError):
    def __init__(self, message, uncertain=True, result=None):
        super().__init__(message)
        self.uncertain = uncertain
        self.result = result


def tool_allowed(name, patterns):
    return any(
        pattern == "*"
        or name == pattern
        or (pattern == "coding.*" and name.startswith("coding."))
        or (pattern == "security.*" and name.startswith("security."))
        or (pattern.startswith("mcp.") and pattern.endswith(".*") and name.startswith(pattern[:-1]))
        for pattern in patterns
    )



def mode_allowed(task, server):
    """Colony missions inherit access wherever autonomous ("hive") execution is allowed."""
    modes = server.get("modes", [])
    return task["mode"] in modes or (task["mode"] == "colony" and "hive" in modes)


def stage(task):
    return (
        "verifier"
        if task.get("is_verifier")
        else "diagnostic"
        if task.get("is_diagnostic")
        else "workflow"
        if task.get("is_workflow_step")
        else "worker"
    )


def alias(server_id, name):
    safe = re.sub(r"[^a-zA-Z0-9_.-]", "_", name)[:64]
    return f"mcp.{server_id}.{safe}-{hashlib.sha256(name.encode()).hexdigest()[:8]}"


def redact(value, secrets):
    if isinstance(value, str):
        for group in secrets.values():
            for secret in group.values():
                if len(secret) >= 4:
                    value = value.replace(secret, "[REDACTED]")
                    if secret.lower().startswith("bearer "):
                        value = value.replace(secret[7:], "[REDACTED]")
        return value
    if isinstance(value, list):
        return [redact(item, secrets) for item in value]
    if isinstance(value, dict):
        return {key: redact(item, secrets) for key, item in value.items()}
    return value


def failure_message(error):
    pending = [error]
    while pending:
        item = pending.pop(0)
        if isinstance(item, MCPError):
            return str(item)
        if isinstance(item, httpx.HTTPStatusError):
            return f"MCP server returned HTTP {item.response.status_code}. Check the URL, authentication and service status."
        if isinstance(item, (TimeoutError, httpx.TimeoutException)):
            return "MCP request timed out. Check the service or verify the outcome."
        pending.extend(getattr(item, "exceptions", []))
    return f"MCP request incomplete ({type(error).__name__}). Check the service or verify the outcome."


class PinnedTransport(httpx.AsyncBaseTransport):
    def __init__(self, url, resolver, allow_private):
        self.origin = httpx.URL(url)
        self.resolver = resolver
        self.allow_private = allow_private
        self.inner = httpx.AsyncHTTPTransport()

    async def handle_async_request(self, request):
        origin = self.origin
        if (request.url.scheme, request.url.host, request.url.port) != (
            origin.scheme,
            origin.host,
            origin.port,
        ):
            raise MCPError("MCP connections and credentials cannot be forwarded across origins.")
        try:
            address = await self.resolver(
                request.url.host,
                request.url.port or (443 if request.url.scheme == "https" else 80),
                self.allow_private,
            )
        except (ValueError, RuntimeError, OSError) as error:
            raise MCPError(
                "MCP address resolution or network access check failed. Confirm the address and explicitly authorize any private service.", uncertain=False
            ) from error
        headers = request.headers.copy()
        headers["Host"] = request.url.netloc.decode()
        pinned = httpx.Request(
            request.method,
            request.url.copy_with(host=address),
            headers=headers,
            stream=request.stream,
            extensions={**request.extensions, "sni_hostname": request.url.host},
        )
        return await self.inner.handle_async_request(pinned)

    async def aclose(self):
        await self.inner.aclose()


class SessionActor:
    """An actor owns SDK cancel scopes; callers never enter or exit another task's context."""

    def __init__(self, gateway, server, namespace, workspace):
        self.gateway, self.server, self.namespace, self.workspace = gateway, server, namespace, workspace
        self.queue = asyncio.Queue()
        self.current = None
        self.ready = asyncio.get_running_loop().create_future()
        self.task = asyncio.create_task(self.run())

    async def request(self, method, arguments=None):
        if self.task.done():
            raise MCPError("MCP session ended. Reconnect to continue.", uncertain=False)
        await asyncio.shield(self.ready)
        future = asyncio.get_running_loop().create_future()
        await self.queue.put((method, arguments, future))
        return await future

    async def run(self):
        try:
            async with AsyncExitStack() as stack:
                reader, writer = await self.gateway.connect(stack, self.server, self.workspace)
                session = await stack.enter_async_context(ClientSession(reader, writer))
                async with asyncio.timeout(self.server.get("timeout_seconds", 60)):
                    await session.initialize()
                self.ready.set_result(True)
                while True:
                    try:
                        method, arguments, future = await asyncio.wait_for(self.queue.get(), timeout=300)
                    except TimeoutError:
                        return
                    if future.cancelled():
                        continue
                    self.current = future
                    try:
                        async with asyncio.timeout(self.server.get("timeout_seconds", 60)):
                            if method == "list":
                                tools, cursor = [], None
                                for _ in range(20):
                                    page = await session.list_tools(cursor=cursor)
                                    tools.extend(page.tools)
                                    cursor = page.nextCursor
                                    if not cursor:
                                        break
                                else:
                                    raise MCPError("MCP tool discovery exceeded the page limit. Reduce the server catalog.")
                                result = tools
                            else:
                                result = await session.call_tool(
                                    arguments[0],
                                    arguments[1],
                                    read_timeout_seconds=timedelta(
                                        seconds=self.server.get("timeout_seconds", 60)
                                    ),
                                )
                        if not future.done():
                            future.set_result(result)
                    except Exception as error:  # noqa: BLE001 - isolate remote protocol failures
                        if not future.done():
                            future.set_exception(MCPError(failure_message(error)))
                        return
        except Exception as error:  # noqa: BLE001 - redact SDK exception groups and credentials
            if not self.ready.done():
                self.ready.set_exception(MCPError(failure_message(error), uncertain=False))
        finally:
            if self.current is not None and not self.current.done():
                self.current.set_exception(MCPError("MCP session closed. Verify the outcome."))
            if not self.ready.done():
                self.ready.set_exception(MCPError("MCP connection closed.", uncertain=False))
            if not self.ready.cancelled():
                self.ready.exception()
            while not self.queue.empty():
                _, _, future = self.queue.get_nowait()
                if not future.done():
                    future.set_exception(MCPError("MCP session closed. Reconnect to continue.", uncertain=False))
            for key, actor in list(self.gateway.actors.items()):
                if actor is self:
                    self.gateway.actors.pop(key, None)


class MCPGateway:
    def __init__(self, store, vault, data_dir, resolver):
        self.store, self.vault, self.data_dir, self.resolver = store, vault, Path(data_dir), resolver
        self.actors = {}

    def definitions(self, principal, task=None):
        definitions = []
        restrictions, current, seen = [], task, set()
        while current and current["id"] not in seen:
            seen.add(current["id"])
            if current.get("mcp_server_ids") is not None:
                restrictions.append(set(current["mcp_server_ids"]))
            current = (
                self.store.get("tasks", current["parent_id"], principal) if current.get("parent_id") else None
            )
        for server in self.store.query("mcp_servers", principal, filters={"enabled": True}, limit=1000):
            if task and (
                not mode_allowed(task, server) or stage(task) not in server.get("stages", [])
            ):
                continue
            if any(server["id"] not in allowed for allowed in restrictions):
                continue
            for tool in server.get("tools", []):
                if server.get("allowed_tools") is not None and tool["name"] not in server["allowed_tools"]:
                    continue
                mapping = server.get("retrieval") or {}
                retrieval_role = next(
                    (role for role in ("search", "read") if mapping.get(role + "_tool") == tool["name"]),
                    None,
                )
                definitions.append(
                    {
                        "name": alias(server["id"], tool["name"]),
                        "description": f"MCP / {server['name']}: {tool.get('description', '')}"[:1800],
                        "input_schema": tool["input_schema"],
                        "output_schema": tool.get("output_schema"),
                        "mcp_server_id": server["id"],
                        "mcp_server_name": server["name"],
                        "mcp_transport": server["transport"],
                        "mcp_tool_name": tool["name"],
                        "server_version": server["version"],
                        # The operator opts into the public, read-only retrieval contract.
                        # Remote annotations or suggestive tool names alone are not authority.
                        "read_only": retrieval_role is not None,
                        "retrieval_role": retrieval_role,
                    }
                )
        return definitions

    def secrets(self, server):
        if not self.vault:
            return {"headers": {}, "env": {}}
        return json.loads(self.vault.open(server["encrypted_secrets"]))

    def stdio_parameters(self, stack, server, workspace, secrets):
        docker = shutil.which("docker")
        if not docker:
            raise MCPError("STDIO MCP requires Docker isolation. Docker CLI is unavailable on this node.")
        workspace.mkdir(parents=True, exist_ok=True)
        args = [
            "run",
            "--rm",
            "-i",
            "--pull=never",
            "--network",
            "none",
            "--read-only",
            "--cap-drop=ALL",
            "--security-opt=no-new-privileges",
            "--pids-limit",
            "128",
            "--memory",
            "512m",
            "--cpus",
            "1",
            "--user",
            f"{os.getuid()}:{os.getgid()}" if hasattr(os, "getuid") else "65534:65534",
            "--tmpfs",
            "/tmp:rw,nosuid,size=128m",
            "-v",
            f"{workspace}:/workspace:rw",
            "-w",
            "/workspace",
        ]
        if secrets.get("env"):
            if any(not re.fullmatch(r"[a-zA-Z_][a-zA-Z0-9_]*", key) for key in secrets["env"]):
                raise MCPError("Invalid MCP environment variable name.", uncertain=False)
            directory = self.data_dir / "mcp-private" / server["tenant_id"] / server["owner_id"]
            directory.mkdir(parents=True, exist_ok=True)
            with tempfile.NamedTemporaryFile(
                mode="w", encoding="utf-8", dir=directory, delete=False
            ) as output:
                path = Path(output.name)
                stack.callback(path.unlink, missing_ok=True)
                os.chmod(path, 0o600)
                for key, value in secrets["env"].items():
                    output.write(f"{key}={value}\n")
            args.extend(["--env-file", str(path)])
        args.extend(
            [
                server.get("image") or os.environ.get("HIVE_EXECUTOR_IMAGE", "hive-executor:local"),
                server["command"],
                *server.get("args", []),
            ]
        )
        trusted_env = {
            key: os.environ[key]
            for key in ("DOCKER_HOST", "DOCKER_CONTEXT", "DOCKER_TLS_VERIFY", "DOCKER_CERT_PATH")
            if key in os.environ
        }
        return StdioServerParameters(command=docker, args=args, env=trusted_env)

    async def connect(self, stack, server, workspace):
        secrets = self.secrets(server)
        if server["transport"] == "stdio":
            parameters = self.stdio_parameters(stack, server, workspace, secrets)
            error_log = await asyncio.to_thread(open, os.devnull, "w", encoding="utf-8")
            stack.enter_context(error_log)
            return await stack.enter_async_context(stdio_client(parameters, errlog=error_log))

        def factory(headers=None, timeout=None, auth=None):
            return httpx.AsyncClient(
                headers=headers,
                timeout=timeout,
                auth=auth,
                trust_env=False,
                follow_redirects=False,
                transport=PinnedTransport(
                    server["url"], self.resolver, server.get("allow_private_network", False)
                ),
            )

        options = {
            "headers": secrets.get("headers", {}),
            "timeout": server.get("timeout_seconds", 60),
            "httpx_client_factory": factory,
            "sse_read_timeout": server.get("timeout_seconds", 60),
        }
        if server["transport"] == "sse":
            return await stack.enter_async_context(sse_client(server["url"], **options))
        client = await stack.enter_async_context(
            factory(
                headers=secrets.get("headers", {}), timeout=httpx.Timeout(server.get("timeout_seconds", 60))
            )
        )
        reader, writer, _ = await stack.enter_async_context(
            streamable_http_client(server["url"], http_client=client)
        )
        return reader, writer

    async def session_request(self, principal, server, namespace, method, arguments=None, workspace=None):
        key = (principal.tenant_id, principal.user_id, namespace, server["id"], server["version"])
        for expired_key, actor in list(self.actors.items()):
            if actor.task.done():
                self.actors.pop(expired_key, None)
        actor = self.actors.get(key)
        if not actor:
            workspace = (
                workspace
                or self.data_dir / "mcp-sandboxes" / principal.tenant_id / principal.user_id / server["id"]
            )
            actor = SessionActor(self, server, namespace, Path(workspace))
            self.actors[key] = actor
        async with asyncio.timeout(server.get("timeout_seconds", 60) + 5):
            return await actor.request(method, arguments)

    async def discover(self, principal, server_id):
        server = await asyncio.to_thread(self.store.get, "mcp_servers", server_id, principal)
        # Check edit authority before starting a service or transmitting its secrets.
        server = await asyncio.to_thread(self.store.update, "mcp_servers", server_id, principal, {})
        try:
            raw = await self.session_request(principal, server, "inspect", "list")
            tools = []
            for item in raw:
                fields = {
                    "name": item.name,
                    "description": item.description or "",
                    "input_schema": item.inputSchema,
                }
                if item.outputSchema is not None:
                    fields["output_schema"] = item.outputSchema
                tools.append(
                    MCPToolSchema.model_validate(redact(fields, self.secrets(server))).model_dump(
                        exclude_none=True
                    )
                )
            return await asyncio.to_thread(
                self.store.update,
                "mcp_servers",
                server_id,
                principal,
                {
                    "tools": tools,
                    "discovery_status": "ready",
                    "last_error": None,
                    "last_checked_at": time.time(),
                },
                expected_version=server["version"],
            )
        except Exception as error:
            message = (
                str(error) if isinstance(error, MCPError) else f"MCP tool discovery failed ({type(error).__name__})."
            )
            try:
                await asyncio.to_thread(
                    self.store.update,
                    "mcp_servers",
                    server_id,
                    principal,
                    {"discovery_status": "error", "last_error": message, "last_checked_at": time.time()},
                    expected_version=server["version"],
                )
            except ValueError:
                pass
            raise MCPError(message) from error

    def validate_call(self, principal, task, grant, definition):
        server = self.store.get("mcp_servers", definition["mcp_server_id"], principal)
        if (
            not server.get("enabled")
            or not mode_allowed(task, server)
            or stage(task) not in server.get("stages", [])
        ):
            raise MCPError("This MCP server is disabled or unavailable during the current worker phase.", uncertain=False)
        if server.get("allow_private_network") and not grant.get("allow_private_network"):
            raise MCPError("This MCP server uses a private network. Allow private access in the task grant.", uncertain=False)
        if not any(item["name"] == definition["name"] for item in self.definitions(principal, task)):
            raise MCPError("This MCP tool is no longer available to the task.", uncertain=False)
        current, seen = task, set()
        while current and current["id"] not in seen:
            seen.add(current["id"])
            if current.get("mcp_server_ids") is not None and server["id"] not in current["mcp_server_ids"]:
                raise MCPError("This worker or its parent task does not have access to the MCP server.", uncertain=False)
            current = (
                self.store.get("tasks", current["parent_id"], principal) if current.get("parent_id") else None
            )
        return server

    async def call(self, principal, task, grant, definition, arguments, workspace):
        server = await asyncio.to_thread(self.validate_call, principal, task, grant, definition)
        result = await self.session_request(
            principal, server, task["id"], "call", (definition["mcp_tool_name"], arguments), workspace
        )
        output = redact(
            result.model_dump(mode="json", by_alias=True, exclude_none=True), self.secrets(server)
        )
        serialized = json.dumps(output, ensure_ascii=False)
        if len(serialized.encode()) > 5_000_000:
            raise MCPError("The MCP response exceeds 5 MB. Reduce the result on the server.")
        output = json.loads(serialized)
        if output.get("isError"):
            raise MCPError("MCP tool failed. Read the failure receipt and try a different approach.", result=output)
        data = output.get("structuredContent")
        if definition.get("output_schema"):
            try:
                validate(data, definition["output_schema"])
            except ValidationError as error:
                raise MCPError(
                    "The MCP response does not match the tool output contract. Check the receipt and change approach.", result=output
                ) from error
        if definition.get("retrieval_role") and isinstance(data, dict) and data.get("ok") is False:
            raise MCPError("The search service returned no verifiable content. Try another source or query.", uncertain=False, result=output)
        return output

    async def close(self):
        actors = list(self.actors.values())
        self.actors.clear()
        for actor in actors:
            actor.task.cancel()
        await asyncio.gather(*(actor.task for actor in actors), return_exceptions=True)

    async def invalidate(self, server_id):
        actors = [actor for key, actor in self.actors.items() if key[3] == server_id]
        self.actors = {key: actor for key, actor in self.actors.items() if key[3] != server_id}
        for actor in actors:
            actor.task.cancel()
        await asyncio.gather(*(actor.task for actor in actors), return_exceptions=True)

    async def release_task(self, task_id):
        actors = [actor for key, actor in self.actors.items() if key[2] == task_id]
        for actor in actors:
            actor.task.cancel()
        await asyncio.gather(*(actor.task for actor in actors), return_exceptions=True)

    async def reap_inactive(self):
        """Release idle worker sessions after completion, suspension or access revocation."""
        candidates = [
            key
            for key, actor in self.actors.items()
            if key[2] != "inspect" and (actor.current is None or actor.current.done())
        ]

        def inactive():
            namespaces = set()
            for key in candidates:
                try:
                    principal = self.store.principal(key[1])
                    task = self.store.get("tasks", key[2], principal)
                    if task["status"] in {"queued", "running"}:
                        continue
                except (AccessError, NotFoundError):
                    pass
                namespaces.add(key[2])
            return namespaces

        for namespace in await asyncio.to_thread(inactive):
            await self.release_task(namespace)
