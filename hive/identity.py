"""Current tenant identities and lifecycle admission shared by API and workers.

The default for an existing user without a state document is active. State reads
never grant access to business data and do not acquire row locks unless explicitly
requested. Admission gates must be taken before any user or document row lock.
"""

from __future__ import annotations

import hashlib
import json

from hive.store import AccessError, Principal

MEMBER_STATES = "member_states"


def membership_guard(store, connection, tenant_id, *, exclusive=False):
    if hasattr(store, "pool"):
        lock = "pg_advisory_xact_lock" if exclusive else "pg_advisory_xact_lock_shared"
        connection.execute(
            f"SELECT {lock}(hashtextextended(?,0))", (f"enterprise:membership:{tenant_id}",)
        )


def member_state_id(tenant_id, user_id):
    payload = json.dumps([tenant_id, "member-state", user_id], ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(payload.encode()).hexdigest()


def member_state(store, connection, tenant_id, user_id):
    row = connection.execute(
        "SELECT data,version,updated_at FROM documents WHERE kind=? AND id=? AND tenant_id=?",
        (MEMBER_STATES, member_state_id(tenant_id, user_id), tenant_id),
    ).fetchone()
    if row is None:
        return {"enabled": True, "status_version": 0, "reason": "", "actor_id": None, "updated_at": None}
    fields = json.loads(row["data"])
    if not isinstance(fields.get("enabled"), bool) or fields.get("user_id") != user_id:
        raise AccessError("成员状态记录无效，请联系当前管理员核查。")
    return {"enabled": fields["enabled"], "status_version": row["version"],
        "reason": fields.get("reason", ""), "actor_id": fields.get("actor_id"), "updated_at": row["updated_at"]}


def active_principal(store, connection, user, *, admin=False, lock=False):
    columns = "*" if lock else "id,tenant_id,name,email,role"
    row = connection.execute(
        f"SELECT {columns} FROM users WHERE id=? AND tenant_id=?", (user.user_id, user.tenant_id)
    ).fetchone()
    if row is None or (admin and row["role"] != "admin"):
        raise AccessError("需要当前团队的有效管理员。" if admin else "账户已不再是当前团队成员。")
    state = member_state(store, connection, user.tenant_id, user.user_id)
    if not state["enabled"]:
        raise AccessError("账户已停用，请联系当前团队管理员。")
    expected = getattr(user, "identity_version", None)
    if expected is not None and expected != state["status_version"]:
        raise AccessError("账号状态代际已变化，请重新登录或重新取得当前执行身份。")
    return Principal(row["id"], row["tenant_id"], row["name"], row["email"], row["role"],
        identity_version=state["status_version"])
