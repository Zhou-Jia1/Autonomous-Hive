"""Project-owned encrypted references for registered offline security checks.

There is deliberately no plaintext read operation. ``resolve`` is an internal
primitive that requires the current trusted security transaction and an explicit
registered purpose, and rechecks identity, project and execution authority.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import time
import uuid
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, StrictInt, ValidationError, field_validator

from hive.store import AccessError, ConflictError

from .repository import rows, trusted_write

CREDENTIALS = "security_credentials"
PURPOSE_KINDS = {"payment.hmac": frozenset({"hmac_key"})}
_SAFE_FIELDS = (
    "id",
    "kind",
    "tenant_id",
    "owner_id",
    "project_id",
    "scope",
    "version",
    "name",
    "credential_kind",
    "expires_at",
    "created_at",
    "updated_at",
    "revoked_at",
    "revocation_reason",
)


class _CredentialCommand(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
        strict=True,
        allow_inf_nan=False,
        hide_input_in_errors=True,
        str_strip_whitespace=False,
    )


class CredentialCreate(_CredentialCommand):
    name: str = Field(min_length=1, max_length=200)
    kind: Literal["hmac_key", "api_key", "bearer", "password"]
    secret: str = Field(min_length=1, max_length=8192, repr=False)
    expires_at: float | None = Field(default=None, gt=0)

    @field_validator("name")
    @classmethod
    def meaningful_name(cls, value):
        if not value.strip():
            raise ValueError("凭据须有名称。")
        return value.strip()


class CredentialRevoke(_CredentialCommand):
    version: StrictInt = Field(ge=1)
    reason: str = Field(min_length=1, max_length=1000)

    @field_validator("reason")
    @classmethod
    def meaningful_reason(cls, value):
        if not value.strip():
            raise ValueError("撤销凭据须说明原因。")
        return value.strip()


def _json(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def _request(contract, body):
    try:
        return contract.model_validate(body.model_dump() if hasattr(body, "model_dump") else body).model_dump(
            mode="json"
        )
    except (ValidationError, ValueError, TypeError, RecursionError, UnicodeError):
        # Transport handlers must not echo rejected secret-bearing input.
        raise ValueError("凭据请求结构无效；请使用规定的字段与有效值。") from None


def _fingerprint(data, vault):
    try:
        # A database-only reader must not get a fast offline password verifier.
        # The durable private vault key already defines encryption's trust boundary.
        digest = hmac.new(
            vault.key_path.read_bytes(),
            b"security-credential-command-v1\0" + _json(data).encode("utf-8"),
            hashlib.sha256,
        ).hexdigest()
    except (ValueError, TypeError, RecursionError, UnicodeError):
        raise ValueError("凭据请求必须包含有效的文本。") from None
    # Repository commands only ever receive a request digest, never secret text.
    return {"request_sha256": digest}


class CredentialService:
    def __init__(self, service):
        self.service, self.store, self.repo, self.vault = (
            service,
            service.store,
            service.repo,
            service.vault,
        )

    @staticmethod
    def _metadata(record):
        result = {name: record[name] for name in _SAFE_FIELDS if name in record}
        revoked = record.get("status") == "revoked"
        expired = record.get("expires_at") is not None and record["expires_at"] <= time.time()
        result.update(
            status="revoked" if revoked else "expired" if expired else "active",
            active=record.get("status") == "active" and not expired,
            revoked=revoked,
        )
        return result

    def _record(self, c, actor, credential_id, project_id=None):
        record = self.service._resource(c, actor, CREDENTIALS, credential_id, project_id)
        if project_id is not None and record.get("project_id") != project_id:
            raise AccessError("凭据必须属于当前安全项目。")
        self.service.project(actor, record["project_id"], c=c)
        return record

    def _replayed(self, c, actor, result, project_id):
        if not isinstance(result, dict) or result.get("kind") != CREDENTIALS or not result.get("id"):
            raise ConflictError("凭据变更回执无效。")
        return self._metadata(self._record(c, actor, result["id"], project_id))

    def _complete(self, c, actor, command_id, fingerprint, record):
        self.repo.complete(
            c,
            actor,
            command_id,
            fingerprint,
            {"kind": CREDENTIALS, "id": record["id"]},
            record["project_id"],
        )
        return self._metadata(record)

    @staticmethod
    def _binding(actor, project_id, identifier, credential_kind, ciphertext):
        return {
            "format": "security_credential_v1",
            "tenant_id": actor.tenant_id,
            "owner_id": actor.user_id,
            "project_id": project_id,
            "credential_id": identifier,
            "credential_kind": credential_kind,
            "ciphertext_sha256": hashlib.sha256(ciphertext.encode("utf-8")).hexdigest(),
        }

    def list_credentials(self, actor, project_id):
        with self.repo.read() as c:
            actor = self.store._read_actor(c, actor)
            self.service.project(actor, project_id, c=c)
            return [self._metadata(item) for item in rows(self.store, c, actor, CREDENTIALS, project_id)]

    def create(self, actor, project_id, body, key):
        data = _request(CredentialCreate, body)
        fingerprint = _fingerprint(data, self.vault)
        with self.repo.transaction() as c:
            actor = self.repo.admit(c, actor)
            self.repo.lock(c, actor, "project:" + project_id)
            self.service.project(actor, project_id, c=c, execute=True)
            command_id, replay = self.repo.command(
                c, actor, "credential.create", project_id, fingerprint, key
            )
            if replay:
                return self._replayed(c, actor, replay, project_id)
            if data["expires_at"] is not None and data["expires_at"] <= time.time():
                raise ValueError("凭据有效期必须在未来。")
            identifier = uuid.uuid4().hex
            ciphertext = self.vault.seal(data["secret"])
            binding = self._binding(actor, project_id, identifier, data["kind"], ciphertext)
            record = self.store._create(
                c,
                CREDENTIALS,
                {
                    "project_id": project_id,
                    "name": data["name"],
                    "credential_kind": data["kind"],
                    "expires_at": data["expires_at"],
                    "status": "active",
                    "sealed_secret": ciphertext,
                    "sealed_binding": self.vault.seal(_json(binding)),
                },
                actor,
                "private",
                None,
                identifier,
            )
            self.repo.event(
                c,
                actor,
                project_id,
                "credential.created",
                {"credential_id": identifier, "credential_kind": data["kind"], "version": record["version"]},
            )
            return self._complete(c, actor, command_id, fingerprint, record)

    def revoke(self, actor, credential_id, body, key):
        data = _request(CredentialRevoke, body)
        fingerprint = _fingerprint(data, self.vault)
        with self.repo.transaction() as c:
            actor = self.repo.admit(c, actor)
            old = self._record(c, actor, credential_id)
            project_id = old["project_id"]
            self.repo.lock(c, actor, "project:" + project_id)
            self.repo.lock(c, actor, "credential:" + credential_id)
            old = self._record(c, actor, credential_id, project_id)
            command_id, replay = self.repo.command(
                c, actor, "credential.revoke", credential_id, fingerprint, key
            )
            if replay:
                return self._replayed(c, actor, replay, project_id)
            if old["version"] != data["version"]:
                raise ConflictError("凭据版本已变化，请刷新后再操作。")
            if old.get("status") != "active":
                raise ConflictError("凭据已经撤销。")
            record = self.store._update(
                c,
                old,
                actor,
                {"status": "revoked", "revoked_at": time.time(), "revocation_reason": data["reason"]},
                data["version"],
            )
            self.repo.event(
                c,
                actor,
                project_id,
                "credential.revoked",
                {"credential_id": credential_id, "version": record["version"]},
            )
            return self._complete(c, actor, command_id, fingerprint, record)

    def resolve(self, c, actor, project_id, credential_id, *, purpose, audit=True):
        """Resolve for a trusted check, or recheck a receipt without mutating a read snapshot."""
        if c is None or not trusted_write(self.store):
            raise AccessError("凭据仅供当前安全领域事务内的离线检查使用。")
        if not isinstance(purpose, str) or purpose not in PURPOSE_KINDS:
            raise AccessError("该用途未注册离线凭据解析能力。")
        if audit:
            actor = self.repo.admit(c, actor)
            self.repo.lock(c, actor, "project:" + project_id)
            self.repo.lock(c, actor, "credential:" + credential_id)
        else:
            actor = self.store._read_actor(c, actor)
        self.service.project(actor, project_id, c=c, execute=True)
        record = self._record(c, actor, credential_id, project_id)
        if record.get("status") != "active" or (
            record.get("expires_at") is not None and record["expires_at"] <= time.time()
        ):
            raise AccessError("凭据已撤销或过期。")
        if record.get("credential_kind") not in PURPOSE_KINDS[purpose]:
            raise AccessError("凭据类型不能用于此离线检查。")
        try:
            ciphertext = record["sealed_secret"]
            expected = self._binding(actor, project_id, credential_id, record["credential_kind"], ciphertext)
            actual = json.loads(self.vault.open(record["sealed_binding"]))
            if actual != expected:
                raise AccessError("凭据的加密私有绑定无效。")
            secret = self.vault.open(ciphertext)
            if not 1 <= len(secret) <= 8192:
                raise AccessError("凭据的加密内容无效。")
        except (KeyError, TypeError, ValueError, UnicodeError):
            raise AccessError("凭据的加密私有绑定无效。") from None
        if audit:
            self.repo.event(
                c,
                actor,
                project_id,
                "credential.used",
                {"credential_id": credential_id, "purpose": purpose, "version": record["version"]},
            )
        return secret
