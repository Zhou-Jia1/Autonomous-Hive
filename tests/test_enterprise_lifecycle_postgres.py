"""Member lifecycle admission and handover against actual PostgreSQL locks."""

import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager

import pytest
from test_enterprise_postgres import enterprise_pg_url, pg_store  # noqa: F401

from hive.auth import Auth
from hive.enterprise.lifecycle import LifecycleService, membership_guard
from hive.enterprise.organisation import (
    AssignmentCreate,
    OrganisationService,
    PositionCreate,
    UnitCreate,
)
from hive.enterprise.records import RECORDS, RecordService
from hive.store import ConflictError, NotFoundError


@pytest.fixture
def lifecycle_pg(request):
    store = request.getfixturevalue("pg_store")
    auth = Auth(store)
    first, _ = auth.register("first@lifecycle-pg.test", "lifecycle postgres password", "第一管理员")
    second, _ = auth.register(
        "second@lifecycle-pg.test", "lifecycle postgres password", "第二管理员",
        invite_token=auth.invite(first),
    )
    member, _ = auth.register(
        "member@lifecycle-pg.test", "lifecycle postgres password", "待交接成员",
        invite_token=auth.invite(first),
    )
    with store._transaction() as connection:
        connection.execute("UPDATE users SET role='admin' WHERE id=?", (second.user_id,))
    second = store.principal(second.user_id)
    return store, auth, first, second, member


def _position(store, user):
    service = OrganisationService(store)
    unit = service.create_unit(user, UnitCreate(name="职责交接公司", type="company"))
    return service, service.create_position(user, PositionCreate(name="业务负责人", unit_id=unit["id"]))


def _record_service(store, administrator):
    service = RecordService(store)
    service.publish_schema(administrator, {
        "key": "handover_case", "name": "交接事项",
        "fields": [{"key": "description", "label": "事项说明", "required": True}],
    })
    return service


def _record(service, owner, title):
    return service.create(owner, {
        "object_key": "handover_case", "title": title, "scope": "team",
        "values": {"description": title},
    })


def _handover(source, target, record, key):
    return {
        "source_user_id": source.user_id,
        "target_user_id": target.user_id,
        "records": [{"record_id": record["id"], "version": record["version"]}],
        "reason": "人员职责交接并保留原业务状态",
        "idempotency_key": key,
    }


def _handover_count(store, tenant_id):
    with store._connect() as connection:
        return connection.execute(
            "SELECT COUNT(*) FROM documents WHERE kind=? AND tenant_id=?",
            ("enterprise_member_handovers", tenant_id),
        ).fetchone()[0]


def _observe_transactions(store, monkeypatch):
    """Give worker transactions names so tests can observe real lock waits."""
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


def _wait_for_advisory_wait(store, application_name):
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        with store._connect() as connection:
            row = connection.execute(
                "SELECT wait_event_type,wait_event FROM pg_stat_activity WHERE application_name=?",
                (application_name,),
            ).fetchone()
        if row and row["wait_event_type"] == "Lock" and row["wait_event"] == "advisory":
            return
        time.sleep(0.01)
    pytest.fail(f"事务 {application_name} 未实际等待成员生命周期门。")


def test_postgres_shared_member_admission_allows_independent_user_writes(lifecycle_pg):
    store, _, first, second, _ = lifecycle_pg
    entered = threading.Barrier(2)

    def write(user):
        with store._transaction() as connection:
            membership_guard(store, connection, user.tenant_id)
            connection.execute(
                "SELECT * FROM users WHERE id=? AND tenant_id=?", (user.user_id, user.tenant_id)
            ).fetchone()
            # A mistakenly exclusive default would block before both arrive here.
            entered.wait(timeout=5)
            connection.execute("UPDATE users SET name=? WHERE id=?", (user.name + "已确认", user.user_id))

    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(write, user) for user in (first, second)]
        for future in futures:
            future.result(timeout=15)
    assert store.principal(first.user_id).name == first.name + "已确认"
    assert store.principal(second.user_id).name == second.name + "已确认"


def test_postgres_assignment_commit_fences_concurrent_member_deletion(lifecycle_pg, monkeypatch):
    store, auth, first, second, member = lifecycle_pg
    organisation, position = _position(store, first)
    worker = _observe_transactions(store, monkeypatch)
    assignment_checked, release_assignment = threading.Event(), threading.Event()
    original = organisation._validate_assignment
    deletion_name = "lifecycle-delete-" + uuid.uuid4().hex

    def hold_assignment(connection, candidate, user):
        original(connection, candidate, user)
        assignment_checked.set()
        assert release_assignment.wait(6), "任职事务未获得提交信号。"

    monkeypatch.setattr(organisation, "_validate_assignment", hold_assignment)

    def assign():
        return organisation.create_assignment(
            first, AssignmentCreate(user_id=member.user_id, position_id=position["id"])
        )

    def remove():
        worker.name = deletion_name
        return auth.remove_member(second, member.user_id)

    with ThreadPoolExecutor(max_workers=2) as pool:
        assignment_future = pool.submit(assign)
        try:
            assert assignment_checked.wait(5), "任职校验未到达并发检查点。"
            deletion_future = pool.submit(remove)
            _wait_for_advisory_wait(store, deletion_name)
        finally:
            release_assignment.set()
        assignment = assignment_future.result(timeout=15)
        with pytest.raises(ConflictError):
            deletion_future.result(timeout=15)
    assert store.principal(member.user_id).user_id == member.user_id
    assert any(
        item["id"] == assignment["id"] and item["effective"]
        for item in organisation.snapshot(first)["assignments"]
    )


