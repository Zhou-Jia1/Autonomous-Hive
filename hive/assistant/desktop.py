"""Independent, owner-bound Docker desktops with live authority and exclusive input.

Only this backend invokes Docker. The execution image has no host socket, platform
session, model credential or general host directory mount.
"""

from __future__ import annotations

import asyncio
import hashlib
import ipaddress
import json
import logging
import os
import re
import secrets
import socket
import subprocess
import threading
import time
from datetime import datetime
from pathlib import Path
from urllib.parse import urlsplit

import httpx

from hive.store import AccessError, ConflictError, NotFoundError
from hive.web import host_matches

from .service import grant_digest, stable

DESKTOPS = "assistant_desktops"
COMMANDS = "assistant_desktop_commands"
LIVE = {"starting", "running"}
INPUT = {"browser.navigate", "terminal.exec", "desktop.click", "desktop.type", "desktop.key"}
ACTIONS = INPUT | {"screen.capture", "browser.state"}
BASE = "/api/platform/v1/ai/desktops"
logger = logging.getLogger(__name__)


class DesktopUnavailable(RuntimeError):
    pass


class DockerDesktopDriver:
    def __init__(self, image=None):
        self.image = image or os.environ.get(
            "HIVE_ASSISTANT_DESKTOP_IMAGE", "hive-assistant-desktop:20261129"
        )
        self.executable = os.environ.get("HIVE_ASSISTANT_DOCKER", "docker")

    def cli(self, *arguments, timeout=20):
        try:
            result = subprocess.run(
                [self.executable, *arguments],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=timeout,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired) as error:
            raise DesktopUnavailable("Docker desktop execution is unavailable") from error
        if result.returncode:
            raise DesktopUnavailable(result.stderr.strip()[:1000] or "Docker command failed")
        return result.stdout.strip()

    def available(self):
        if os.environ.get("HIVE_ASSISTANT_DESKTOP_ENABLED", "1").lower() not in {"1", "true", "yes"}:
            return False, "Desktop execution is disabled by configuration"
        try:
            self.cli("image", "inspect", self.image, timeout=8)
            return True, None
        except DesktopUnavailable:
            return (
                False,
                "Build the independent assistant desktop image and start Docker to enable this capability",
            )

    def inspect(self, name):
        try:
            return json.loads(self.cli("inspect", name))[0]
        except DesktopUnavailable as error:
            if re.search(r"no such (?:object|container)", str(error), flags=re.IGNORECASE):
                return None
            raise

    def create(self, row, workspace, token, instance):
        args = [
            "run",
            "--detach",
            "--init",
            "--name",
            row["container_name"],
            "--label",
            "hive.assistant.desktop=" + row["id"],
            "--label",
            "hive.assistant.instance=" + instance,
            "--label",
            "hive.assistant.tenant=" + row["tenant_id"],
            "--label",
            "hive.assistant.owner=" + row["owner_id"],
            "--cap-drop=ALL",
            "--security-opt=no-new-privileges:true",
            "--read-only",
            "--user=10001:10001",
            "--memory=1536m",
            "--memory-swap=1536m",
            "--cpus=1.5",
            "--pids-limit=256",
            "--shm-size=256m",
            "--tmpfs",
            "/tmp:rw,nosuid,nodev,size=768m,mode=1777",
            "--tmpfs",
            "/home/desktop:rw,nosuid,nodev,size=128m,uid=10001,gid=10001",
            "--workdir=/workspace",
            "--mount",
            "type=bind,source=" + str(workspace) + ",target=/workspace",
            "--publish",
            "127.0.0.1::8765",
            "--publish",
            "127.0.0.1::5900",
            "--publish",
            "127.0.0.1::5901",
            "--env",
            "HIVE_DESKTOP_AGENT_TOKEN=" + token,
            "--env",
            "HTTP_PROXY=",
            "--env",
            "HTTPS_PROXY=",
            "--env",
            "ALL_PROXY=",
            "--log-opt=max-size=5m",
            "--log-opt=max-file=2",
            self.image,
        ]
        self.cli(*args, timeout=45)
        return self.inspect(row["container_name"])

    def remove(self, name):
        self.cli("rm", "--force", name, timeout=20)

    def request(self, row, token, path, body=None, *, raw=False):
        with httpx.Client(timeout=8, trust_env=False) as client:
            response = client.request(
                "GET" if body is None else "POST",
                row["agent_url"] + path,
                json=body,
                headers={"Authorization": "Bearer " + token},
            )
            response.raise_for_status()
            return (response.content, response.headers.get("content-type")) if raw else response.json()


