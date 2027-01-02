"""Owner-bound reverse polling device protocol and a deliberately small executor.

No shell, host desktop, browser automation or arbitrary process execution is granted.
The bundled executor operates only a supplied dedicated workspace and diagnostic echo.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import secrets
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path

from pydantic import Field

from hive.store import AccessError, ConflictError, NotFoundError, Principal, utc_now

from .feature_models import Input, aware

CAPABILITIES = {"diagnostics", "workspace_files"}
ACTIONS = {
    "diagnostics.echo": "diagnostics",
    "workspace.list": "workspace_files",
    "workspace.read": "workspace_files",
    "workspace.write": "workspace_files",
}


class Register(Input):
    name: str = Field(min_length=1, max_length=200)
    capabilities: list[str] = Field(default_factory=lambda: ["diagnostics"], max_length=10)


class Lease(Input):
    version: int = Field(ge=1)
    holder: str = "human"
    ttl_seconds: int = Field(default=60, ge=10, le=300)


class Command(Input):
    session_id: str
    lease_id: str
    action: str
    arguments: dict = Field(default_factory=dict)


class DeviceManager:
    ONLINE_SECONDS = 90
    DELIVERY_SECONDS = 45

    def __init__(self, service):
        self.service = service
        self.store = service.store

    @staticmethod
    def _public(device):
        now = datetime.now(UTC)
        online = (
            not device.get("revoked_at")
            and bool(device.get("last_seen_at"))
            and (now - aware(device["last_seen_at"])).total_seconds() < DeviceManager.ONLINE_SECONDS
        )
        lease = device.get("lease")
        if lease and aware(lease["expires_at"]) <= now:
            lease = None
        return {key: value for key, value in device.items() if key not in {"token_hash", "lease"}} | {
            "online": online,
            "status": "revoked" if device.get("revoked_at") else "online" if online else "offline",
            "capabilities": device.get("active_capabilities", []) if online else [],
            "lease": lease,
            "unavailable_capabilities": ["remote_desktop", "terminal", "browser_automation"],
        }

    def register(self, actor, body, key=None):
        data = Register.model_validate(body).model_dump()
        if set(data["capabilities"]) - CAPABILITIES:
            raise ValueError("This server supports diagnostics and workspace_files only")
        token = secrets.token_urlsafe(48)
        record = {
            "name": data["name"],
            "allowed_capabilities": sorted(set(data["capabilities"])),
            "active_capabilities": [],
            "token_hash": hashlib.sha256(token.encode()).hexdigest(),
            "last_seen_at": None,
            "revoked_at": None,
            "lease": None,
            "authority_version": getattr(actor, "identity_version", None),
        }
        if key:
            device, created = self.store.create_once("assistant_devices", record, actor, key)
            if (
                device["name"] != data["name"]
                or device["allowed_capabilities"] != record["allowed_capabilities"]
            ):
                raise ConflictError("Idempotency key belongs to different device binding")
            if not created:
                # A binding credential is returned once and cannot be recovered from storage.
                return {
                    "device": self._public(device),
                    "token": None,
                    "credential_already_issued": True,
                    "poll_url": f"/api/platform/v1/ai/devices/{device['id']}/channel/poll",
                }
        else:
            device = self.store.create("assistant_devices", record, actor)
        return {
            "device": self._public(device),
            "token": token,
            "poll_url": f"/api/platform/v1/ai/devices/{device['id']}/channel/poll",
        }

    def list(self, actor):
        return [self._public(item) for item in self.store.list("assistant_devices", actor)]

    def _device(self, c, actor, identifier):
        device = self.store._get(c, "assistant_devices", identifier, actor, write=True)
        if device.get("revoked_at"):
            raise AccessError("Device binding is revoked")
        return device

    def _authenticate(self, c, identifier, token):
        from .features import AssistantFeatures

        if not isinstance(token, str) or not 1 <= len(token) <= 256:
            raise AccessError("Device credential is required")
        try:
            device = AssistantFeatures._system_get(c, "assistant_devices", identifier)
        except NotFoundError as error:
            raise AccessError("Device credential is invalid") from error
        if device.get("revoked_at") or not hmac.compare_digest(
            device["token_hash"], hashlib.sha256(token.encode()).hexdigest()
        ):
            raise AccessError("Device credential is invalid or revoked")
        actor = self.store._admit(
            c,
            Principal(
                device["owner_id"],
                device["tenant_id"],
                "",
                "",
                identity_version=device.get("authority_version"),
            ),
        )
        return device, actor

    def revoke(self, actor, identifier, version):
        if isinstance(version, bool) or not isinstance(version, int) or version < 1:
            raise ValueError("Current device version is required")
        with self.store._transaction() as c:
            actor = self.store._admit(c, actor)
            device = self._device(c, actor, identifier)
            return self._public(
                self.store._update(
                    c,
                    device,
                    actor,
                    {
                        "revoked_at": utc_now(),
                        "lease": None,
                        "active_capabilities": [],
                        "token_hash": "revoked",
                    },
                    version,
                )
            )

    def acquire_lease(self, actor, identifier, body):
        data = Lease.model_validate(body).model_dump()
        if data["holder"] not in {"human", "automation"}:
            raise ValueError("Lease holder must be human or automation")
        with self.store._transaction() as c:
            actor = self.store._admit(c, actor)
            device = self._device(c, actor, identifier)
            if not self._public(device)["online"]:
                raise ConflictError("The device must poll before control is available")
            current = device.get("lease")
            if (
                current
                and aware(current["expires_at"]) > datetime.now(UTC)
                and (current["holder"] == "human" or data["holder"] == "automation")
            ):
                raise ConflictError("An active control lease already owns this device")
            lease = {
                "id": uuid.uuid4().hex,
                "holder": data["holder"],
                "owner_id": actor.user_id,
                "expires_at": (datetime.now(UTC) + timedelta(seconds=data["ttl_seconds"])).isoformat(),
            }
            updated = self.store._update(c, device, actor, {"lease": lease}, data["version"])
            return {**lease, "device_version": updated["version"]}

    def release_lease(self, actor, identifier, lease_id):
        with self.store._transaction() as c:
            actor = self.store._admit(c, actor)
            device = self._device(c, actor, identifier)
            if not device.get("lease") or device["lease"]["id"] != lease_id:
                raise ConflictError("Control lease has changed")
            return self._public(self.store._update(c, device, actor, {"lease": None}, device["version"]))

    @staticmethod
    def _validate_action(action, arguments):
        if action not in ACTIONS:
            raise ValueError("Action is not supported by the restricted executor")
        allowed = (
            {"text"}
            if action == "diagnostics.echo"
            else {"path", "content", "expected_sha256"}
            if action == "workspace.write"
            else {"path"}
        )
        if set(arguments) - allowed:
            raise ValueError("Command contains unsupported arguments")
        if action == "diagnostics.echo":
            if not isinstance(arguments.get("text", ""), str) or len(arguments.get("text", "")) > 8000:
                raise ValueError("Diagnostic text must be at most 8000 characters")
        else:
            path = arguments.get("path", "." if action == "workspace.list" else "")
            if not isinstance(path, str) or not path or len(path) > 512 or "\x00" in path:
                raise ValueError("A bounded relative workspace path is required")
            normalized = path.replace("\\", "/")
            if normalized.startswith("/") or ":" in normalized or ".." in normalized.split("/"):
                raise AccessError("Workspace path must stay inside the enrolled workspace")
            if action == "workspace.write":
                if (
                    not isinstance(arguments.get("content"), str)
                    or len(arguments["content"].encode()) > 262144
                ):
                    raise ValueError("Workspace writes require UTF-8 text up to 256 KiB")
                digest = arguments.get("expected_sha256")
                if digest is not None and (not isinstance(digest, str) or len(digest) != 64):
                    raise ValueError("expected_sha256 must identify the previous content")

    def enqueue(self, actor, identifier, body, key=None):
        data = Command.model_validate(body).model_dump()
        self._validate_action(data["action"], data["arguments"])
        session = self.service.get_session(actor, data["session_id"])
        with self.store._transaction() as c:
            actor = self.store._admit(c, actor)
            self.service.authorize_session(actor, session, c=c)
            device = self._device(c, actor, identifier)
            self._control(device, data["lease_id"])
            if ACTIONS[data["action"]] not in self._public(device)["capabilities"]:
                raise ConflictError("Device is offline or does not advertise the required capability")
            command_id = (
                hashlib.sha256(
                    json.dumps(
                        [actor.tenant_id, actor.user_id, identifier, key], separators=(",", ":")
                    ).encode()
                ).hexdigest()
                if key
                else uuid.uuid4().hex
            )
            row = c.execute(
                "SELECT id FROM documents WHERE kind=? AND id=?", ("assistant_device_commands", command_id)
            ).fetchone()
            if row:
                old = self.store._get(c, "assistant_device_commands", command_id, actor)
                if any(old.get(field) != data[field] for field in data):
                    raise ConflictError("Idempotency key belongs to different device command")
                return self._command_public(old)
            command = self.store._create(
                c,
                "assistant_device_commands",
                {
                    **data,
                    "device_id": identifier,
                    "status": "queued",
                    "result": None,
                    "error": None,
                    "delivery_hash": None,
                    "delivery_expires_at": None,
                    "deadline_at": (datetime.now(UTC) + timedelta(minutes=10)).isoformat(),
                },
                actor,
                "private",
                None,
                command_id,
            )
            return self._command_public(command)

    @staticmethod
    def _control(device, lease_id):
        lease = device.get("lease")
        if not lease or lease["id"] != lease_id or aware(lease["expires_at"]) <= datetime.now(UTC):
            raise ConflictError("A current matching control lease is required")

    @staticmethod
    def _command_public(command):
        return {key: value for key, value in command.items() if key != "delivery_hash"}

    def commands(self, actor, identifier):
        self.store.get("assistant_devices", identifier, actor)
        result = []
        for item in self.store.list("assistant_device_commands", actor):
            if item["device_id"] == identifier:
                session = self.service.get_session(actor, item["session_id"])
                self.service.authorize_session(actor, session)
                result.append(self._command_public(item))
        return result

    def poll(self, identifier, token, body):
        if set(body) - {"capabilities"} or not isinstance(body.get("capabilities", []), list):
            raise ValueError("Poll accepts a capabilities list")
        advertised = body.get("capabilities", [])
        if any(not isinstance(item, str) for item in advertised) or set(advertised) - CAPABILITIES:
            raise ValueError("Unsupported device capability")
        now = datetime.now(UTC)
        with self.store._transaction() as c:
            device, actor = self._authenticate(c, identifier, token)
            capabilities = sorted(set(advertised) & set(device["allowed_capabilities"]))
            device = self.store._update(
                c,
                device,
                actor,
                {"last_seen_at": now.isoformat(), "active_capabilities": capabilities},
                device["version"],
            )
            rows = c.execute(
                "SELECT * FROM documents WHERE kind=? AND tenant_id=? AND owner_id=? ORDER BY created_at,id",
                ("assistant_device_commands", actor.tenant_id, actor.user_id),
            ).fetchall()
            deliveries = []
            for row in rows:
                command = self.store._document(row)
                if command["device_id"] != identifier or command["status"] not in {"queued", "delivered"}:
                    continue
                if aware(command["deadline_at"]) <= now:
                    self.store._update(
                        c,
                        command,
                        actor,
                        {"status": "expired", "error": "Command deadline elapsed"},
                        command["version"],
                    )
                    continue
                if command["status"] == "delivered":
                    # A lost receipt is ambiguous: never redeliver an external write automatically.
                    if aware(command["delivery_expires_at"]) <= now:
                        self.store._update(
                            c,
                            command,
                            actor,
                            {
                                "status": "outcome_unknown",
                                "error": "Device did not return a durable receipt; reconcile before resubmission",
                            },
                            command["version"],
                        )
                    continue
                try:
                    self._control(device, command["lease_id"])
                    session = self.service.get_session(actor, command["session_id"])
                    self.service.authorize_session(actor, session, c=c)
                except (AccessError, NotFoundError, ConflictError):
                    continue
                if ACTIONS[command["action"]] not in capabilities:
                    continue
                delivery_token = secrets.token_urlsafe(32)
                delivered = self.store._update(
                    c,
                    command,
                    actor,
                    {
                        "status": "delivered",
                        "delivery_hash": hashlib.sha256(delivery_token.encode()).hexdigest(),
                        "delivery_expires_at": (now + timedelta(seconds=self.DELIVERY_SECONDS)).isoformat(),
                    },
                    command["version"],
                )
                deliveries.append(
                    {
                        **self._command_public(delivered),
                        "delivery_token": delivery_token,
                        "control_expires_at": device["lease"]["expires_at"],
                    }
                )
                break
            return {"device": self._public(device), "commands": deliveries, "poll_after_seconds": 3}

    def acknowledge(self, identifier, token, command_id, body):
        if set(body) - {"delivery_token", "status", "result", "error"} or body.get("status") not in {
            "succeeded",
            "failed",
        }:
            raise ValueError("Receipt requires succeeded or failed status")
        if len(json.dumps(body, ensure_ascii=False).encode()) > 524288:
            raise ValueError("Device receipt exceeds 512 KiB")
        delivery_token = body.get("delivery_token")
        if not isinstance(delivery_token, str):
            raise AccessError("Delivery credential is required")
        with self.store._transaction() as c:
            _device, actor = self._authenticate(c, identifier, token)
            command = self.store._get(c, "assistant_device_commands", command_id, actor, write=True)
            if (
                command["device_id"] != identifier
                or not command.get("delivery_hash")
                or not hmac.compare_digest(
                    command["delivery_hash"], hashlib.sha256(delivery_token.encode()).hexdigest()
                )
            ):
                raise AccessError("Receipt does not match its device delivery")
            if command["status"] in {"succeeded", "failed"}:
                if (
                    command["status"] != body["status"]
                    or command.get("result") != body.get("result")
                    or command.get("error") != body.get("error")
                ):
                    raise ConflictError("Receipt conflicts with the committed outcome")
                return self._command_public(command)
            if command["status"] not in {"delivered", "outcome_unknown"}:
                raise ConflictError("Command is not awaiting a receipt")
            updated = self.store._update(
                c,
                command,
                actor,
                {
                    "status": body["status"],
                    "result": body.get("result"),
                    "error": body.get("error"),
                    "completed_at": utc_now(),
                },
                command["version"],
            )
            return self._command_public(updated)

    def authorize_execution(self, identifier, token, command_id, delivery_token):
        """Recheck the member, session and human takeover immediately before local I/O."""
        if not isinstance(delivery_token, str):
            raise AccessError("Delivery credential is required")
        with self.store._transaction() as c:
            device, actor = self._authenticate(c, identifier, token)
            command = self.store._get(c, "assistant_device_commands", command_id, actor)
            if (
                command["device_id"] != identifier
                or command["status"] != "delivered"
                or not hmac.compare_digest(
                    command.get("delivery_hash") or "", hashlib.sha256(delivery_token.encode()).hexdigest()
                )
            ):
                raise AccessError("Delivery is not current")
            if aware(command["delivery_expires_at"]) <= datetime.now(UTC):
                raise ConflictError("Delivery authority expired")
            self._control(device, command["lease_id"])
            session = self.service.get_session(actor, command["session_id"])
            self.service.authorize_session(actor, session, c=c)
            return {
                "authorized": True,
                "command_id": command_id,
                "control_expires_at": device["lease"]["expires_at"],
            }


def execute_local_command(command, workspace):
    """Execute an allowlisted command in an explicitly provided dedicated directory.

    Hosts must never point this directory at the platform data directory. Resolve
    every path (including symlink parents) before access; writes default to create
    only, and replacing a file requires its existing SHA-256 fingerprint.
    """
    action, arguments = command.get("action"), command.get("arguments", {})
    DeviceManager._validate_action(action, arguments)
    if command.get("control_expires_at") and aware(command["control_expires_at"]) <= datetime.now(UTC):
        raise AccessError("Device control lease has expired")
    if action == "diagnostics.echo":
        return {"text": arguments.get("text", "")}
    root = Path(workspace).resolve(strict=True)
    if not root.is_dir():
        raise ValueError("Enrolled workspace must be an existing directory")
    target = (root / arguments.get("path", ".")).resolve()
    if not target.is_relative_to(root):
        raise AccessError("Workspace path escaped its enrolled directory")
    # Refuse local credential-like paths even if the operator chose a broad root.
    protected = {
        ".ssh",
        ".aws",
        ".azure",
        ".codex",
        "vault.key",
        "hive.db",
        ".assistant-device-receipts.sqlite",
    }
    if any(part.casefold() in protected for part in target.relative_to(root).parts):
        raise AccessError("Credential and platform data paths are outside device capabilities")
    if action == "workspace.list":
        return {
            "items": [
                {"name": item.name, "directory": item.is_dir()}
                for item in sorted(target.iterdir())[:500]
                if not item.is_symlink() and item.name.casefold() not in protected
            ]
        }
    if action == "workspace.read":
        if target.stat().st_size > 262144:
            raise ValueError("Workspace read exceeds 256 KiB")
        content = target.read_bytes()
        return {"content": content.decode("utf-8"), "sha256": hashlib.sha256(content).hexdigest()}
    expected = arguments.get("expected_sha256")
    if target.exists():
        if (
            not expected
            or target.stat().st_size > 262144
            or not hmac.compare_digest(hashlib.sha256(target.read_bytes()).hexdigest(), expected)
        ):
            raise ConflictError("Replacing a workspace file requires its current SHA-256 fingerprint")
    elif expected is not None:
        raise ConflictError("Expected workspace file does not exist")
    content = arguments["content"].encode()
    # Exclusive creation prevents accidental replacement without a supplied digest.
    with target.open("wb" if expected else "xb") as stream:
        stream.write(content)
    return {"bytes": len(content), "sha256": hashlib.sha256(content).hexdigest()}
