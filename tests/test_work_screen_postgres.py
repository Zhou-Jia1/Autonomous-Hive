import os

import pytest
from test_postgres import pg_store as _pg_store_fixture

from hive.auth import Auth, SecretVault
from hive.models import TaskCreate
from hive.runtime import Runtime
from hive.security_workbench.service import SecurityService
from hive.work_screen import WorkScreen

pg_store = _pg_store_fixture
pytestmark = pytest.mark.skipif(
    not os.environ.get("HIVE_TEST_DATABASE_URL"), reason="Use the one shared diagnostic PostgreSQL cluster"
)


def test_pg_screen_exact_scope_detail_and_report_source(pg_store, tmp_path):
    actor, _ = Auth(pg_store).register("screen-pg@example.test", "screen-pg-password", "PG大屏")
    runtime = Runtime(pg_store, SecretVault(tmp_path), tmp_path)
    security = SecurityService(runtime)
    screen = WorkScreen(runtime)
    root = runtime.create_task(actor, TaskCreate(title="Root", goal="PG read snapshot"))
    leaf = runtime.create_task(
        actor, TaskCreate(title="Leaf", goal="PG child"), parent_id=root["id"], root_id=root["id"]
    )
    grant = pg_store.create("grants", {"name": "Security", "tools": ["security.*"], "domains": []}, actor)
    project = security.create_project(
        actor, {"name": "PG lab", "environment": "lab", "grant_id": grant["id"]}, "project"
    )
    run = security.create_run(actor, project["id"], {}, "run")
    report = security.create_report(actor, project["id"], {"run_id": run["id"]}, "report")
    data = screen.snapshot(actor)
    assert data["metrics"]["missions"] == 2 and data["metrics"]["nodes"] == 3
    assert data["metrics"]["deliveries"] == 1
    assert screen.task(actor, root["id"])["children"][0]["id"] == leaf["id"]
    assert screen.artifact(actor, report["id"], "security_reports")["task_id"] == run["task_id"]
    assert screen.snapshot(actor, engine="security")["metrics"]["missions"] == 1
    assert screen.snapshot(actor, search="PG read")["metrics"]["missions"] == 1
