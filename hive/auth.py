"""Tenant identity, revocable sessions, invitations and local secret encryption."""

from __future__ import annotations

import hashlib
import hmac
import os
import re
import secrets
import threading
import time
import uuid
from pathlib import Path

from cryptography.fernet import Fernet, InvalidToken
from pydantic import BaseModel, ConfigDict, Field, field_validator

from hive.identity import MEMBER_STATES, active_principal, member_state, member_state_id, membership_guard
from hive.store import AccessError, ConflictError, NotFoundError, Principal, Store, utc_now


class MemberStatusUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    enabled: bool
    version: int = Field(ge=0)
    reason: str = Field(min_length=1, max_length=2000)

    @field_validator("reason")
    @classmethod
    def meaningful(cls, value):
        if not value.strip():
            raise ValueError("账号状态变更须说明原因。")
        return value.strip()


class Auth:
    SESSION_TTL = 7 * 24 * 60 * 60
    INVITE_TTL = 7 * 24 * 60 * 60

    def __init__(self, store: Store):
        self.store = store
        self.store.identity_required = True

    @staticmethod
    def _hash_token(token):
        if not isinstance(token, str) or not token or len(token) > 2048:
            raise AccessError("Invalid authentication token")
        return hashlib.sha256(token.encode()).hexdigest()

    @staticmethod
    def _password(password, salt):
        return hashlib.scrypt(password.encode(), salt=bytes.fromhex(salt), n=2**14, r=8, p=1).hex()

    @staticmethod
    def _principal(row):
        return Principal(row["id"], row["tenant_id"], row["name"], row["email"], row["role"])

    def _session(self, connection, user_id):
        raw, now = secrets.token_urlsafe(48), time.time()
        connection.execute(
            "INSERT INTO sessions(token_hash,user_id,created_at,expires_at) VALUES(?,?,?,?)",
            (self._hash_token(raw), user_id, now, now + self.SESSION_TTL),
        )
        return raw

    def register(self, email, password, name, team_name="My team", invite_token=None):
        if not isinstance(email, str) or len(email) > 254:
            raise ValueError("A valid email is required")
        email = email.strip().casefold()
        if not re.fullmatch(r"[^\s@]+@[^\s@]+\.[^\s@]+", email):
            raise ValueError("A valid email is required")
        if not isinstance(password, str) or not 10 <= len(password) <= 1024:
            raise ValueError("Password must contain 10–1024 characters")
        if not isinstance(name, str) or not name.strip() or len(name) > 200:
            raise ValueError("A name of 1–200 characters is required")
        if not isinstance(team_name, str) or not team_name.strip() or len(team_name) > 200:
            raise ValueError("A team name of 1–200 characters is required")
        salt = secrets.token_bytes(16).hex()
        password_hash = self._password(password, salt)
        hashed = self._hash_token(invite_token) if invite_token is not None else None
        if hashed:
            with self.store._connect() as connection:
                invitation = connection.execute(
                    "SELECT tenant_id FROM invitations WHERE token_hash=?", (hashed,)
                ).fetchone()
            if invitation is None:
                raise AccessError("Invitation is invalid, expired or already used")
            tenant_id = invitation["tenant_id"]
        else:
            tenant_id = uuid.uuid4().hex
        with self.store._transaction() as connection:
            membership_guard(self.store, connection, tenant_id)
            if connection.execute("SELECT id FROM users WHERE email=?", (email,)).fetchone():
                raise ConflictError("An account with this email already exists")
            if invite_token is not None:
                invitation = connection.execute(
                    """SELECT i.* FROM invitations i JOIN users u
                    ON u.id=i.creator_id AND u.tenant_id=i.tenant_id AND u.role='admin'
                    WHERE i.token_hash=? AND i.tenant_id=? AND i.used_at IS NULL AND i.expires_at>?""",
                    (hashed, tenant_id, time.time()),
                ).fetchone()
                if invitation is None:
                    raise AccessError("Invitation is invalid, expired or already used")
                active_principal(self.store, connection,
                    Principal(invitation["creator_id"], tenant_id, "", ""), admin=True)
                tenant_id, role = invitation["tenant_id"], "member"
                connection.execute(
                    "UPDATE invitations SET used_at=? WHERE token_hash=?", (time.time(), hashed)
                )
            else:
                role = "admin"
                connection.execute(
                    "INSERT INTO tenants(id,name,created_at) VALUES(?,?,?)",
                    (tenant_id, team_name.strip(), utc_now()),
                )
            principal = Principal(uuid.uuid4().hex, tenant_id, name.strip(), email, role)
            try:
                connection.execute(
                    """INSERT INTO users
                    (id,tenant_id,name,email,role,password_hash,salt,created_at) VALUES(?,?,?,?,?,?,?,?)""",
                    (
                        principal.user_id,
                        tenant_id,
                        principal.name,
                        email,
                        role,
                        password_hash,
                        salt,
                        utc_now(),
                    ),
                )
            except self.store.integrity_errors as error:
                raise ConflictError("An account with this email already exists") from error
            principal = active_principal(self.store, connection, principal)
            return principal, self._session(connection, principal.user_id)

    def login(self, email, password):
        if not isinstance(email, str) or not isinstance(password, str) or len(password) > 1024:
            raise AccessError("Invalid email or password")
        with self.store._connect() as connection:
            row = connection.execute(
                "SELECT * FROM users WHERE email=?", (email.strip().casefold(),)
            ).fetchone()
        # Perform the expensive password check even when the identity is unknown.
        salt = row["salt"] if row else "0" * 32
        candidate = self._password(password, salt)
        if row is None or not hmac.compare_digest(candidate, row["password_hash"]):
            raise AccessError("Invalid email or password")
        with self.store._transaction() as connection:
            membership_guard(self.store, connection, row["tenant_id"])
            current = connection.execute("SELECT * FROM users WHERE id=?", (row["id"],)).fetchone()
            if current is None or current["password_hash"] != row["password_hash"]:
                raise AccessError("Invalid email or password")
            user = active_principal(self.store, connection, self._principal(current))
            return user, self._session(connection, current["id"])

    def authenticate(self, token) -> Principal:
        hashed = self._hash_token(token)
        with self.store._read_snapshot() as connection:
            row = connection.execute(
                """SELECT u.* FROM sessions s JOIN users u ON u.id=s.user_id
                WHERE s.token_hash=? AND s.expires_at>?""",
                (hashed, time.time()),
            ).fetchone()
            if row is None:
                raise AccessError("Session is invalid or expired")
            return active_principal(self.store, connection, self._principal(row))

    def logout(self, token):
        hashed = self._hash_token(token)
        with self.store._transaction() as connection:
            connection.execute("DELETE FROM sessions WHERE token_hash=?", (hashed,))

    def _current(self, connection, principal, *, admin=False):
        return active_principal(self.store, connection, principal, admin=admin, lock=True)

    def invite(self, principal):
        raw, now = secrets.token_urlsafe(40), time.time()
        with self.store._transaction() as connection:
            membership_guard(self.store, connection, principal.tenant_id)
            principal = self._current(connection, principal, admin=True)
            connection.execute(
                """INSERT INTO invitations
                (token_hash,tenant_id,creator_id,created_at,expires_at) VALUES(?,?,?,?,?)""",
                (self._hash_token(raw), principal.tenant_id, principal.user_id, now, now + self.INVITE_TTL),
            )
        return raw

    def members(self, principal):
        with self.store._read_snapshot() as connection:
            principal = active_principal(self.store, connection, principal)
            return [
                {**self._principal(row).as_dict(), **{
                    key: value for key, value in member_state(self.store, connection, principal.tenant_id, row["id"]).items()
                    if key in {"enabled", "status_version"}
                }}
                for row in connection.execute(
                    "SELECT * FROM users WHERE tenant_id=? ORDER BY created_at,id", (principal.tenant_id,)
                )
            ]

    def remove_member(self, principal, user_id):
        from hive.enterprise.lifecycle import LifecycleService

        with self.store._transaction() as connection:
            membership_guard(self.store, connection, principal.tenant_id, exclusive=True)
            principal = self._current(connection, principal, admin=True)
            if user_id == principal.user_id:
                raise AccessError("Administrators cannot remove themselves")
            member = connection.execute(
                "SELECT * FROM users WHERE id=? AND tenant_id=?", (user_id, principal.tenant_id)
            ).fetchone()
            if member is None:
                raise NotFoundError("Team member not found")
            if (member["role"] == "admin" and member_state(
                self.store, connection, principal.tenant_id, user_id
            )["enabled"] and self._enabled_admins(connection, principal.tenant_id) <= 1):
                raise AccessError("Cannot remove the last administrator")
            LifecycleService(self.store).assert_removable(connection, principal, user_id)
            # Cascades revoke this member's sessions and any invitations they issued.
            connection.execute("DELETE FROM users WHERE id=?", (user_id,))
            self.store._event(
                connection, principal, None, "enterprise.member.removed", {"user_id": user_id}, scope="team"
            )

    def _enabled_admins(self, connection, tenant_id):
        return sum(member_state(self.store, connection, tenant_id, row["id"])["enabled"]
            for row in connection.execute("SELECT id FROM users WHERE tenant_id=? AND role='admin'", (tenant_id,)))

    def _fence_tasks(self, connection, user_id, tenant_id, status_version):
        rows = connection.execute(
            "SELECT id FROM documents WHERE kind='tasks' AND tenant_id=? AND owner_id=? ORDER BY id",
            (tenant_id, user_id),
        )
        actor = self.store._system_principal(tenant_id, user_id)
        for row in list(rows):
            current = connection.execute(
                "SELECT * FROM documents WHERE kind='tasks' AND id=? AND tenant_id=?",
                (row["id"], tenant_id),
            ).fetchone()
            if current is None:
                continue
            task = self.store._document(current)
            if task.get("status") in {"completed", "failed", "cancelled"}:
                continue
            changes = {"status": "paused", "blocked_reason": "member_disabled",
                "lease_epoch": task.get("lease_epoch", 0) + 1, "lease_until": 0,
                "member_status_version": status_version}
            if task.get("status") != "paused":
                changes["pre_pause_status"] = task.get("status")
            self.store._update(connection, task, actor, changes, task["version"])

    def set_member_status(self, principal, user_id, request):
        body = request if isinstance(request, MemberStatusUpdate) else MemberStatusUpdate.model_validate(request)
        with self.store._transaction() as connection:
            membership_guard(self.store, connection, principal.tenant_id, exclusive=True)
            principal = self._current(connection, principal, admin=True)
            target = connection.execute(
                "SELECT * FROM users WHERE id=? AND tenant_id=?", (user_id, principal.tenant_id)
            ).fetchone()
            if target is None:
                raise NotFoundError("当前团队成员不存在。")
            if not body.enabled and user_id == principal.user_id:
                raise AccessError("管理员不能停用自己的账号。")
            current = member_state(self.store, connection, principal.tenant_id, user_id)
            if current["status_version"] != body.version:
                raise ConflictError("成员状态版本已变化，请刷新成员列表后重试。")
            if (not body.enabled and target["role"] == "admin" and current["enabled"]
                    and self._enabled_admins(connection, principal.tenant_id) <= 1):
                raise AccessError("不能停用最后一个有效管理员。")
            identifier = member_state_id(principal.tenant_id, user_id)
            row = connection.execute(
                "SELECT kind,id,tenant_id,owner_id,scope,task_id,data,version,created_at,updated_at "
                "FROM documents WHERE kind=? AND id=? AND tenant_id=?",
                (MEMBER_STATES, identifier, principal.tenant_id),
            ).fetchone()
            fields = {"user_id": user_id, "enabled": body.enabled, "reason": body.reason, "actor_id": principal.user_id}
            state = (self.store._update(connection, self.store._document(row), principal, fields, body.version)
                if row else self.store._create(connection, MEMBER_STATES, fields, principal, "private", None, identifier))
            if not body.enabled:
                connection.execute("DELETE FROM sessions WHERE user_id=?", (user_id,))
                connection.execute("DELETE FROM invitations WHERE creator_id=?", (user_id,))
                self._fence_tasks(connection, user_id, principal.tenant_id, state["version"])
            self.store._event(connection, principal, None, "identity.member.status_changed", {
                "user_id": user_id, "enabled": body.enabled, "version": state["version"], "actor_id": principal.user_id,
            }, scope="team")
            return {"user_id": user_id, "enabled": body.enabled, "version": state["version"],
                "reason": body.reason, "actor_id": principal.user_id, "updated_at": state["updated_at"]}


