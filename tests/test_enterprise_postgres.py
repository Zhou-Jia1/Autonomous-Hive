"""Enterprise invariants and lock-order regressions against a real PostgreSQL server."""

import os
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor

import psycopg
import pytest
from psycopg import sql
from psycopg.conninfo import make_conninfo

from hive.auth import Auth, SecretVault
from hive.enterprise.apps import APP_BY_KEY, APPS
from hive.enterprise.processes import ProcessService
from hive.enterprise.records import INSTALLATIONS, RECORDS, RecordService
from hive.postgres import PostgresStore
from hive.runtime import Runtime
from hive.store import AccessError, ConflictError


@pytest.fixture(scope="module")
def enterprise_pg_url(tmp_path_factory):
    database_url = os.environ.get("HIVE_TEST_DATABASE_URL")
    if database_url:
        yield database_url
        return
    pgserver = pytest.importorskip("pgserver", reason="Set HIVE_TEST_DATABASE_URL for PostgreSQL integration")
    server = pgserver.get_server(tmp_path_factory.mktemp("enterprise-postgres") / "pgdata", cleanup_mode="stop")
    yield server.get_uri()


@pytest.fixture
def pg_store(tmp_path, enterprise_pg_url):
    schema = "enterprise_test_" + uuid.uuid4().hex
    with psycopg.connect(enterprise_pg_url, autocommit=True) as connection:
        connection.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(schema)))
    scoped = make_conninfo(enterprise_pg_url, options=f"-c search_path={schema}")
    store = PostgresStore(tmp_path, scoped)
    try:
        yield store
    finally:
        store.close()
        with psycopg.connect(enterprise_pg_url, autocommit=True) as connection:
            connection.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(sql.Identifier(schema)))


def people(store):
    auth = Auth(store)
    owner, _ = auth.register("owner@enterprise-pg.test", "enterprise postgres password", "管理员")
    member, _ = auth.register(
        "member@enterprise-pg.test", "enterprise postgres password", "业务成员", invite_token=auth.invite(owner)
    )
    return owner, member


def contract(service, owner, title="采购合同", scope="team"):
    return service.create(owner, {
        "object_key": "contract", "title": title, "scope": scope,
        "values": {"counterparty": "测试供应商", "terms": "交付后验收", "amount": "0", "currency": "CNY"},
    })


def test_postgres_enterprise_packages_install_idempotently_and_roll_back_as_one_transaction(pg_store):
    owner, member = people(pg_store)
    records = RecordService(pg_store)
    expected_keys = {schema["key"] for app in APPS for schema in app["schemas"]}
    for app in APPS:
        first = records.install(owner, app)
        assert records.install(owner, app) == first
    assert {schema["key"] for schema in records.schemas(owner)} == expected_keys
    assert len(pg_store.list(INSTALLATIONS, owner)) == len(APPS)
    assert pg_store.list(RECORDS, owner) == []
    with pytest.raises(AccessError):
        records.install(member, APPS[0])
    before_events = len(pg_store.events(owner, limit=1000))
    with pytest.raises(ConflictError):
        records.install(owner, {"key": "broken", "name": "回滚测试", "schemas": [
            {"key": "must_rollback", "name": "不能半提交", "fields": [{"key": "name", "label": "名称"}]},
            {"key": "customer", "name": "冲突客户定义", "fields": [{"key": "other", "label": "不同字段"}]},
        ]})
    assert "must_rollback" not in {schema["key"] for schema in records.schemas(owner)}
    assert len(pg_store.list(INSTALLATIONS, owner)) == len(APPS)
    assert len(pg_store.events(owner, limit=1000)) == before_events


def test_postgres_unique_constraints_serialize_different_users_and_keep_private_values_private(pg_store):
    owner, member = people(pg_store)
    records = RecordService(pg_store)
    records.install(owner, APP_BY_KEY["crm"])
    gate = threading.Barrier(2)

    def create(actor):
        gate.wait(timeout=5)
        try:
            return records.create(actor, {
                "object_key": "customer", "title": "私有客户", "scope": "private",
                "values": {"customer_code": "CONCURRENT", "company_name": actor.name},
            })
        except ConflictError:
            return None

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(create, (owner, member)))
    assert sum(result is not None for result in results) == 1
    winner = next(result for result in results if result is not None)
    other = member if winner["owner_id"] == owner.user_id else owner
    assert records.records(other)[0] == []
    with pytest.raises(AccessError):
        records.get(other, winner["id"])


