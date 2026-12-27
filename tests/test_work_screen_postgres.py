from test_postgres import pg_store as _pg_store_fixture

from hive.auth import Auth, SecretVault
from hive.models import TaskCreate
from hive.runtime import Runtime
from hive.work_screen import WorkScreen

pg_store = _pg_store_fixture


def test_pg_screen_exact_scope_detail_and_report_source(pg_store, tmp_path):
    actor, _ = Auth(pg_store).register("screen-pg@example.test", "screen-pg-password", "PG大屏")
    runtime = Runtime(pg_store, SecretVault(tmp_path), tmp_path)
    screen = WorkScreen(runtime)
    root = runtime.create_task(actor, TaskCreate(title="Root", goal="PG read snapshot"))
    leaf = runtime.create_task(
        actor, TaskCreate(title="Leaf", goal="PG child"), parent_id=root["id"], root_id=root["id"]
    )
    report = pg_store.create("artifacts", {"summary": "PG delivery", "status": "verified",
                                            "output": {"content": "actual"}}, actor, task_id=leaf["id"])
    data = screen.snapshot(actor)
    assert data["metrics"]["missions"] == 1 and data["metrics"]["nodes"] == 2
    assert data["metrics"]["deliveries"] == 1
    assert screen.task(actor, root["id"])["children"][0]["id"] == leaf["id"]
    assert screen.artifact(actor, report["id"], "artifacts")["task_id"] == leaf["id"]
    assert screen.snapshot(actor, engine="hive")["metrics"]["missions"] == 1
    assert screen.snapshot(actor, search="PG read")["metrics"]["missions"] == 1
