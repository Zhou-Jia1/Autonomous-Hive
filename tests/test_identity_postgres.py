"""Identity state transitions and admission against real PostgreSQL transactions."""

import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager

import pytest
from test_enterprise_postgres import enterprise_pg_url, pg_store  # noqa: F401

from hive.auth import Auth
from hive.identity import active_principal, member_state, membership_guard
from hive.store import AccessError, ConflictError


@pytest.fixture
def state_pg(request):
    store = request.getfixturevalue("pg_store")
    auth = Auth(store)
    admin, _ = auth.register("admin@identity-pg.test", "identity postgres password", "第一管理员")
    second, _ = auth.register("second@identity-pg.test", "identity postgres password", "第二管理员",
                              invite_token=auth.invite(admin))
    member, token = auth.register("member@identity-pg.test", "identity postgres password", "普通成员",
                                  invite_token=auth.invite(admin))
    with store._transaction() as connection:
        connection.execute("UPDATE users SET role='admin' WHERE id=?", (second.user_id,))
    return store, auth, admin, store.principal(second.user_id), member, token


def suspend(auth, actor, member, *, version=0):
    return auth.set_member_status(actor, member.user_id, {"enabled": False, "version": version, "reason": "暂停账号执行"})


def observe(store, monkeypatch):
    worker = threading.local()
    original = store._transaction

    @contextmanager
    def transaction():
        with original() as connection:
            name = getattr(worker, "name", None)
            if name:
                connection.execute("SELECT set_config('application_name',?,true)", (name,))
            yield connection

    monkeypatch.setattr(store, "_transaction", transaction)
    return worker


def wait_advisory(store, name):
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        with store._connect() as connection:
            row = connection.execute("SELECT wait_event FROM pg_stat_activity WHERE application_name=?", (name,)).fetchone()
        if row and row["wait_event"] == "advisory":
            return
        time.sleep(0.01)
    pytest.fail("事务未等待真实成员生命周期锁。")


def test_current_identity_default_projection_does_not_take_user_row_lock(state_pg):
    store, _, admin, *_ = state_pg

    def read():
        with store._transaction() as connection:
            return active_principal(store, connection, admin)

    with store._transaction() as connection:
        connection.execute("SELECT * FROM users WHERE id=?", (admin.user_id,)).fetchone()
        with ThreadPoolExecutor(max_workers=1) as pool:
            assert pool.submit(read).result(timeout=3) == admin


def test_concurrent_same_version_updates_have_one_winner(state_pg):
    store, auth, admin, second, member, _ = state_pg
    start = threading.Barrier(2)

    def update(actor):
        start.wait(timeout=5)
        try:
            return suspend(auth, actor, member)
        except ConflictError:
            return None

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(update, (admin, second)))
    assert sum(value is not None for value in results) == 1
    with store._connect() as connection:
        state = member_state(store, connection, admin.tenant_id, member.user_id)
    assert state["enabled"] is False and state["status_version"] == 1
    assert len([event for event in store.events(admin) if event["type"] == "identity.member.status_changed"]) == 1


def test_mutual_admin_suspension_leaves_one_active_admin_without_deadlock(state_pg):
    store, auth, admin, second, _, _ = state_pg
    start = threading.Barrier(2)

    def update(actor, target):
        start.wait(timeout=5)
        try:
            return suspend(auth, actor, target)
        except AccessError:
            return None

    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(update, admin, second), pool.submit(update, second, admin)]
        results = [future.result(timeout=15) for future in futures]
    assert sum(value is not None for value in results) == 1
    with store._connect() as connection:
        assert sum(member_state(store, connection, admin.tenant_id, user.user_id)["enabled"]
                   for user in (admin, second)) == 1


def test_suspension_waits_for_admitted_task_creation_then_fences_its_lease(state_pg, monkeypatch):
    store, auth, admin, _, member, _ = state_pg
    worker = observe(store, monkeypatch)
    admitted, release = threading.Event(), threading.Event()
    name = "identity-suspend-" + uuid.uuid4().hex

    def create():
        with store._transaction() as connection:
            membership_guard(store, connection, member.tenant_id)
            active_principal(store, connection, member)
            admitted.set()
            assert release.wait(6)
            return store._create(connection, "tasks", {"status": "running", "lease_epoch": 9,
                "title": "不可公开的任务"}, member, "private", None)

    def disable():
        worker.name = name
        return suspend(auth, admin, member)

    with ThreadPoolExecutor(max_workers=2) as pool:
        creation = pool.submit(create)
        try:
            assert admitted.wait(5)
            disabled = pool.submit(disable)
            wait_advisory(store, name)
        finally:
            release.set()
        task = creation.result(timeout=15)
        disabled.result(timeout=15)
    fenced = store.system_get("tasks", task["id"], admin.tenant_id)
    assert fenced["status"] == "paused" and fenced["lease_epoch"] == 10
    assert fenced["pre_pause_status"] == "running" and fenced["lease_until"] == 0
    assert "不可公开的任务" not in str(store.events(admin))