def test_postgres_member_deletion_fences_later_assignment_creation(lifecycle_pg, monkeypatch):
    store, auth, first, second, member = lifecycle_pg
    organisation, position = _position(store, first)
    worker = _observe_transactions(store, monkeypatch)
    deletion_locked, release_deletion = threading.Event(), threading.Event()
    original = auth._current
    assignment_name = "lifecycle-assignment-" + uuid.uuid4().hex

    def hold_current(connection, user, *, admin=False):
        result = original(connection, user, admin=admin)
        if getattr(worker, "name", None) == "deleting-member":
            deletion_locked.set()
            assert release_deletion.wait(6), "删除事务未获得提交信号。"
        return result

    monkeypatch.setattr(auth, "_current", hold_current)

    def remove():
        worker.name = "deleting-member"
        return auth.remove_member(second, member.user_id)

    def assign():
        worker.name = assignment_name
        return organisation.create_assignment(
            first, AssignmentCreate(user_id=member.user_id, position_id=position["id"])
        )

    with ThreadPoolExecutor(max_workers=2) as pool:
        deletion_future = pool.submit(remove)
        try:
            assert deletion_locked.wait(5), "删除事务未到达并发检查点。"
            assignment_future = pool.submit(assign)
            _wait_for_advisory_wait(store, assignment_name)
        finally:
            release_deletion.set()
        deletion_future.result(timeout=15)
        with pytest.raises(ValueError, match="有效成员"):
            assignment_future.result(timeout=15)
    with pytest.raises(NotFoundError):
        store.principal(member.user_id)
    assert organisation.snapshot(first)["assignments"] == []


def test_postgres_bidirectional_handover_preserves_records_without_deadlock(lifecycle_pg):
    store, _, first, second, _ = lifecycle_pg
    records = _record_service(store, first)
    left, right = _record(records, first, "左侧事项"), _record(records, second, "右侧事项")
    started = threading.Barrier(2)

    def handover(actor, target, record):
        started.wait(timeout=5)
        return LifecycleService(store).handover(actor, _handover(actor, target, record, record["id"]))

    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [
            pool.submit(handover, first, second, left),
            pool.submit(handover, second, first, right),
        ]
        results = [future.result(timeout=20) for future in futures]
    for original, target, result in zip((left, right), (second, first), results, strict=True):
        saved = records.get(target, original["id"])
        assert saved["owner_id"] == target.user_id
        assert saved["version"] == original["version"] + 1
        assert saved["values"] == original["values"]
        assert saved["status"] == original["status"]
        assert result["records"] == [{"record_id": original["id"], "version": saved["version"]}]
        assert result["replayed"] is False


def test_postgres_handover_version_conflict_has_one_winner_and_audit_failure_rolls_back(lifecycle_pg, monkeypatch):
    store, _, first, second, member = lifecycle_pg
    records = _record_service(store, first)
    original = _record(records, member, "版本冲突事项")
    started = threading.Barrier(2)

    def handover(administrator):
        started.wait(timeout=5)
        try:
            result = LifecycleService(store).handover(
                administrator, _handover(member, administrator, original, administrator.user_id)
            )
        except ConflictError:
            return None
        return administrator, result

    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(handover, administrator) for administrator in (first, second)]
        results = [future.result(timeout=20) for future in futures]
    assert sum(result is not None for result in results) == 1
    winner, _ = next(result for result in results if result is not None)
    saved = records.get(winner, original["id"])
    assert saved["owner_id"] == winner.user_id
    assert saved["version"] == original["version"] + 1
    assert _handover_count(store, first.tenant_id) == 1

    pending = _record(records, member, "审计必须原子提交")
    before_record = store.get(RECORDS, pending["id"], first)
    before_events = len(store.events(first, limit=1000))
    before_history = records.history(first, pending["id"])
    emit = store._event

    def fail_audit(connection, actor, task_id, event_type, payload, **kwargs):
        if event_type == "enterprise.member.handover":
            raise RuntimeError("交接审计写入失败")
        return emit(connection, actor, task_id, event_type, payload, **kwargs)

    monkeypatch.setattr(store, "_event", fail_audit)
    with pytest.raises(RuntimeError, match="审计"):
        LifecycleService(store).handover(first, _handover(member, first, pending, "must-rollback"))
    assert store.get(RECORDS, pending["id"], first) == before_record
    assert records.history(first, pending["id"]) == before_history
    assert len(store.events(first, limit=1000)) == before_events
    assert _handover_count(store, first.tenant_id) == 1
