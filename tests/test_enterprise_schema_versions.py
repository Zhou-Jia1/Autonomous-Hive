from concurrent.futures import ThreadPoolExecutor

import pytest

from hive.auth import Auth
from hive.enterprise.records import RECORDS, RecordService
from hive.store import AccessError, ConflictError


def schema(service, user):
    return service.publish_schema(
        user,
        {
            "key": "version_case",
            "name": "版本对象",
            "fields": [
                {"key": "name", "label": "名称", "type": "string", "required": True},
                {"key": "amount", "label": "数量", "type": "number"},
            ],
        },
    )


def record(service, user, **overrides):
    return service.create(
        user,
        {
            "object_key": "version_case",
            "title": "旧记录",
            "values": {"name": "原值", "amount": 0},
            **overrides,
        },
    )


def revised(service, user, definition, **changes):
    return service.revise_schema(
        user,
        definition["key"],
        {
            "version": definition["version"],
            "fields": [
                *definition["fields"],
                {"key": "enabled", "label": "已启用", "type": "boolean", "required": True},
            ],
            **changes,
        },
    )


def test_new_schema_does_not_rewrite_old_record_and_explicit_migration_retains_history(environment):
    store, user, *_ = environment
    service = RecordService(store)
    original = schema(service, user)
    old = record(service, user)
    latest = revised(service, user, original)
    assert latest["revision"] == 2
    assert service.get(user, old["id"])["schema_snapshot"] == original["fields"]
    edited = service.edit(
        user, old["id"], {"version": old["version"], "values": {"name": "旧版仍可修改", "amount": 0}}
    )
    assert edited["schema_revision"] == 1
    with pytest.raises(ValueError, match="不能为空"):
        service.migrate(
            user,
            old["id"],
            {"version": edited["version"], "target_revision": 2, "values": {"name": "未补新字段"}},
        )
    migrated = service.migrate(
        user,
        old["id"],
        {
            "version": edited["version"],
            "target_revision": 2,
            "values": {"name": "已迁移", "amount": 0, "enabled": False},
        },
    )
    assert migrated["schema_revision"] == 2 and migrated["values"]["enabled"] is False
    assert migrated["values"]["amount"] == 0
    assert service.history(user, old["id"])[-1]["action"] == "migrated"
    assert [item["revision"] for item in service.schema_history(user, original["key"])] == [1, 2]


def test_schema_publish_is_admin_only_and_stale_publish_or_record_migration_conflicts(environment):
    store, user, *_ = environment
    auth = Auth(store)
    member, _ = auth.register(
        "schema-member@example.test", "schema test password", "成员", invite_token=auth.invite(user)
    )
    service = RecordService(store)
    original = schema(service, user)
    old = record(service, user)
    with pytest.raises(AccessError):
        revised(service, member, original)
    latest = revised(service, user, original)
    with pytest.raises(ConflictError):
        revised(service, user, original)
    with pytest.raises(ConflictError):
        service.migrate(
            user, old["id"], {"version": 999, "target_revision": 2, "values": {"name": "a", "enabled": False}}
        )
    with pytest.raises(ConflictError):
        service.migrate(
            user,
            old["id"],
            {
                "version": old["version"],
                "target_revision": latest["revision"] + 1,
                "values": {"name": "a", "enabled": False},
            },
        )


@pytest.mark.parametrize("state", ["approved", "archived", "in_review", "locked"])
def test_migration_cannot_bypass_business_and_domain_locks(environment, state):
    store, user, *_ = environment
    service = RecordService(store)
    original = schema(service, user)
    old = record(service, user)
    revised(service, user, original)
    changes = (
        {"domain_locks": {"budget_reservation": "reference"}} if state == "locked" else {"status": state}
    )
    old = store.update(RECORDS, old["id"], user, changes)
    with pytest.raises(ConflictError):
        service.migrate(
            user,
            old["id"],
            {"version": old["version"], "target_revision": 2, "values": {"name": "a", "enabled": False}},
        )
    if state == "locked":
        with pytest.raises(ConflictError):
            service.edit(user, old["id"], {"version": old["version"], "title": "覆盖占用"})
        with pytest.raises(ConflictError):
            service.archive(user, old["id"], old["version"])


