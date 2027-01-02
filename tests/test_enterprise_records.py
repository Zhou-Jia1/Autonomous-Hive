import asyncio
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from threading import Barrier, Event

import pytest
from pydantic import ValidationError

from hive.auth import Auth
from hive.enterprise.apps import APPS
from hive.enterprise.records import (
    HISTORY,
    INSTALLATIONS,
    RECORDS,
    SCHEMAS,
    BusinessField,
    RecordCreate,
    RecordService,
    SchemaCreate,
)
from hive.models import TaskCreate
from hive.runtime import Runtime
from hive.store import AccessError, ConflictError, NotFoundError, Principal, Store


def field(key, kind="string", **settings):
    return {"key": key, "label": key, "type": kind, **settings}


def publish_case(service, user):
    return service.publish_schema(user, {
        "key": "case", "name": "类型测试对象", "fields": [
            field("name", required=True, max_length=8),
            field("count", "integer", required=True, minimum=0, maximum=100),
            field("amount", "number", minimum=0, maximum=100),
            field("enabled", "boolean", required=True),
            field("day", "date"),
            field("stage", "enum", options=["草稿", "就绪"]),
            field("notes", "text", max_length=20),
            field("code", unique=True),
        ],
    })


def case_values(**overrides):
    return {"name": "测试", "count": 0, "amount": 0, "enabled": False,
            "day": "2026-11-10", "stage": "草稿", **overrides}


def create_case(service, user, values=None, **extra):
    return service.create(user, {"object_key": "case", "title": "业务测试", "values": values or case_values(), **extra})


def add_member(store, admin, email="records-member@example.com"):
    auth = Auth(store)
    return auth.register(email, "a long enough password", "业务成员", invite_token=auth.invite(admin))[0]


def test_business_values_preserve_false_zero_and_real_types(environment):
    store, user, *_ = environment
    service = RecordService(store)
    publish_case(service, user)
    record = create_case(service, user)
    saved = service.get(user, record["id"])
    assert saved["values"]["enabled"] is False
    assert type(saved["values"]["count"]) is int and saved["values"]["count"] == 0
    assert saved["values"]["amount"] == 0
    assert saved["schema_revision"] == 1
    assert saved["schema_snapshot"]


@pytest.mark.parametrize("changes", [
    {"count": True}, {"count": 1.5}, {"count": "1"}, {"count": -1}, {"count": 101},
    {"amount": True}, {"amount": "2.5"}, {"amount": 101}, {"amount": -0.1},
    {"enabled": 0}, {"enabled": "false"}, {"name": False}, {"name": "超过八个字符的测试名字"},
    {"notes": []}, {"stage": "未知选项"}, {"day": "2026-02-30"}, {"day": "20261110"},
    {"name": None}, {"name": ""}, {"unlisted": 1},
])
def test_schema_enforces_actual_types_constraints_and_unknown_fields(environment, changes):
    store, user, *_ = environment
    service = RecordService(store)
    publish_case(service, user)
    with pytest.raises(ValueError):
        create_case(service, user, case_values(**changes))
    assert store.list(RECORDS, user) == []
    assert store.list(HISTORY, user) == []


def test_extreme_numbers_and_nonfinite_values_fail_without_partial_records(environment):
    store, user, *_ = environment
    service = RecordService(store)
    publish_case(service, user)
    for value in [10**400, float("inf"), float("nan")]:
        with pytest.raises(ValueError):
            create_case(service, user, case_values(amount=value))
    assert not store.list(RECORDS, user)


@pytest.mark.parametrize("kind", ["number", "integer", "boolean", "date", "enum"])
def test_optional_typed_fields_use_null_rather_than_untyped_empty_strings(environment, kind):
    store, user, *_ = environment
    service = RecordService(store)
    definition = field("optional", kind, **({"options": ["有效"]} if kind == "enum" else {}))
    service.publish_schema(user, {"key": "optional_case", "name": "可选字段", "fields": [definition]})
    with pytest.raises(ValueError):
        service.create(user, {"object_key": "optional_case", "title": "无效空串", "values": {"optional": ""}})
    record = service.create(user, {"object_key": "optional_case", "title": "有效空值", "values": {"optional": None}})
    assert record["values"]["optional"] is None


