from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

from test_enterprise_postgres import enterprise_pg_url as postgres_url_fixture
from test_enterprise_postgres import pg_store as postgres_fixture

from hive.auth import Auth
from hive.enterprise.permissions import AccessPolicy
from hive.enterprise.records import RecordService
from hive.store import ConflictError

pg_store = postgres_fixture
enterprise_pg_url = postgres_url_fixture


def test_real_postgres_policy_race_is_versioned_and_projection_is_consistent(pg_store):
    auth = Auth(pg_store)
    owner, _ = auth.register("policy-pg-owner@test.local", "postgres policy password", "管理员")
    second, _ = auth.register("policy-pg-second@test.local", "postgres policy password", "第二管理员",
                              invite_token=auth.invite(owner))
    with pg_store._transaction() as connection:
        connection.execute("UPDATE users SET role='admin' WHERE id=?", (second.user_id,))
    records = RecordService(pg_store)
    records.publish_schema(owner, {"key": "policy_case", "name": "权限并发", "fields": [
        {"key": "secret", "label": "受限字段"}, {"key": "name", "label": "公开字段"}]})
    record = records.create(owner, {"object_key": "policy_case", "title": "记录", "scope": "team",
                                     "values": {"secret": "不能泄露的PG值", "name": "公开"}})
    policies = AccessPolicy(pg_store)
    gate = Barrier(2)

    def save(user):
        gate.wait(timeout=5)
        try:
            return policies.save(user, "policy_case", {"version": 0, "fields": {"secret": {"read": []}}})
        except ConflictError:
            return None

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(save, (owner, second)))
    assert sum(result is not None for result in results) == 1
    assert records.get(owner, record["id"])["values"] == {"name": "公开"}
    assert records.records(owner, search="不能泄露") == ([], 0)
    assert "不能泄露" not in str(records.history(owner, record["id"]))
    assert "不能泄露" not in records.export_csv(owner, "policy_case")
    assert sum(event["type"] == "enterprise.permissions.changed" for event in pg_store.events(owner)) == 1


def test_real_postgres_field_readonly_edit_preserves_persisted_value(pg_store):
    auth = Auth(pg_store)
    owner, _ = auth.register("policy-pg2-owner@test.local", "postgres policy password", "管理员")
    records = RecordService(pg_store)
    records.publish_schema(owner, {"key": "policy_case", "name": "字段保留", "fields": [
        {"key": "secret", "label": "只读字段"}, {"key": "flag", "label": "标志", "type": "boolean"}]})
    record = records.create(owner, {"object_key": "policy_case", "title": "记录",
                                     "values": {"secret": "只读原值", "flag": True}})
    AccessPolicy(pg_store).save(owner, "policy_case", {"version": 0, "fields": {"secret": {"read": [], "write": []}}})
    updated = records.edit(owner, record["id"], {"version": record["version"], "values": {"flag": False}})
    assert updated["values"] == {"flag": False}
    assert pg_store.get("enterprise_records", record["id"], owner)["values"]["secret"] == "只读原值"