def test_unique_rule_publish_checks_numeric_equality_and_old_revision_cannot_bypass_it(environment):
    store, user, *_ = environment
    service = RecordService(store)
    original = schema(service, user)
    first = record(service, user, values={"name": "一", "amount": 1})
    second = record(service, user, values={"name": "二", "amount": 1.0})
    fields = [{**field, "unique": field["key"] == "amount"} for field in original["fields"]]
    with pytest.raises(ConflictError):
        revised(service, user, original, fields=fields)
    second = service.edit(
        user, second["id"], {"version": second["version"], "values": {"name": "二", "amount": 2}}
    )
    revised(service, user, original, fields=fields)
    with pytest.raises(ConflictError):
        service.edit(user, second["id"], {"version": second["version"], "values": first["values"]})


def test_concurrent_schema_publish_only_one_same_version_succeeds(environment):
    store, user, *_ = environment
    service = RecordService(store)
    original = schema(service, user)

    def publish(_):
        try:
            return revised(service, user, original)["revision"]
        except ConflictError:
            return "conflict"

    with ThreadPoolExecutor(max_workers=2) as executor:
        results = list(executor.map(publish, [1, 2]))
    assert sorted(map(str, results)) == ["2", "conflict"]


def test_schema_and_migration_are_tenant_isolated(environment):
    store, user, *_ = environment
    service = RecordService(store)
    original = schema(service, user)
    old = record(service, user)
    outsider, _ = Auth(store).register("outsider-schema@example.test", "schema outsider password", "外部")
    with pytest.raises(ValueError):
        revised(service, outsider, original)
    with pytest.raises(ValueError):
        service.migrate(
            outsider,
            old["id"],
            {"version": old["version"], "target_revision": 2, "values": {"name": "a", "enabled": False}},
        )


def test_budget_locks_and_audit_do_not_expose_other_private_procurement_actors(environment):
    from hive.enterprise.apps import APP_BY_KEY

    store, owner, *_ = environment
    auth = Auth(store)
    actor, _ = auth.register(
        "budget-actor@test.local", "budget actor password", "采购经办", invite_token=auth.invite(owner)
    )
    reader, _ = auth.register(
        "budget-reader@test.local", "budget reader password", "预算读者", invite_token=auth.invite(owner)
    )
    service = RecordService(store)
    service.install(owner, APP_BY_KEY["finance"])
    budget = service.create(
        owner,
        {
            "object_key": "budget_plan",
            "title": "共享预算",
            "scope": "team",
            "values": {
                "department": "部门",
                "period": "2026-11",
                "purpose": "预算",
                "planned_amount": "100",
                "currency": "CNY",
            },
        },
    )
    with store._transaction() as connection:
        budget = store._update(
            connection,
            budget,
            actor,
            {"domain_locks": {"budget_reservations": {"hidden-ledger": True}}},
            budget["version"],
        )
        service._revision(connection, actor, budget, "budget_reserved")
    public = service.get(reader, budget["id"])
    assert public["domain_locks"]["budget_reservations"] is True
    assert "hidden-ledger" not in str(public)
    assert [item["action"] for item in service.history(reader, budget["id"])] == ["created"]
    assert service.history(actor, budget["id"])[-1]["action"] == "budget_reserved"
    assert service.history(owner, budget["id"])[-1]["actor_id"] == actor.user_id
    assert not any(
        event.get("owner_id") == actor.user_id
        and event["payload"].get("kind") == "enterprise_record_revisions"
        for event in store.events(reader)
    )
    assert not any(event["type"] == "enterprise.record.budget_reserved" for event in store.events(reader))