def test_postgres_cross_object_reference_edits_do_not_take_each_others_write_locks(pg_store, monkeypatch):
    owner, member = people(pg_store)
    records = RecordService(pg_store)
    for key, target in [("left_object", "right_object"), ("right_object", "left_object")]:
        records.publish_schema(owner, {"key": key, "name": key, "fields": [
            {"key": "name", "label": "名称", "required": True},
            {"key": "code", "label": "编码", "unique": True},
            {"key": "peer", "label": "关联", "reference_key": target},
        ]})
    left = records.create(owner, {"object_key": "left_object", "title": "左", "scope": "team",
                                  "values": {"name": "左", "code": "LEFT"}})
    right = records.create(member, {"object_key": "right_object", "title": "右", "scope": "team",
                                    "values": {"name": "右", "code": "RIGHT"}})
    gate = threading.Barrier(2)

    def edit(actor, source, target):
        service = RecordService(pg_store)
        original = service._reference
        first = True

        def synchronized_reference(connection, principal, record_id):
            nonlocal first
            if first:
                first = False
                # Both transactions already hold their own schema and source row.
                gate.wait(timeout=5)
            return original(connection, principal, record_id)

        monkeypatch.setattr(service, "_reference", synchronized_reference)
        return service.edit(actor, source["id"], {
            "version": source["version"],
            "values": {**source["values"], "peer": target["id"]},
        })

    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(edit, owner, left, right), pool.submit(edit, member, right, left)]
        updated_left, updated_right = [future.result(timeout=20) for future in futures]
    assert updated_left["values"]["peer"] == right["id"]
    assert updated_right["values"]["peer"] == left["id"]
    assert updated_left["version"] == updated_right["version"] == 2


def test_postgres_human_approval_and_rejected_branch_preserve_business_revision_history(pg_store):
    owner, reviewer = people(pg_store)
    records = RecordService(pg_store)
    records.install(owner, APP_BY_KEY["contracts"])
    processes = ProcessService(pg_store, None)
    definition = processes.create_definition(owner, {
        "name": "合同审批", "object_key": "contract", "nodes": [
            {"id": "review", "type": "approval", "assignee_ids": [reviewer.user_id],
             "next": "approved", "reject_next": "rejected"},
            {"id": "approved", "type": "end", "outcome": "approved"},
            {"id": "rejected", "type": "end", "outcome": "rejected"},
        ],
    })
    for decision, expected in [("approve", "approved"), ("reject", "rejected")]:
        business = contract(records, owner, decision)
        started = processes.start(owner, {"definition_id": definition["id"], "record_id": business["id"],
                                           "idempotency_key": decision})
        with pytest.raises(ConflictError):
            records.edit(owner, business["id"], {"version": 2, "title": "审批中不能换版本"})
        with pytest.raises(AccessError):
            processes.act(owner, started["id"], {"action": decision, "version": started["version"]})
        result = processes.act(reviewer, started["id"], {"action": decision, "version": started["version"]})
        assert result["status"] == ("completed" if expected == "approved" else "rejected")
        saved = records.get(owner, business["id"])
        assert saved["status"] == expected and saved["active_process_id"] is None
        history = records.history(owner, business["id"])
        assert [entry["record_version"] for entry in history] == [1, 2, 3]
        assert [entry["status"] for entry in history] == ["draft", "in_review", expected]