def test_schema_contracts_reject_invalid_field_definitions_and_metadata():
    with pytest.raises(ValidationError):
        BusinessField(key="name", label="名称", type="arbitrary")
    with pytest.raises(ValidationError):
        BusinessField(key="name", label="名称", type="enum", options=["重复", "重复"])
    with pytest.raises(ValidationError):
        BusinessField(key="name", label="名称", type="number", minimum=2, maximum=1)
    with pytest.raises(ValidationError):
        BusinessField(key="name", label="名称", type="integer", reference_key="case")
    with pytest.raises(ValidationError):
        SchemaCreate(key="case", name="重复字段", fields=[field("same"), field("same")])
    with pytest.raises(ValidationError):
        RecordCreate(object_key="case", title="越权元数据", owner_id="other")


def test_idempotency_replays_semantically_identical_requests_but_rejects_reuse(environment):
    store, user, *_ = environment
    service = RecordService(store)
    publish_case(service, user)
    values = case_values(code="ONE")
    first = create_case(service, user, values, idempotency_key="request-1", scope="team")
    reordered = dict(reversed(list(values.items())))
    replay = create_case(service, user, reordered, idempotency_key="request-1", scope="team")
    assert replay["id"] == first["id"] and replay["version"] == 1
    assert len(service.history(user, first["id"])) == 1
    with pytest.raises(ConflictError):
        create_case(service, user, case_values(code="TWO"), idempotency_key="request-1", scope="team")
    with pytest.raises(ConflictError):
        create_case(service, user, values, idempotency_key="request-1", scope="private")
    assert len(store.list(RECORDS, user)) == len(store.list(HISTORY, user)) == 1


def test_reference_permissions_types_archived_targets_and_shared_visibility(environment):
    store, user, *_ = environment
    service = RecordService(store)
    member = add_member(store, user)
    service.publish_schema(user, {"key": "customer", "name": "客户", "fields": [field("name", required=True)]})
    service.publish_schema(user, {"key": "order", "name": "订单", "fields": [field("customer_id", reference_key="customer")]})
    service.publish_schema(user, {"key": "wrong", "name": "错误类型", "fields": [field("name")]})
    own_private = service.create(user, {"object_key": "customer", "title": "个人客户", "values": {"name": "私有"}})
    team = service.create(user, {"object_key": "customer", "title": "共享客户", "values": {"name": "共享"}, "scope": "team"})
    wrong = service.create(user, {"object_key": "wrong", "title": "类型不符", "values": {"name": "其他"}})

    def order(actor, target, scope="private"):
        return service.create(actor, {"object_key": "order", "title": "订单", "values": {"customer_id": target["id"]}, "scope": scope})

    with pytest.raises(AccessError):
        order(member, own_private)
    with pytest.raises(AccessError, match="不能引用私有"):
        order(user, own_private, "team")
    assert order(user, own_private)["values"]["customer_id"] == own_private["id"]
    shared_order = order(member, team, "team")
    with pytest.raises(ValueError, match="类型或状态"):
        order(user, wrong)
    with pytest.raises(AccessError):
        service.edit(member, shared_order["id"], {"version": 1, "values": {"customer_id": own_private["id"]}})
    assert service.get(member, shared_order["id"])["version"] == 1
    service.archive(user, team["id"], 1)
    with pytest.raises(ValueError, match="类型或状态"):
        order(user, team)
    with pytest.raises(AccessError):
        service.history(member, own_private["id"])
    assert all(entry["values"].get("name") != "私有" for entry in store.list(HISTORY, member))


def test_reference_cross_tenant_and_private_updates_are_rejected(environment):
    store, user, *_ = environment
    service = RecordService(store)
    other, _ = Auth(store).register("other-business@example.com", "a long enough password", "其他团队")
    for actor in (user, other):
        service.publish_schema(actor, {"key": "customer", "name": "客户", "fields": [field("name")]})
        service.publish_schema(actor, {"key": "order", "name": "订单", "fields": [field("customer_id", reference_key="customer")]})
    foreign = service.create(other, {"object_key": "customer", "title": "跨租户", "values": {"name": "不能访问"}, "scope": "team"})
    with pytest.raises(NotFoundError):
        service.create(user, {"object_key": "order", "title": "非法引用", "values": {"customer_id": foreign["id"]}})
    own_private = service.create(user, {"object_key": "customer", "title": "私有", "values": {"name": "私有"}})
    shared = service.create(user, {"object_key": "order", "title": "共享订单", "values": {}, "scope": "team"})
    with pytest.raises(AccessError, match="不能引用私有"):
        service.edit(user, shared["id"], {"version": 1, "values": {"customer_id": own_private["id"]}})
    assert service.get(user, shared["id"])["values"] == {}
    assert len(service.history(user, shared["id"])) == 1
    assert service.records(other)[1] == 1
    with pytest.raises(NotFoundError):
        service.get(user, foreign["id"])


