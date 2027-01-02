import pytest

from hive.auth import Auth
from hive.enterprise.records import RecordService
from hive.postgres import PostgresStore
from hive.store import ConflictError


def test_schema_revision_and_explicit_migration_use_actual_postgres(tmp_path):
    pgserver = pytest.importorskip("pgserver")
    server = pgserver.get_server(tmp_path / "schema-pg", cleanup_mode="stop")
    store = PostgresStore(tmp_path, server.get_uri())
    try:
        user, _ = Auth(store).register("schema@postgres.test", "schema postgres password", "管理员")
        service = RecordService(store)
        original = service.publish_schema(user, {"key": "case", "name": "对象", "fields": [
            {"key": "name", "label": "名称", "type": "string", "required": True}]})
        record = service.create(user, {"object_key": "case", "title": "旧记录", "values": {"name": "原值"}})
        latest = service.revise_schema(user, "case", {"version": original["version"], "fields": [
            *original["fields"], {"key": "flag", "label": "标记", "type": "boolean", "required": True}]})
        assert latest["revision"] == 2
        assert service.get(user, record["id"])["schema_revision"] == 1
        migrated = service.migrate(user, record["id"], {"version": record["version"], "target_revision": 2,
                                                       "values": {"name": "新值", "flag": False}})
        assert migrated["values"]["flag"] is False
        assert len(service.schema_history(user, "case")) == 2
        with pytest.raises(ConflictError):
            service.revise_schema(user, "case", {"version": original["version"], "fields": original["fields"]})
    finally:
        store.close()