class SecretVault:
    """Fernet encryption with a durable, private local key file."""

    _key_lock = threading.RLock()

    def __init__(self, data_dir: Path | str):
        directory = Path(data_dir)
        directory.mkdir(parents=True, exist_ok=True)
        self.key_path = directory / "vault.key"
        with self._key_lock:
            try:
                descriptor = os.open(self.key_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            except FileExistsError:
                pass
            else:
                with os.fdopen(descriptor, "wb") as stream:
                    stream.write(Fernet.generate_key())
                    stream.flush()
                    os.fsync(stream.fileno())
            # A second process may have opened the exclusively created file before its writer flushed.
            for attempt in range(20):
                key = self.key_path.read_bytes()
                if len(key) == 44:
                    break
                if attempt < 19:
                    time.sleep(0.05)
            try:
                os.chmod(self.key_path, 0o600)
            except OSError:
                pass
            self._fernet = Fernet(key)

    def seal(self, plaintext: str) -> str:
        if not isinstance(plaintext, str):
            raise ValueError("Secret must be a string")  # noqa: TRY004 - public validation contract
        return self._fernet.encrypt(plaintext.encode()).decode()

    def open(self, ciphertext: str) -> str:
        if not isinstance(ciphertext, str):
            raise ValueError("Encrypted secret must be a string")  # noqa: TRY004 - public validation contract
        try:
            return self._fernet.decrypt(ciphertext.encode()).decode()
        except (InvalidToken, UnicodeError) as error:
            raise AccessError("Unable to decrypt secret with this vault") from error