def test_unique_constraints_hold_across_private_records_and_concurrent_store_instances(environment):
    store, user, *_ = environment
    service = RecordService(store)
    publish_case(service, user)
    member = add_member(store, user)
    first = create_case(service, user, case_values(code="PRIVATE-UNIQUE"))
    with pytest.raises(ConflictError):
        create_case(service, member, case_values(code="PRIVATE-UNIQUE"))
    stores = [Store(store.data_dir), Store(store.data_dir)]
    gate = Barrier(2)

    def create(other_store):
        gate.wait(timeout=10)
        try:
            create_case(RecordService(other_store), user, case_values(code="RACING"))
            return "created"
        except ConflictError:
            return "conflict"

    with ThreadPoolExecutor(max_workers=2) as executor:
        assert sorted(executor.map(create, stores)) == ["conflict", "created"]
    assert len(store.list(RECORDS, user)) == 2
    service.archive(user, first["id"], first["version"])
    assert create_case(service, member, case_values(code="PRIVATE-UNIQUE"))["version"] == 1


def test_history_is_immutable_schema_snapshot_pinned_and_edits_require_current_version(environment):
    store, user, *_ = environment
    service = RecordService(store)
    schema = publish_case(service, user)
    record = create_case(service, user, case_values(name="旧版本内容"))
    new_fields = deepcopy(schema["fields"])
    new_fields[0]["max_length"] = 2
    store.update(SCHEMAS, schema["id"], user, {"fields": new_fields, "revision": 2})
    with pytest.raises(ValueError):
        create_case(service, user, case_values(name="新对象超长"))
    edited = service.edit(user, record["id"], {"version": 1, "title": "保留原字段定义"})
    assert edited["schema_revision"] == 1
    assert edited["schema_snapshot"][0]["max_length"] == 8
    with pytest.raises(ConflictError):
        service.edit(user, record["id"], {"version": 1, "title": "过期修改"})
    edited = service.edit(user, record["id"], {"version": 2, "values": case_values(name="已修改")})
    archived = service.archive(user, record["id"], edited["version"])
    history = service.history(user, record["id"])
    assert [revision["record_version"] for revision in history] == [1, 2, 3, 4]
    assert history[0]["title"] == "业务测试"
    assert history[0]["values"]["name"] == "旧版本内容"
    assert history[-1]["status"] == archived["status"] == "archived"
    assert all(revision["schema_revision"] == 1 for revision in history)


@pytest.mark.parametrize("status,active", [("in_review", "process-id"), ("approved", None), ("archived", None)])
def test_editing_protected_business_states_is_rejected(environment, status, active):
    store, user, *_ = environment
    service = RecordService(store)
    publish_case(service, user)
    record = create_case(service, user)
    updated = store.update(RECORDS, record["id"], user, {"status": status, "active_process_id": active})
    with pytest.raises(ConflictError):
        service.edit(user, record["id"], {"version": updated["version"], "title": "不能修改"})
    if active or status == "archived":
        with pytest.raises(ConflictError):
            service.archive(user, record["id"], updated["version"])
    assert len(service.history(user, record["id"])) == 1


def test_current_membership_and_role_are_used_for_configuration_and_shared_record_writes(environment):
    store, user, *_ = environment
    service = RecordService(store)
    publish_case(service, user)
    member = add_member(store, user)
    record = create_case(service, user, scope="team")
    forged = Principal(member.user_id, member.tenant_id, member.name, member.email, "admin")
    with pytest.raises(AccessError):
        service.publish_schema(forged, {"key": "bad", "name": "越权", "fields": [field("name")]})
    with pytest.raises(AccessError):
        service.install(forged, APPS[0])
    with pytest.raises(AccessError):
        service.edit(forged, record["id"], {"version": 1, "title": "越权编辑"})
    with pytest.raises(AccessError):
        service.archive(forged, record["id"], 1)
    with store._transaction() as connection:
        connection.execute("UPDATE users SET role='admin' WHERE id=?", (member.user_id,))
    assert service.edit(member, record["id"], {"version": 1, "title": "当前管理员可编辑"})["version"] == 2
    Auth(store).remove_member(user, member.user_id)
    with pytest.raises(AccessError):
        create_case(service, member)


