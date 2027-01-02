"""Account state, active identities and atomic suspension of durable work."""

import json
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest
from pydantic import ValidationError

from hive.auth import Auth, MemberStatusUpdate
from hive.identity import MEMBER_STATES, active_principal, member_state, member_state_id, membership_guard
from hive.store import AccessError, ConflictError, NotFoundError, Principal, Store


@pytest.fixture
def identities(tmp_path):
    store = Store(tmp_path)
    auth = Auth(store)
    admin, admin_token = auth.register("admin@identity.test", "identity password long", "管理员")
    member, token = auth.register("member@identity.test", "identity password long", "成员",
                                  invite_token=auth.invite(admin))
    other, _ = auth.register("other@identity.test", "identity password long", "其他租户")
    return store, auth, admin, member, other, admin_token, token


def change(auth, admin, target, *, enabled=False, version=0, reason="人员离职，暂停账号执行"):
    return auth.set_member_status(admin, target.user_id, {"enabled": enabled, "version": version, "reason": reason})


def raw_rows(store, table):
    with store._connect() as connection:
        return [dict(row) for row in connection.execute(f"SELECT * FROM {table} ORDER BY 1")]


def second_admin(store, auth, admin):
    user, token = auth.register("second@identity.test", "identity password long", "第二管理员",
                                invite_token=auth.invite(admin))
    with store._transaction() as connection:
        connection.execute("UPDATE users SET role='admin' WHERE id=?", (user.user_id,))
    return store.principal(user.user_id), token


def test_existing_users_are_active_without_eager_state_rows_and_roles_are_current(identities):
    store, _, admin, member, other, *_ = identities
    assert store.identity_required is True
    with store._connect() as connection:
        assert connection.execute("SELECT COUNT(*) FROM documents WHERE kind=?", (MEMBER_STATES,)).fetchone()[0] == 0
        assert member_state(store, connection, admin.tenant_id, member.user_id) == {
            "enabled": True, "status_version": 0, "reason": "", "actor_id": None, "updated_at": None}
        forged = Principal(member.user_id, member.tenant_id, "伪造名称", "伪造邮箱", "admin")
        assert active_principal(store, connection, forged) == member
        with pytest.raises(AccessError):
            active_principal(store, connection, forged, admin=True)
        with pytest.raises(AccessError):
            active_principal(store, connection, Principal(other.user_id, admin.tenant_id, "", ""))
    with store._transaction() as connection:
        connection.execute("UPDATE users SET role='member',name='当前名称' WHERE id=?", (admin.user_id,))
        assert active_principal(store, connection, admin).name == "当前名称"
        with pytest.raises(AccessError):
            active_principal(store, connection, admin, admin=True)


def test_suspension_keeps_identity_authority_and_private_data_but_revokes_tickets_and_fences_work(identities):
    store, auth, admin, member, _, _, token = identities
    with store._transaction() as connection:
        connection.execute("UPDATE users SET role='admin' WHERE id=?", (member.user_id,))
    member = store.principal(member.user_id)
    invitation = auth.invite(member)
    _, second_token = auth.login(member.email, "identity password long")
    grant = store.create("grants", {"revoked": True, "name": "原授权"}, member)
    private = store.create("enterprise_records", {"title": "秘密业务标题", "values": {"secret": "不能公开"}}, member)
    running = store.create("tasks", {"title": "私有工蜂标题", "goal": "私有目标", "status": "running",
        "lease_epoch": 4, "lease_until": 99999999999}, member)
    paused = store.create("tasks", {"status": "paused", "pre_pause_status": "waiting_children", "lease_epoch": 7}, member)
    terminal = store.create("tasks", {"status": "completed", "lease_epoch": 2}, member)
    unknown = store.create("operations", {"status": "unknown", "replay_safe": False}, member, task_id=running["id"])
    result = change(auth, admin, member, reason="仅管理员可见的停用说明")
    assert result["enabled"] is False and result["version"] == 1
    assert store.system_get(MEMBER_STATES, member_state_id(admin.tenant_id, member.user_id), admin.tenant_id)["scope"] == "private"
    assert store.system_get("enterprise_records", private["id"], admin.tenant_id) == private
    assert store.system_get("grants", grant["id"], admin.tenant_id) == grant
    assert store.system_get("operations", unknown["id"], admin.tenant_id) == unknown
    fenced = store.system_get("tasks", running["id"], admin.tenant_id)
    assert (fenced["status"], fenced["pre_pause_status"], fenced["lease_epoch"], fenced["lease_until"]) == ("paused", "running", 5, 0)
    assert fenced["blocked_reason"] == "member_disabled" and fenced["member_status_version"] == 1
    previous = store.system_get("tasks", paused["id"], admin.tenant_id)
    assert previous["pre_pause_status"] == "waiting_children" and previous["lease_epoch"] == 8
    assert store.system_get("tasks", terminal["id"], admin.tenant_id) == terminal
    for old_token in (token, second_token):
        with pytest.raises(AccessError):
            auth.authenticate(old_token)
    with pytest.raises(AccessError, match="停用"):
        auth.login(member.email, "identity password long")
    with pytest.raises(AccessError):
        auth.register("late@identity.test", "identity password long", "迟到邀请", invite_token=invitation)
    visible = json.dumps(store.events(admin), ensure_ascii=False)
    assert running["title"] not in visible and private["title"] not in visible
    assert "仅管理员可见的停用说明" not in visible
    for item in auth.members(admin):
        assert "password_hash" not in item and "reason" not in item
    listing = next(user for user in auth.members(admin) if user["user_id"] == member.user_id)
    assert listing["enabled"] is False and listing["status_version"] == 1