def ai_setup(store):
    owner, member = people(store)
    records = RecordService(store)
    records.install(owner, APP_BY_KEY["contracts"])
    runtime = Runtime(store, SecretVault(store.data_dir), store.data_dir)
    grant = store.create("grants", {"name": "实际测试授权", "tools": ["files.read"],
                                   "daily_tokens": None, "revoked": False}, owner)
    provider = store.create("providers", {"name": "不调用模型的连接", "enabled": True}, owner)
    processes = ProcessService(store, runtime)
    definition = processes.create_definition(owner, {"name": "AI合同检查", "nodes": [
        {"id": "check", "type": "ai", "goal": "核对合同并提供证据", "next": "end",
         "output_schema": {"type": "object", "properties": {"ok": {"type": "boolean"}}, "required": ["ok"]}},
        {"id": "end", "type": "end"},
    ]})
    business = contract(records, owner, scope="private")
    process = processes.start(owner, {"definition_id": definition["id"], "record_id": business["id"],
                                      "grant_id": grant["id"], "provider_id": provider["id"],
                                      "idempotency_key": "ai-1"})
    processes.tick()
    return owner, member, records, runtime, processes, process, business, grant, provider


def test_postgres_ai_bridge_deduplicates_preserves_private_scope_and_commits_verified_result(pg_store):
    owner, member, records, _, processes, process, business, grant, _ = ai_setup(pg_store)
    processes.tick()
    waiting = processes.get(owner, process["id"])
    tasks = pg_store.list("tasks", owner)
    assert len(tasks) == 1 and tasks[0]["id"] == waiting["ai_task_id"]
    task = tasks[0]
    assert task["scope"] == "private" and task["status"] == "queued"
    assert pg_store.list("tasks", member) == []
    artifact = pg_store.create("artifacts", {"status": "verified", "output": {"ok": True},
                                              "summary": "已核对", "goal_version": 1}, owner, task_id=task["id"])
    pg_store.update("tasks", task["id"], owner, {"status": "completed", "verified_artifact": artifact["id"]})
    processes.tick()
    finished = processes.get(owner, process["id"])
    assert finished["status"] == "completed"
    assert finished["results"]["check"]["artifact_id"] == artifact["id"]
    assert records.get(owner, business["id"])["status"] == "approved"
    assert [entry["status"] for entry in records.history(owner, business["id"])] == ["draft", "in_review", "approved"]
    pg_store.update("grants", grant["id"], owner, {"revoked": True})
    new_business = contract(records, owner, "第二次", scope="private")
    with pytest.raises(AccessError):
        processes.start(owner, {"definition_id": finished["definition_id"], "record_id": new_business["id"],
                               "grant_id": grant["id"], "idempotency_key": "revoked"})
    assert len(pg_store.list("tasks", owner)) == 1


def test_postgres_ai_poll_and_budget_reservation_use_consistent_task_then_grant_lock_order(pg_store, monkeypatch):
    owner, _, _, _, processes, process, _, grant, _ = ai_setup(pg_store)
    waiting = processes.get(owner, process["id"])
    task_id = waiting["ai_task_id"]
    task_locked = threading.Event()
    poll_at_task = threading.Event()
    role = threading.local()
    original = pg_store._get

    def observed_get(connection, kind, document_id, principal, **kwargs):
        current = getattr(role, "name", "")
        if kind == "tasks" and document_id == task_id and current == "poll":
            poll_at_task.set()
        result = original(connection, kind, document_id, principal, **kwargs)
        if kind == "tasks" and document_id == task_id and current == "budget":
            task_locked.set()
            assert poll_at_task.wait(5), "流程未到达任务读取，锁顺序检查无法完成"
        return result

    monkeypatch.setattr(pg_store, "_get", observed_get)

    def reserve():
        role.name = "budget"
        return pg_store.reserve_budget(owner, task_id, grant["id"], "pg-lock-order-reservation", 1, time.time() + 60)

    def poll():
        role.name = "poll"
        assert task_locked.wait(5)
        processes._poll(waiting)

    with ThreadPoolExecutor(max_workers=2) as pool:
        allocation, poll_result = pool.submit(reserve), pool.submit(poll)
        reservation = allocation.result(timeout=20)
        poll_result.result(timeout=20)
    assert reservation["status"] == "reserved"
    assert pg_store.get("tasks", task_id, owner)["tokens_reserved"] == 1
    assert processes.get(owner, process["id"])["status"] == "waiting_ai"