def test_all_business_packages_install_transactionally_and_idempotently(environment):
    store, user, *_ = environment
    service = RecordService(store)
    expected = {}
    assert len({app["key"] for app in APPS}) == len(APPS)
    for app in APPS:
        for definition in app["schemas"]:
            SchemaCreate.model_validate(definition)
            assert definition["key"] not in expected
            expected[definition["key"]] = definition
        first = service.install(user, app)
        second = service.install(user, app)
        assert first == second
        assert first["app"]["version"] == 1
    assert len(store.list(INSTALLATIONS, user)) == len(APPS)
    assert len(service.schemas(user)) == len(expected)
    assert not store.list(RECORDS, user)


def test_installation_conflict_rolls_back_earlier_schemas_and_event_writes(environment):
    store, user, *_ = environment
    service = RecordService(store)
    service.publish_schema(user, {"key": "collision", "name": "原定义", "fields": [field("name")]})
    before = len(store.events(user, limit=1000))
    package = {"key": "rollback", "name": "事务失败", "schemas": [
        {"key": "first_new", "name": "应回滚", "fields": [field("name")]},
        {"key": "collision", "name": "冲突定义", "fields": [field("different")]},
    ]}
    with pytest.raises(ConflictError):
        service.install(user, package)
    assert [schema["key"] for schema in service.schemas(user)] == ["collision"]
    assert not store.list(INSTALLATIONS, user)
    assert len(store.events(user, limit=1000)) == before


def test_schema_publication_same_definition_is_idempotent_and_different_definition_conflicts(environment):
    store, user, *_ = environment
    service = RecordService(store)
    first = publish_case(service, user)
    assert publish_case(service, user) == first
    with pytest.raises(ConflictError):
        service.publish_schema(user, {"key": "case", "name": "不同定义", "fields": [field("name")]})
    assert len(service.schemas(user)) == 1


@pytest.mark.asyncio
async def test_failed_enterprise_maintenance_does_not_stop_hive_maintenance_or_work_claiming(environment, monkeypatch):
    store, user, vault, *_ = environment
    runtime = Runtime(store, vault, store.data_dir)
    failure_seen = Event()
    turn_started = asyncio.Event()
    maintenance_finished = Event()
    original_maintenance = runtime.maintenance

    def broken_enterprise_tick():
        failure_seen.set()
        raise RuntimeError("enterprise query unavailable")

    def ordinary_maintenance():
        result = original_maintenance()
        maintenance_finished.set()
        return result

    async def execute_without_model(principal, claimed):
        assert principal.user_id == user.user_id
        assert claimed["id"] == task["id"]
        turn_started.set()

    monkeypatch.setattr(runtime.enterprise_processes, "tick", broken_enterprise_tick)
    monkeypatch.setattr(runtime, "maintenance", ordinary_maintenance)
    monkeypatch.setattr(runtime, "execute_turn", execute_without_model)
    try:
        # Start the independent maintenance consumer as in a full deployment.
        # A manual tick only claims work. It must not run maintenance inline.
        await runtime.start()
        assert await asyncio.to_thread(failure_seen.wait, 5)
        task = runtime.create_task(user, TaskCreate(title="正常蜂巢工作", goal="处理与企业流程无关的任务", mode="hive"))
        await asyncio.wait_for(turn_started.wait(), 5)
        assert await asyncio.to_thread(maintenance_finished.wait, 5)
        async with asyncio.timeout(5):
            while True:
                queues = runtime.supervisor.snapshot()
                if queues["enterprise.process"]["state"] == "backoff" and queues["hive.maintenance"]["state"] == "ready":
                    break
                await asyncio.sleep(0.01)
        assert queues["enterprise.process"]["consecutive_failures"] >= 1
        assert store.get("tasks", task["id"], user)["status"] == "running"
        assert not runtime.enterprise_loop_task.done()
    finally:
        await runtime.stop()
