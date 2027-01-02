"""Actual business-file transactions against PostgreSQL, never an emulated adapter."""

import io
import os
import uuid
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager

import psycopg
import pytest
from psycopg import sql
from psycopg.conninfo import make_conninfo

from hive.auth import Auth
from hive.enterprise.materials import MATERIALS, RecordMaterials
from hive.enterprise.records import RECORDS, RecordService
from hive.postgres import PostgresStore
from hive.store import AccessError, ConflictError


@pytest.fixture(scope="module")
def material_database(tmp_path_factory):
    if database_url := os.environ.get("HIVE_TEST_DATABASE_URL"):
        yield database_url
        return
    import pgserver

    server = pgserver.get_server(tmp_path_factory.mktemp("materials-pg") / "pgdata", cleanup_mode="stop")
    yield server.get_uri()


@pytest.fixture
def pg_materials(tmp_path, material_database):
    schema = "material_pg_" + uuid.uuid4().hex
    with psycopg.connect(material_database, autocommit=True) as connection:
        connection.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(schema)))
    store = None
    try:
        store = PostgresStore(tmp_path, make_conninfo(material_database, options=f"-c search_path={schema}"))
        auth = Auth(store)
        owner, _ = auth.register("owner@pgfiles.test", "pgfiles test password", "管理员")
        member, _ = auth.register("member@pgfiles.test", "pgfiles test password", "成员", invite_token=auth.invite(owner))
        records = RecordService(store)
        records.publish_schema(owner, {"key": "file_case", "name": "交付", "fields": [{"key": "name", "label": "名称"}]})
        record = records.create(member, {"object_key": "file_case", "title": "真实材料", "scope": "team", "values": {"name": "成果"}})
        yield store, auth, owner, member, record, RecordMaterials(store)
    finally:
        if store is not None:
            store.close()
        with psycopg.connect(material_database, autocommit=True) as connection:
            connection.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(sql.Identifier(schema)))


def send(case, key, actor=None):
    _, _, _, member, record, materials = case
    return materials.upload(actor or member, record["id"], record["version"], key, "delivery.txt", io.BytesIO(b"actual PostgreSQL file"))


def test_same_key_cross_actor_commits_one_metadata_and_blob(pg_materials):
    store, _, owner, member, record, materials = pg_materials
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda actor: send(pg_materials, "same", actor), [member, owner]))
    assert {r["replayed"] for r in results} == {False, True}
    assert len({r["material"]["id"] for r in results}) == 1
    assert len(store.list(MATERIALS, owner)) == 1
    assert store.get(RECORDS, record["id"], member)["version"] == record["version"] + 1
    assert [p.read_bytes() for p in materials.directory.rglob("*.txt")] == [b"actual PostgreSQL file"]


def test_different_keys_same_record_version_have_one_winner(pg_materials):
    store, _, _, member, record, materials = pg_materials

    def attempt(key):
        try:
            return send(pg_materials, key)
        except ConflictError:
            return None

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(attempt, ["one", "two"]))
    assert sum(result is not None for result in results) == 1
    assert len(store.list(MATERIALS, member)) == 1
    assert store.get(RECORDS, record["id"], member)["version"] == record["version"] + 1
    assert len(list(materials.directory.rglob("*.txt"))) == 1


def test_pg_audit_failure_rolls_back_material_parent_and_blob(pg_materials, monkeypatch):
    store, _, _, member, record, materials = pg_materials

    def failed(*_):
        raise RuntimeError("material history fault")

    monkeypatch.setattr(materials.records, "_revision", failed)
    with pytest.raises(RuntimeError, match="history fault"):
        send(pg_materials, "rollback")
    assert store.list(MATERIALS, member) == []
    assert store.get(RECORDS, record["id"], member)["version"] == record["version"]
    assert list(materials.directory.rglob("*.txt")) == []


def test_pg_upload_stream_identity_generation_is_rechecked_at_commit(pg_materials):
    store, auth, owner, member, record, materials = pg_materials

    class StopsAfterRead(io.BytesIO):
        def read(self, *args):
            value = super().read(*args)
            if not value:
                auth.set_member_status(owner, member.user_id, {"enabled": False, "version": 0, "reason": "验证在途上传停用"})
            return value

    with pytest.raises(AccessError):
        materials.upload(member, record["id"], record["version"], "disabled", "delivery.txt", StopsAfterRead(b"in flight"))
    assert store.system_query(MATERIALS, owner.tenant_id) == []
    assert list(materials.directory.rglob("*.txt")) == []


def test_pg_committed_upload_survives_lost_commit_ack_and_same_key_reconciliation(pg_materials, monkeypatch):
    store, _, _, member, record, materials = pg_materials
    transaction = store._transaction

    @contextmanager
    def committed_then_lost_ack():
        with transaction() as connection:
            yield connection
        # The real PostgreSQL transaction has committed. This is the failure
        # window where a transport/connection context can lose confirmation.
        raise OSError("simulated COMMIT acknowledgement loss")

    with monkeypatch.context() as patch:
        patch.setattr(store, "_transaction", committed_then_lost_ack)
        with pytest.raises(OSError, match="acknowledgement"):
            send(pg_materials, "lost-ack")
    status = materials.upload_status(member, record["id"], "lost-ack")
    assert status["found"]
    assert materials.download(member, status["material"]["id"])[1].read_bytes() == b"actual PostgreSQL file"
    replay = send(pg_materials, "lost-ack")
    assert replay["replayed"] and replay["material"] == status["material"]
    assert len(store.list(MATERIALS, member)) == 1
    assert len(list(materials.directory.rglob("*.txt"))) == 1
