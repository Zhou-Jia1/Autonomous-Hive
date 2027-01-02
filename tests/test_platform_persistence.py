from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest

from hive.platform_v1.contracts import PlatformError
from hive.platform_v1.persistence import PlatformRepository


@pytest.fixture
def repository(environment):
    return PlatformRepository(environment[0])


def test_tenant_is_explicit_for_identical_ids_and_query_collections(repository):
    r = repository
    with r.transaction() as c:
        r.insert(c, "records:mdm.customer", "a", {"name": "甲"}, document_id="same")
        r.insert(c, "records:mdm.customer", "b", {"name": "乙"}, document_id="same")
    with r.read() as c:
        assert r.get(c, "records:mdm.customer", "a", "same")["name"] == "甲"
        assert r.get(c, "records:mdm.customer", "b", "same")["name"] == "乙"
        assert r.get(c, "records:mdm.customer", "missing", "same", missing_ok=True) is None
        assert len(r.list(c, "records:mdm.customer", "a")) == 1
        with pytest.raises(ValueError):
            r.list(c, "records; DROP TABLE platform_documents", "a")
        with pytest.raises(ValueError):
            r.list(c, "records", "")


def test_store_cas_never_overwrites_published_business_version(repository):
    r = repository
    with r.transaction() as c:
        first = r.insert(c, "workflow_definitions", "t", {"version": 7, "name": "固定发布版"})
        assert first["data_version"] == 1 and first["version"] == 7
        second = r.replace(c, "workflow_definitions", "t", first["id"], {**first, "name": "修订说明"}, expected_version=1)
        assert second["version"] == 7 and second["data_version"] == 2
    with r.transaction() as c, pytest.raises(PlatformError) as error:
        r.replace(c, "workflow_definitions", "t", first["id"], first, expected_version=1)
    assert error.value.code == "VERSION_CONFLICT"


def test_document_event_outbox_all_rollback_and_read_reuses_current_transaction(repository):
    r = repository
    with pytest.raises(RuntimeError, match="business failure"):
        with r.transaction() as c:
            r.insert(c, "records", "t", {"state": "submitted"}, document_id="r")
            r.append_event(c, "t", "actor", "record.submitted", "r", {"state": "submitted"})
            with r.read() as snapshot:
                assert snapshot is c and r.get(snapshot, "records", "t", "r")["state"] == "submitted"
            raise RuntimeError("business failure")
    with r.read() as c:
        assert r.get(c, "records", "t", "r", missing_ok=True) is None
        assert c.execute("SELECT COUNT(*) FROM platform_events WHERE tenant_id=?", ("t",)).fetchone()[0] == 0
        assert c.execute("SELECT COUNT(*) FROM platform_outbox WHERE tenant_id=?", ("t",)).fetchone()[0] == 0


def test_event_id_replays_exact_fact_once_and_refuses_changed_payload(repository):
    r = repository
    with r.transaction() as c:
        first = r.append_event(c, "t", "actor", "record.changed", "r", {"quantity": "0.10"}, event_id="e", source_version=1)
        again = r.append_event(c, "t", "actor", "record.changed", "r", {"quantity": "0.10"}, event_id="e", source_version=1)
        assert first == again
        assert c.execute("SELECT COUNT(*) FROM platform_outbox").fetchone()[0] == 1
        with pytest.raises(PlatformError) as error:
            r.append_event(c, "t", "actor", "record.changed", "r", {"quantity": "0.11"}, event_id="e", source_version=1)
        assert error.value.code == "EVENT_ID_REUSED"


def test_ordinary_update_cannot_reassign_tenant_owner_company_or_department(repository):
    r = repository
    with r.transaction() as c:
        first = r.insert(c, "records", "t", {"name": "固定归属"}, owner_id="a", company_id="co", dept_id="dep")
    for key, value in (("tenant_id", "other"), ("owner_id", "other"), ("company_id", "other"), ("dept_id", "other")):
        with pytest.raises(PlatformError) as error, r.transaction() as c:
            r.replace(c, "records", "t", first["id"], {**first, key: value}, expected_version=1)
        assert error.value.code == "IMMUTABLE_METADATA"
    with pytest.raises(PlatformError) as error, r.transaction() as c:
        r.insert(c, "records", "t", {"tenant_id": "other"})
    assert error.value.code == "TENANT_MISMATCH"


def test_keyset_scan_is_complete_across_pages_and_does_not_cross_tenants(repository):
    r = repository
    with r.transaction() as c:
        for i in range(31):
            r.insert(c, "rows", "t", {"n": i}, document_id=f"{i:04}")
        r.insert(c, "rows", "other", {"n": 100}, document_id="0000")
    with r.read() as c:
        all_rows = list(r.scan(c, "rows", "t", page_size=7))
        assert [x["n"] for x in all_rows] == list(range(31))
        assert [x["n"] for x in r.list(c, "rows", "t", limit=3, offset=7)] == [7, 8, 9]


def test_two_real_transactions_cannot_both_commit_the_same_cas(repository):
    r = repository
    with r.transaction() as c:
        first = r.insert(c, "rows", "t", {"n": 0}, document_id="r")
    ready = Barrier(2)

    def change(n):
        ready.wait(timeout=5)
        try:
            with r.transaction() as c:
                changed = r.replace(c, "rows", "t", "r", {**first, "n": n}, expected_version=1)
                r.append_event(c, "t", "actor", "row.changed", "r", {"n": n}, source_version=changed["data_version"])
            return True
        except PlatformError as error:
            assert error.code == "VERSION_CONFLICT"
            return False

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(change, [1, 2])) == [False, True]
    with r.read() as c:
        assert r.get(c, "rows", "t", "r")["data_version"] == 2
        assert c.execute("SELECT COUNT(*) FROM platform_events").fetchone()[0] == 1


def test_nested_writes_and_newer_schema_are_rejected(repository):
    r = repository
    with r.transaction():
        with pytest.raises(RuntimeError, match="nested"):
            with r.transaction():
                pass
    with r.transaction() as c:
        c.execute("INSERT INTO platform_schema_revisions(version,applied_at) VALUES(?,?)", (2, "future"))
    with pytest.raises(PlatformError) as error:
        PlatformRepository(r.store)
    assert error.value.code == "SCHEMA_NEWER_THAN_RUNTIME"