def test_suspension_revokes_session_issued_by_login_already_inside_shared_gate(state_pg, monkeypatch):
    store, auth, admin, _, member, _ = state_pg
    worker = observe(store, monkeypatch)
    issued, release = threading.Event(), threading.Event()
    original = auth._session
    name = "identity-login-suspend-" + uuid.uuid4().hex

    def issue(connection, user_id):
        token = original(connection, user_id)
        if user_id == member.user_id:
            issued.set()
            assert release.wait(6)
        return token

    monkeypatch.setattr(auth, "_session", issue)

    def disable():
        worker.name = name
        return suspend(auth, admin, member)

    with ThreadPoolExecutor(max_workers=2) as pool:
        login = pool.submit(auth.login, member.email, "identity postgres password")
        try:
            assert issued.wait(5)
            disabled = pool.submit(disable)
            wait_advisory(store, name)
        finally:
            release.set()
        _, token = login.result(timeout=15)
        disabled.result(timeout=15)
    with pytest.raises(AccessError):
        auth.authenticate(token)
    with store._connect() as connection:
        assert connection.execute("SELECT COUNT(*) FROM sessions WHERE user_id=?", (member.user_id,)).fetchone()[0] == 0


def test_login_waiting_behind_suspension_cannot_issue_a_new_session(state_pg, monkeypatch):
    store, auth, admin, _, member, token = state_pg
    worker = observe(store, monkeypatch)
    held, release = threading.Event(), threading.Event()
    original = auth._fence_tasks
    name = "identity-waiting-login-" + uuid.uuid4().hex

    def fence(connection, user_id, tenant_id, version):
        original(connection, user_id, tenant_id, version)
        held.set()
        assert release.wait(6)

    monkeypatch.setattr(auth, "_fence_tasks", fence)

    def login():
        worker.name = name
        return auth.login(member.email, "identity postgres password")

    with ThreadPoolExecutor(max_workers=2) as pool:
        disabled = pool.submit(suspend, auth, admin, member)
        try:
            assert held.wait(5)
            waiting_login = pool.submit(login)
            wait_advisory(store, name)
        finally:
            release.set()
        disabled.result(timeout=15)
        with pytest.raises(AccessError, match="停用"):
            waiting_login.result(timeout=15)
    with pytest.raises(AccessError):
        auth.authenticate(token)


def test_pg_status_audit_failure_restores_account_session_task_and_events(state_pg, monkeypatch):
    store, auth, admin, _, member, token = state_pg
    task = store.create("tasks", {"status": "running", "lease_epoch": 3}, member)
    before = store.system_get("tasks", task["id"], admin.tenant_id)
    events = store.events(admin)
    original = store._event

    def event(connection, actor, task_id, event_type, *args, **kwargs):
        if event_type == "identity.member.status_changed":
            raise RuntimeError("不可丢失的状态审计")
        return original(connection, actor, task_id, event_type, *args, **kwargs)

    monkeypatch.setattr(store, "_event", event)
    with pytest.raises(RuntimeError, match="审计"):
        suspend(auth, admin, member)
    assert auth.authenticate(token) == member
    assert store.system_get("tasks", task["id"], admin.tenant_id) == before
    assert store.events(admin) == events


def test_real_postgres_reenable_does_not_revive_cached_http_identity(state_pg):
    store, auth, admin, _, member, token = state_pg
    cached = auth.authenticate(token)
    suspend(auth, admin, member)
    auth.set_member_status(admin, member.user_id, {"enabled": True, "version": 1, "reason": "重新启用，须重新登录"})
    with pytest.raises(AccessError, match="代际"):
        store.create_once("examples", {"late": True}, cached, "old-http-request")
    current, fresh = auth.login(member.email, "identity postgres password")
    assert current.identity_version == 2 and auth.authenticate(fresh) == current
    assert store.create_once("examples", {"fresh": True}, current, "new-http-request")[1] is True
