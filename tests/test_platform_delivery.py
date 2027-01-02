from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import pytest

from hive.platform_v1.contracts import PlatformError
from hive.platform_v1.delivery import EventDelivery
from hive.platform_v1.persistence import PlatformRepository
from hive.store import Store
from test_platform_workflow_delivery import Office, approval, definition


@pytest.fixture
def repo(tmp_path):
    return PlatformRepository(Store(tmp_path))


def emit(repo, tenant="a", key="one"):
    with repo.transaction() as c:
        repo.append_event(c, tenant, "u", "erp.inventory.moved", key, {
            "entity": "mes.inspection", "record_id": "qc", "receipt_id": "receipt",
            "move_id": key, "stock_id": "stock"}, company_id="co", dept_id="dept", event_id=key)


def count(repo, table):
    with repo.read() as c:
        return c.execute("SELECT count(*) AS n FROM " + table).fetchone()["n"]


def assert_competing_consumers(repo):
    for tenant in ("a", "b"):
        for i in range(12):
            emit(repo, tenant, f"event-{i}")

    def consume(_):
        service = EventDelivery(repo)
        while service.pump(3):
            pass

    with ThreadPoolExecutor(4) as pool:
        list(pool.map(consume, range(4)))
    assert count(repo, "platform_event_receipts") == 24
    assert count(repo, "platform_activity") == 48
    with repo.transaction() as c:
        c.execute("UPDATE platform_outbox SET state='pending'")
    consume(0)
    assert count(repo, "platform_activity") == 48
    with repo.read() as c:
        assert {row["tenant_id"]: row["total"] for row in c.execute(
            "SELECT * FROM platform_event_totals")} == {"a": 12, "b": 12}
        assert c.execute("SELECT count(*) AS n FROM platform_outbox WHERE state='delivered'").fetchone()["n"] == 24


def test_competing_workers_exactly_once_and_tenant_isolation(repo):
    assert_competing_consumers(repo)


def test_savepoint_does_not_poison_another_event_and_redrive_is_scoped(repo, monkeypatch):
    emit(repo)
    emit(repo, key="two")
    worker = EventDelivery(repo)
    project = worker._project

    def broken(c, event):
        project(c, event)
        if event["event_id"] == "one":
            raise RuntimeError("sensitive business data")

    monkeypatch.setattr(worker, "_project", broken)
    assert worker.pump() == 2
    assert worker.pump() == 0
    assert count(repo, "platform_event_receipts") == 1
    assert count(repo, "platform_activity") == 2
    for _ in range(4):
        with repo.transaction() as c:
            c.execute("UPDATE platform_outbox SET updated_at='2000' WHERE state='retry'")
        assert worker.pump() == 1
    ctx = SimpleNamespace(tenant_id="a", company_id="co", dept_id="wrong")
    with repo.transaction() as c:
        row = c.execute("SELECT * FROM platform_outbox WHERE event_id='one'").fetchone()
        assert row["state"] == "dead" and row["attempts"] == 5
        assert row["last_error_code"] == "PROJECTION_FAILED"
        with pytest.raises(PlatformError):
            worker.redrive(c, ctx, "one", row["updated_at"])
        ctx.dept_id = "dept"
        worker.redrive(c, ctx, "one", row["updated_at"])
        with pytest.raises(PlatformError):
            worker.redrive(c, ctx, "one", row["updated_at"])
    monkeypatch.setattr(worker, "_project", project)
    assert worker.pump() == 1
    assert count(repo, "platform_event_receipts") == 2
    assert count(repo, "platform_activity") == 4


def test_unknown_and_rolled_back_events_are_never_acknowledged(repo):
    with pytest.raises(ValueError), repo.transaction() as c:
        repo.append_event(c, "a", "user", "erp.receipt.save", "a", {})
        raise ValueError
    with repo.transaction() as c:
        repo.append_event(c, "a", "user", "unknown", "a", {})
    assert EventDelivery(repo).pump() == 1
    assert count(repo, "platform_event_receipts") == 0
    with repo.read() as c:
        assert [r["state"] for r in c.execute("SELECT state FROM platform_outbox")] == ["dead"]


def test_activity_enforces_current_access_and_never_returns_raw_content(tmp_path):
    office = Office(tmp_path)
    delivery = EventDelivery(office.repo)
    with office.client:
        office.create(definition(approval(["alice"])))
        while delivery.pump():
            pass
        path = "/activity/oa.notice/" + office.path.split("/")[-1]
        rows = office.request("writer", path)["items"]
        assert "platform.workflow.started" in {r["topic"] for r in rows}
        assert all(set(row) == {"topic", "created_at"} for row in rows)
        office.request("writer", "/delivery", status=403)
        with office.repo.transaction() as c:
            position = office.repo.get(c, "org_positions", office.tenant, "writer")
            office.repo.replace(c, "org_positions", office.tenant, "writer", {**position, "roles": []},
                                expected_version=position["data_version"])
        office.request("writer", path, status=403)