def test_reenable_requires_fresh_login_and_never_resumes_tasks_or_revoked_authority(identities):
    store, auth, admin, member, _, _, old_token = identities
    task = store.create("tasks", {"status": "queued", "lease_epoch": 0}, member)
    grant = store.create("grants", {"revoked": True}, member)
    change(auth, admin, member)
    paused = store.system_get("tasks", task["id"], admin.tenant_id)
    assert change(auth, admin, member, enabled=True, version=1)["version"] == 2
    assert store.system_get("tasks", task["id"], admin.tenant_id) == paused
    assert store.system_get("grants", grant["id"], admin.tenant_id)["revoked"] is True
    with pytest.raises(AccessError):
        auth.authenticate(old_token)
    current, fresh = auth.login(member.email, "identity password long")
    assert current.as_dict() == member.as_dict() and auth.authenticate(fresh) == current
    assert current.identity_version == 2
    assert next(row for row in auth.members(admin) if row["user_id"] == member.user_id)["status_version"] == 2


def test_current_active_admin_only_no_self_suspension_and_scoped_target(identities):
    store, auth, admin, member, other, *_ = identities
    with pytest.raises(AccessError):
        change(auth, member, admin)
    with pytest.raises(AccessError):
        change(auth, Principal(member.user_id, member.tenant_id, "", "", "admin"), admin)
    with pytest.raises(AccessError, match="自己"):
        change(auth, admin, admin)
    with pytest.raises(NotFoundError):
        change(auth, admin, other)
    second, _ = second_admin(store, auth, admin)
    change(auth, admin, second)
    for operation in (lambda: change(auth, second, member), lambda: auth.invite(second),
                      lambda: auth.remove_member(second, member.user_id)):
        with pytest.raises(AccessError, match="停用"):
            operation()
    with store._transaction() as connection:
        connection.execute("UPDATE users SET role='member' WHERE id=?", (admin.user_id,))
    with pytest.raises(AccessError):
        change(auth, admin, member)


def test_stale_state_versions_and_simultaneous_admin_requests_have_one_winner(identities):
    store, auth, admin, member, *_ = identities
    second, _ = second_admin(store, auth, admin)
    barrier = Barrier(2)

    def update(actor):
        barrier.wait(timeout=5)
        try:
            return change(auth, actor, member)
        except ConflictError:
            return None

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(update, (admin, second)))
    assert sum(result is not None for result in results) == 1
    with pytest.raises(ConflictError, match="版本"):
        change(auth, admin, member, enabled=True, version=0)
    assert change(auth, admin, member, enabled=True, version=1)["version"] == 2