class AssistantDesktop:
    def __init__(self, service, *, driver=None):
        self.service, self.store = service, service.store
        self.driver = driver or DockerDesktopDriver()
        self.root = (Path(service.data_dir) / "assistant-desktops").resolve()
        self.instance = hashlib.sha256(str(Path(service.data_dir).resolve()).encode()).hexdigest()[:24]
        self._capabilities = {}
        self._stop = threading.Event()
        self._thread = None
        self._locks = {}
        self._mutex = threading.RLock()

    def start(self):
        with self._mutex:
            if self._thread is None or not self._thread.is_alive():
                self._stop.clear()
                self._thread = threading.Thread(target=self._watch, name="assistant-desktops", daemon=True)
                self._thread.start()

    def shutdown(self):
        self._stop.set()
        if self._thread and self._thread is not threading.current_thread():
            self._thread.join(timeout=5)
        # Desktops intentionally stop with their backend: capabilities and credentials
        # cannot outlive the server that enforces current authorization.
        for row in self.store.system_query(DESKTOPS, limit=5000):
            if row.get("status") in LIVE and row.get("instance") == self.instance:
                self._terminate(row, "closed", "Desktop backend stopped")

    def _owned(self, actor, identifier, *, c=None):
        row = (
            self.store._get(c, DESKTOPS, identifier, actor)
            if c is not None
            else self.store.get(DESKTOPS, identifier, actor)
        )
        if row["owner_id"] != actor.user_id or row["instance"] != self.instance:
            raise NotFoundError("Desktop does not exist")
        return row

    def _authority(self, actor, row, *, c=None, tool=None):
        session = self.service.get_session(actor, row["session_id"], c=c)
        self.service.authorize_session(actor, session, c=c)
        if session.get("status") != "active":
            raise AccessError("Desktop session is no longer active")
        profile = self.service.get_assistant(actor, session["assistant_id"], c=c)
        if not profile.get("enabled", True):
            raise AccessError("Desktop assistant is disabled")
        grant = self.service._grant(actor, session["grant_id"], c=c)
        if row.get("grant_digest") and row["grant_digest"] != grant_digest(grant):
            raise AccessError("Desktop authorization changed; open a new desktop")
        tools = grant.get("tools", [])
        if "assistant.desktop" not in tools and "*" not in tools:
            raise AccessError("This session requires the assistant.desktop tool grant")
        # Generic GUI input can open a shell through xterm or the window manager,
        # so it belongs to the same explicit terminal authority as shell commands.
        if (
            (tool == "terminal.exec" or tool and tool.startswith("desktop."))
            and "assistant.desktop.terminal" not in tools
            and "*" not in tools
        ):
            raise AccessError("Terminal requires the explicit assistant.desktop.terminal tool grant")
        profile_tools = profile.get("tools", [])
        if profile_tools and not ({"assistant.desktop", "*"} & set(profile_tools)):
            raise AccessError("This assistant configuration does not include desktop execution")
        if (
            profile_tools
            and (tool == "terminal.exec" or tool and tool.startswith("desktop."))
            and not ({"assistant.desktop.terminal", "*"} & set(profile_tools))
        ):
            raise AccessError("This assistant configuration does not include terminal control")
        if row.get("task_id"):
            task = (
                self.store._get(c, "tasks", row["task_id"], actor)
                if c is not None
                else self.store.get("tasks", row["task_id"], actor)
            )
            if task["owner_id"] != actor.user_id or task.get("assistant_session_id") != session["id"]:
                raise AccessError("Desktop task must belong to its current assistant session")
            if task.get("status") not in {
                "queued",
                "running",
                "waiting_external",
                "waiting_children",
            } or task.get("cancel_requested"):
                raise AccessError("Desktop task was cancelled or finished")
        return {
            **grant,
            "desktop_terminal_allowed": not profile_tools
            or bool({"assistant.desktop.terminal", "*"} & set(profile_tools)),
        }

    def _public(self, row, grant=None):
        result = {
            k: row.get(k)
            for k in (
                "id",
                "session_id",
                "task_id",
                "status",
                "version",
                "created_at",
                "updated_at",
                "error",
                "lease",
            )
        }
        if result["lease"] and result["lease"]["expires_at"] <= time.time():
            result["lease"] = None
        capabilities = list(row.get("capabilities", [])) if row["status"] == "running" else []
        if (
            grant is None
            or not grant.get("desktop_terminal_allowed", True)
            or not ({"*", "assistant.desktop.terminal"} & set(grant.get("tools", [])))
        ):
            capabilities = [
                name for name in capabilities if name != "terminal.exec" and not name.startswith("desktop.")
            ]
        return {**result, "capabilities": capabilities, "view_only": not bool(result["lease"])}

    def list(self, actor, session_id=None):
        if session_id:
            self.service.get_session(actor, session_id)
        items = []
        for row in self.store.query(DESKTOPS, actor, limit=1000, order_by=[("created_at", "desc")]):
            if (
                row["owner_id"] != actor.user_id
                or row.get("instance") != self.instance
                or session_id
                and row["session_id"] != session_id
            ):
                continue
            try:
                grant = self._authority(actor, row)
                items.append(self._public(row, grant))
            except (AccessError, NotFoundError):
                continue
        available, reason = self.driver.available()
        return {"items": items, "available": available, "reason": reason}

    def get(self, actor, identifier):
        row = self._owned(actor, identifier)
        grant = self._authority(actor, row)
        if row["status"] == "running":
            try:
                self._container(row)
            except DesktopUnavailable as error:
                row = self._terminate(row, "failed", str(error))
        return self._public(row, grant)

    def _workspace(self, row):
        path = self.root / stable(row["tenant_id"])[:24] / stable(row["owner_id"])[:24] / row["id"]
        if not path.resolve().is_relative_to(self.root) or any(
            parent.is_symlink() for parent in [path, *path.parents] if parent != self.root.parent
        ):
            raise AccessError("Desktop workspace boundary is invalid")
        path.mkdir(parents=True, exist_ok=True)
        path.chmod(0o777)
        return path

    @staticmethod
    def _key(key):
        if not isinstance(key, str) or not key.strip() or len(key) > 200:
            raise ValueError("Provide an Idempotency-Key of 1-200 characters")
        return key

    def create(self, actor, body, key):
        if set(body) - {"session_id", "task_id"} or not body.get("session_id"):
            raise ValueError("Desktop creation requires session_id and optional task_id")
        self._key(key)
        identifier = stable("desktop", actor.tenant_id, actor.user_id, key)
        available, reason = self.driver.available()
        if not available:
            raise DesktopUnavailable(reason)
        with self.store._transaction() as c:
            self.service.lock(c, actor, "desktop:" + identifier)
            row_data = {"session_id": body["session_id"], "task_id": body.get("task_id")}
            grant = self._authority(actor, row_data, c=c)
            old = c.execute(
                "SELECT * FROM documents WHERE kind=? AND id=?", (DESKTOPS, identifier)
            ).fetchone()
            if old:
                row = self._owned(actor, identifier, c=c)
                if any(row[k] != row_data[k] for k in row_data):
                    raise ConflictError("This key is bound to another desktop request")
                return self._public(row, grant)
            live = self.service._rows(c, actor, DESKTOPS, session_id=body["session_id"])
            if any(item["status"] in LIVE for item in live):
                raise ConflictError("This session already has an active desktop")
            token = secrets.token_urlsafe(32)
            row = self.store._create(
                c,
                DESKTOPS,
                {
                    "session_id": row_data["session_id"],
                    "status": "starting",
                    "instance": self.instance,
                    "container_name": "hive-assistant-" + identifier[:24],
                    "grant_digest": grant_digest(grant),
                    "agent_token": self.service.vault.seal(token),
                    "capabilities": [],
                    "lease": None,
                    "epoch": 0,
                    "policy_pins": {},
                    "error": None,
                },
                actor,
                "private",
                body.get("task_id"),
                identifier,
            )
        self.start()
        try:
            info = self.driver.create(row, self._workspace(row), token, self.instance)
            self._verify(row, info)
            ports = info["NetworkSettings"]["Ports"]
            values = {
                "agent_url": "http://127.0.0.1:" + ports["8765/tcp"][0]["HostPort"],
                "control_port": int(ports["5900/tcp"][0]["HostPort"]),
                "view_port": int(ports["5901/tcp"][0]["HostPort"]),
            }
            row = self.store.update(DESKTOPS, identifier, actor, values)
            deadline = time.monotonic() + 35
            while True:
                self._authority(actor, row)
                try:
                    health = self._request(row, "/health")
                    break
                except (httpx.HTTPError, OSError):
                    if time.monotonic() > deadline:
                        raise DesktopUnavailable("The Linux desktop did not become healthy")
                    time.sleep(0.2)
            if not health.get("ready") or health.get("uid") != 10001:
                raise DesktopUnavailable("Execution desktop health check failed")
            row = self.store.update(
                DESKTOPS,
                identifier,
                actor,
                {"status": "running", "capabilities": sorted(set(health["capabilities"]) & ACTIONS)},
            )
            self._heartbeat(row, grant)
            return self._public(row, grant)
        except Exception as error:
            self._terminate(row, "failed", str(error))
            raise

    def _verify(self, row, info):
        labels = info.get("Config", {}).get("Labels", {}) if info else {}
        required = {
            "hive.assistant.desktop": row["id"],
            "hive.assistant.instance": self.instance,
            "hive.assistant.tenant": row["tenant_id"],
            "hive.assistant.owner": row["owner_id"],
        }
        if not info or any(labels.get(k) != v for k, v in required.items()):
            raise DesktopUnavailable("Desktop container ownership could not be verified")
        return info

    def _container(self, row):
        info = self._verify(row, self.driver.inspect(row["container_name"]))
        if not info["State"]["Running"]:
            raise DesktopUnavailable("Desktop container is no longer running")
        return info

    def _request(self, row, path, body=None, **kwargs):
        return self.driver.request(row, self.service.vault.open(row["agent_token"]), path, body, **kwargs)

    def _heartbeat(self, row, grant):
        self._request(
            row,
            "/policy",
            {
                "domains": grant.get("domains", []),
                "pins": row.get("policy_pins", {}),
                "allow_private_network": grant.get("allow_private_network", False),
                "expires_at": time.time() + 5,
                "policy_version": row["version"],
            },
        )

    def _terminate(self, row, status, error=None):
        try:
            info = self.driver.inspect(row["container_name"])
            if info:
                self._verify(row, info)
                self.driver.remove(row["container_name"])
        except DesktopUnavailable as failure:
            # Never remove an unowned container. A failed Docker call remains visible
            # as cleanup_pending and is retried by the background monitor.
            message = str(failure)[:1000]
            return self.store.system_mutate(
                DESKTOPS,
                row["id"],
                row["tenant_id"],
                lambda _: {"status": "revoked", "lease": None, "cleanup_pending": True, "error": message},
            )
        self._capabilities = {k: v for k, v in self._capabilities.items() if v["desktop_id"] != row["id"]}
        for command in self.store.system_query(
            COMMANDS,
            tenant_id=row["tenant_id"],
            filters={"desktop_id": row["id"], "status": "running"},
            limit=5000,
        ):
            self.store.system_mutate(
                COMMANDS,
                command["id"],
                row["tenant_id"],
                lambda _: {
                    "status": "outcome_unknown",
                    "error": "Desktop stopped before a durable process receipt was received",
                },
            )
        return self.store.system_mutate(
            DESKTOPS,
            row["id"],
            row["tenant_id"],
            lambda current: {
                "status": status,
                "lease": None,
                "epoch": current["epoch"] + 1,
                "cleanup_pending": False,
                "capabilities": [],
                "error": error[:1000] if error else None,
            },
        )

    def close(self, actor, identifier):
        # Owner can always clean up their own container, including after grant revoke.
        row = self._owned(actor, identifier)
        return self._public(self._terminate(row, "closed"))

    def _watch(self):
        while not self._stop.wait(1):
            try:
                rows = self.store.system_query(DESKTOPS, limit=5000)
                for row in rows:
                    if (
                        row.get("instance") != self.instance
                        or row.get("status") not in LIVE
                        and not row.get("cleanup_pending")
                    ):
                        continue
                    if row.get("cleanup_pending"):
                        self._terminate(row, "revoked", row.get("error"))
                        continue
                    try:
                        actor = self.store.principal(row["owner_id"])
                        grant = self._authority(actor, row)
                        if (
                            row["status"] == "starting"
                            and time.time() - datetime.fromisoformat(row["created_at"]).timestamp() > 90
                        ):
                            self._terminate(row, "failed", "Desktop startup was interrupted")
                            continue
                        if row["status"] == "running":
                            self._container(row)
                            health = self._request(row, "/health")
                            if not health.get("ready"):
                                raise DesktopUnavailable("Desktop screen or browser stopped")
                            self._heartbeat(row, grant)
                    except (
                        AccessError,
                        NotFoundError,
                        ConflictError,
                        DesktopUnavailable,
                        httpx.HTTPError,
                    ) as error:
                        self._terminate(row, "revoked", str(error))
            except Exception:
                # A transient store outage does not renew the in-container watchdog.
                logger.exception("Desktop authority monitor could not renew its execution heartbeat")

    def takeover(self, actor, identifier, body, key):
        self._key(key)
        if set(body) - {"ttl_seconds"} or isinstance(body.get("ttl_seconds"), bool):
            raise ValueError("Takeover accepts ttl_seconds (15-300)")
        ttl = body.get("ttl_seconds", 120)
        if not isinstance(ttl, int) or not 15 <= ttl <= 300:
            raise ValueError("Control leases last 15-300 seconds")
        with self.store._transaction() as c:
            self.service.lock(c, actor, "desktop:" + identifier)
            row = self._owned(actor, identifier, c=c)
            self._authority(actor, row, c=c, tool="terminal.exec")
            if row["status"] != "running":
                raise ConflictError("Desktop is not running")
            lease_id = stable(identifier, "human", key)
            if (
                row.get("lease")
                and row["lease"]["id"] == lease_id
                and row["lease"].get("state", "active") == "active"
            ):
                return row["lease"]
            lease = {"id": lease_id, "holder": "human", "expires_at": time.time() + ttl, "state": "pending"}
            row = self.store._update(c, row, actor, {"lease": lease, "epoch": row["epoch"] + 1})
        # Fence new automated input first, then wait for the container to acknowledge
        # cancellation before granting a human an input-capable VNC connection.
        try:
            for command in self.store.query(COMMANDS, actor, limit=1000):
                if (
                    command["desktop_id"] == identifier
                    and command["status"] == "running"
                    and command["action"] in INPUT
                ):
                    response = self._request(row, "/cancel/" + command["id"], {})
                    if not response.get("cancelled"):
                        raise ConflictError("Desktop input cancellation could not be confirmed")
        except (httpx.HTTPError, OSError) as error:
            raise ConflictError(
                "Wait for the current desktop operation to stop before taking control"
            ) from error
        with self.store._transaction() as c:
            self.service.lock(c, actor, "desktop:" + identifier)
            current = self._owned(actor, identifier, c=c)
            self._authority(actor, current, c=c, tool="terminal.exec")
            if (
                current["epoch"] != row["epoch"]
                or not current.get("lease")
                or current["lease"]["id"] != lease_id
            ):
                raise ConflictError("Control lease changed while input was stopping")
            lease = {**lease, "state": "active"}
            self.store._update(c, current, actor, {"lease": lease})
        return lease

    def release(self, actor, identifier, lease_id):
        with self.store._transaction() as c:
            self.service.lock(c, actor, "desktop:" + identifier)
            row = self._owned(actor, identifier, c=c)
            self._authority(actor, row, c=c)
            if row.get("lease") and row["lease"]["id"] != lease_id:
                raise ConflictError("Control lease changed")
            self.store._update(c, row, actor, {"lease": None, "epoch": row["epoch"] + 1})
        return {"released": True}

    def _control(self, row, lease_id):
        lease = row.get("lease")
        live = bool(lease and lease["expires_at"] > time.time())
        if lease_id:
            if not live or lease["id"] != lease_id or lease.get("state", "active") != "active":
                raise ConflictError("Human control lease expired or was replaced")
        elif live:
            raise ConflictError("Human takeover has paused automated desktop input")

    def view(self, actor, identifier):
        row = self._owned(actor, identifier)
        self._authority(actor, row)
        if row["status"] != "running":
            raise ConflictError("Desktop is not running")
        self._container(row)
        token = secrets.token_urlsafe(32)
        lease = row.get("lease")
        lease_id = (
            lease["id"]
            if lease and lease["expires_at"] > time.time() and lease.get("state", "active") == "active"
            else None
        )
        if lease_id:
            self._authority(actor, row, tool="terminal.exec")
        expires = min(time.time() + 300, lease["expires_at"]) if lease_id else time.time() + 300
        with self._mutex:
            self._capabilities = {
                k: v for k, v in self._capabilities.items() if v["expires_at"] > time.time()
            }
            self._capabilities[hashlib.sha256(token.encode()).hexdigest()] = {
                "desktop_id": identifier,
                "tenant_id": actor.tenant_id,
                "owner_id": actor.user_id,
                "expires_at": expires,
                "lease_id": lease_id,
            }
        return {
            "url": BASE + "/" + identifier + "/viewer?token=" + token,
            "expires_at": expires,
            "view_only": not bool(lease_id),
        }

    def channel(self, actor, identifier, token):
        capability = self._capabilities.get(hashlib.sha256((token or "").encode()).hexdigest())
        if (
            not capability
            or capability["expires_at"] <= time.time()
            or capability["desktop_id"] != identifier
            or capability["owner_id"] != actor.user_id
            or capability["tenant_id"] != actor.tenant_id
        ):
            raise AccessError("Desktop view capability is invalid or expired")
        row = self._owned(actor, identifier)
        self._authority(actor, row, tool="terminal.exec" if capability["lease_id"] else None)
        if row["status"] != "running":
            raise AccessError("Desktop is closed")
        if capability["lease_id"]:
            self._control(row, capability["lease_id"])
        return row, capability

    def asset(self, actor, identifier, token, path):
        row, _ = self.channel(actor, identifier, token)
        if not re.fullmatch(r"[a-zA-Z0-9_./-]+", path) or ".." in path.split("/"):
            raise ValueError("Invalid viewer asset path")
        return self._request(row, "/assets/" + path, raw=True)

    @staticmethod
    def _arguments(action, arguments):
        if not isinstance(arguments, dict):
            raise ValueError("Command arguments must be an object")  # noqa: TRY004 - HTTP validation contract
        allowed = {
            "browser.navigate": {"url"},
            "browser.state": set(),
            "screen.capture": set(),
            "terminal.exec": {"command", "timeout_seconds"},
            "desktop.click": {"x", "y", "button"},
            "desktop.type": {"text"},
            "desktop.key": {"key"},
        }[action]
        if set(arguments) - allowed:
            raise ValueError("Command contains unknown arguments")
        if action == "terminal.exec":
            if not isinstance(arguments.get("command"), str) or not 1 <= len(arguments["command"]) <= 30000:
                raise ValueError("Terminal command must contain 1-30000 characters")
            timeout = arguments.get("timeout_seconds", 30)
            if type(timeout) is not int or not 1 <= timeout <= 120:
                raise ValueError("Terminal timeout must be 1-120 seconds")
        if action == "desktop.click" and (
            any(
                type(arguments.get(k)) is not int or not 0 <= arguments[k] < bound
                for k, bound in (("x", 1280), ("y", 800))
            )
            or arguments.get("button", 1) not in (1, 2, 3)
        ):
            raise ValueError("Click coordinates or button are invalid")
        if action == "desktop.type" and (
            not isinstance(arguments.get("text"), str) or len(arguments["text"]) > 10000
        ):
            raise ValueError("Desktop text is invalid")
        if action == "desktop.key" and (
            not isinstance(arguments.get("key"), str)
            or not re.fullmatch(r"[A-Za-z0-9_+ -]{1,100}", arguments["key"])
        ):
            raise ValueError("Desktop key is invalid")

    async def _checked_ip(self, host, port, allow_private):
        tools = self.service.runtime.tools
        try:
            return await tools.checked_ip(host, port, allow_private)
        except Exception:
            if allow_private:
                raise
            try:
                ipaddress.ip_address(host)
            except ValueError:
                pass
            else:
                raise
            addresses = await asyncio.to_thread(socket.getaddrinfo, host, port, type=socket.SOCK_STREAM)
            ips = [ipaddress.ip_address(item[4][0]) for item in addresses]
            synthetic = (ipaddress.ip_network("198.18.0.0/15"), ipaddress.ip_network("2001:2::/48"))
            if not ips or not all(
                any(ip.version == network.version and ip in network for network in synthetic) for ip in ips
            ):
                raise
            # Match the existing tool's authenticated public-DNS fallback when the
            # local DNS proxy emits both IPv4 and IPv6 benchmark-range answers.
            public = await tools.public_dns(host)
            if not public or any(not ipaddress.ip_address(item).is_global for item in public):
                raise AccessError("Public DNS did not confirm a public destination")
            return public[0]

    def command(self, actor, identifier, body, key):
        self._key(key)
        action, arguments = body.get("action"), body.get("arguments", {})
        if set(body) - {"action", "arguments", "lease_id"} or action not in ACTIONS:
            raise ValueError("Unsupported desktop command")
        self._arguments(action, arguments)
        command_id = stable("desktop-command", identifier, key)
        with self._mutex:
            lock = self._locks.setdefault(identifier, threading.Lock())
        if not lock.acquire(blocking=False):
            raise ConflictError("A desktop operation is already running")
        try:
            with self.store._transaction() as c:
                self.service.lock(c, actor, "desktop:" + identifier)
                row = self._owned(actor, identifier, c=c)
                grant = self._authority(actor, row, c=c, tool=action)
                if row["status"] != "running":
                    raise ConflictError("Desktop is not running")
                if action in INPUT:
                    self._control(row, body.get("lease_id"))
                old = c.execute(
                    "SELECT * FROM documents WHERE kind=? AND id=?", (COMMANDS, command_id)
                ).fetchone()
                if old:
                    receipt = self.store._document(old)
                    if receipt["fingerprint"] != stable(body):
                        raise ConflictError("Command key was used for different arguments")
                    return self._receipt(receipt)
                if any(
                    item["status"] == "running"
                    for item in self.service._rows(c, actor, COMMANDS, desktop_id=identifier)
                ):
                    raise ConflictError("A desktop operation is already running")
                receipt = self.store._create(
                    c,
                    COMMANDS,
                    {
                        "desktop_id": identifier,
                        "session_id": row["session_id"],
                        "action": action,
                        "fingerprint": stable(body),
                        "status": "running",
                        "result": None,
                        "error": None,
                    },
                    actor,
                    "private",
                    row.get("task_id"),
                    command_id,
                )
            dispatched = False
            try:
                self._container(row)
                if action == "browser.navigate":
                    url = arguments.get("url")
                    parsed = urlsplit(url) if isinstance(url, str) else None
                    if (
                        not parsed
                        or parsed.scheme not in {"http", "https"}
                        or not parsed.hostname
                        or parsed.username
                        or parsed.password
                        or parsed.port not in (None, 80, 443)
                    ):
                        raise ValueError("Browser requires a plain HTTP(S) URL on port 80 or 443")
                    if not any(host_matches(parsed.hostname, domain) for domain in grant.get("domains", [])):
                        raise AccessError("Browser destination is outside the current domain grant")
                    # Reuse the actual tool public-DNS check, including its synthetic-DNS
                    # fallback, and pin Chromium's proxy connection to that checked IP.
                    address = asyncio.run(
                        self._checked_ip(
                            parsed.hostname,
                            parsed.port or (443 if parsed.scheme == "https" else 80),
                            grant.get("allow_private_network", False),
                        )
                    )
                    row = self.store.update(
                        DESKTOPS,
                        identifier,
                        actor,
                        {"policy_pins": {**row.get("policy_pins", {}), parsed.hostname: address}},
                    )
                self._authority(actor, row, tool=action)
                self._heartbeat(row, grant)
                self._request(row, "/execute", {"id": command_id, "action": action, "arguments": arguments})
                dispatched = True
                deadline = time.monotonic() + 135
                while True:
                    current = self._owned(actor, identifier)
                    self._authority(actor, current, tool=action)
                    if current["status"] != "running" or action in INPUT and current["epoch"] != row["epoch"]:
                        raise ConflictError("Desktop input was superseded or stopped")
                    if action in INPUT:
                        self._control(current, body.get("lease_id"))
                    result = self._request(row, "/jobs/" + command_id)
                    if result["status"] != "running":
                        receipt = self.store.system_mutate(
                            COMMANDS,
                            command_id,
                            row["tenant_id"],
                            lambda _, result=result: {
                                "status": result["status"],
                                "result": result.get("result"),
                                "error": result.get("error"),
                            },
                        )
                        return self._receipt(receipt)
                    if time.monotonic() > deadline:
                        raise TimeoutError(
                            "Desktop command response timed out; reconcile before a new operation"
                        )
                    time.sleep(0.15)
            except Exception as error:  # noqa: BLE001 - durable receipt records all execution outcomes
                if dispatched:
                    try:
                        self._request(row, "/cancel/" + command_id, {})
                    except (OSError, httpx.HTTPError, DesktopUnavailable):
                        logger.warning("Desktop cancellation acknowledgement unavailable for %s", command_id)
                status = (
                    "cancelled"
                    if isinstance(error, (AccessError, ConflictError, NotFoundError))
                    else "outcome_unknown"
                    if dispatched
                    else "failed"
                )
                message = str(error)[:1000]
                receipt = self.store.system_mutate(
                    COMMANDS, command_id, row["tenant_id"], lambda _: {"status": status, "error": message}
                )
                return self._receipt(receipt)
        finally:
            lock.release()

    @staticmethod
    def _receipt(row):
        return {
            key: row.get(key)
            for key in (
                "id",
                "desktop_id",
                "session_id",
                "action",
                "status",
                "result",
                "error",
                "created_at",
                "updated_at",
            )
        }

    def commands(self, actor, identifier, command_id=None):
        row = self._owned(actor, identifier)
        self._authority(actor, row)
        if command_id:
            receipt = self.store.get(COMMANDS, command_id, actor)
            if receipt["desktop_id"] != identifier or receipt["owner_id"] != actor.user_id:
                raise NotFoundError("Desktop command does not exist")
            return self._receipt(receipt)
        return {
            "items": [
                self._receipt(item)
                for item in self.store.query(COMMANDS, actor, limit=1000)
                if item["desktop_id"] == identifier and item["owner_id"] == actor.user_id
            ]
        }