@pytest.mark.parametrize("failure", ["tasks", "audit"])
def test_state_ticket_revocation_task_fencing_and_audit_roll_back_together(identities, monkeypatch, failure):
    store, auth, admin, member, _, _, token = identities
    task = store.create("tasks", {"title": "私有工作", "status": "running", "lease_epoch": 3}, member)
    before_sessions, before_events = raw_rows(store, "sessions"), raw_rows(store, "events")
    original_update, original_event = store._update, store._event

    def update(connection, document, actor, changes, expected_version=None):
        if failure == "tasks" and document["kind"] == "tasks":
            raise RuntimeError("暂停任务失败")
        return original_update(connection, document, actor, changes, expected_version)

    def event(connection, actor, task_id, event_type, *args, **kwargs):
        if failure == "audit" and event_type == "identity.member.status_changed":
            raise RuntimeError("状态审计失败")
        return original_event(connection, actor, task_id, event_type, *args, **kwargs)

    monkeypatch.setattr(store, "_update", update)
    monkeypatch.setattr(store, "_event", event)
    with pytest.raises(RuntimeError):
        change(auth, admin, member)
    assert auth.authenticate(token) == member
    assert store.get("tasks", task["id"], member) == task
    assert raw_rows(store, "sessions") == before_sessions and raw_rows(store, "events") == before_events
    with store._connect() as connection:
        assert member_state(store, connection, admin.tenant_id, member.user_id)["status_version"] == 0


def test_even_legacy_reinserted_session_or_invite_cannot_bypass_disabled_state(identities):
    store, auth, admin, member, _, _, token = identities
    with store._transaction() as connection:
        connection.execute("UPDATE users SET role='admin' WHERE id=?", (member.user_id,))
    member = store.principal(member.user_id)
    invitation = auth.invite(member)
    with store._connect() as connection:
        old_session = dict(connection.execute("SELECT * FROM sessions WHERE token_hash=?", (auth._hash_token(token),)).fetchone())
        old_invite = dict(connection.execute("SELECT * FROM invitations WHERE token_hash=?", (auth._hash_token(invitation),)).fetchone())
    change(auth, admin, member)
    with store._transaction() as connection:
        connection.execute("INSERT INTO sessions(token_hash,user_id,created_at,expires_at) VALUES(?,?,?,?)", tuple(old_session.values()))
        connection.execute("INSERT INTO invitations(token_hash,tenant_id,creator_id,created_at,expires_at,used_at) VALUES(?,?,?,?,?,?)", tuple(old_invite.values()))
    with pytest.raises(AccessError, match="停用"):
        auth.authenticate(token)
    with pytest.raises(AccessError, match="停用"):
        auth.register("restored-invite@identity.test", "identity password long", "不能加入", invite_token=invitation)


@pytest.mark.parametrize("body", [
    {"enabled": 0, "version": 0, "reason": "test"},
    {"enabled": "false", "version": 0, "reason": "test"},
    {"enabled": False, "version": True, "reason": "test"},
    {"enabled": False, "version": -1, "reason": "test"},
    {"enabled": False, "version": 0, "reason": " "},
    {"enabled": False, "version": 0, "reason": "test", "role": "admin"},
])
def test_status_contract_forbids_coercion_unknown_role_and_empty_reason(body):
    with pytest.raises(ValidationError):
        MemberStatusUpdate.model_validate(body)


def test_membership_guard_compatibility_reexport_is_same_public_function():
    from hive.enterprise.lifecycle import membership_guard as old_guard

    assert old_guard is membership_guard


def test_reenable_does_not_restore_pre_suspension_cached_identity_or_expose_internal_version(identities):
    store, auth, admin, member, _, _, token = identities
    cached = auth.authenticate(token)
    assert cached.identity_version == 0
    change(auth, admin, member)
    change(auth, admin, member, enabled=True, version=1)
    with pytest.raises(AccessError, match="代际"):
        store.create("examples", {"late_request": True}, cached)
    with store._transaction() as connection, pytest.raises(AccessError, match="代际"):
        active_principal(store, connection, cached)
    with pytest.raises(AccessError):
        auth.authenticate(token)
    current, fresh = auth.login(member.email, "identity password long")
    assert current.identity_version == 2 and auth.authenticate(fresh).identity_version == 2
    assert store.create("examples", {"fresh_login": True}, current)["owner_id"] == member.user_id
    assert "identity_version" not in current.as_dict()
    assert all("identity_version" not in row for row in auth.members(admin))
