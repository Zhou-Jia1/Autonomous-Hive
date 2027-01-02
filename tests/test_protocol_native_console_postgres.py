"""Representative native projection chain on the existing PostgreSQL fixture.

The caller supplies the shared test cluster via test_postgres's pg_store fixture;
this module never provisions or starts another cluster itself.
"""

import json
import os
import time

import pytest
from test_postgres import pg_store as pg_store_fixture

from hive.auth import Auth, SecretVault
from hive.models import TaskCreate
from hive.protocol import HiveSession
from hive.runtime import Runtime

pg_store = pg_store_fixture
pytestmark = pytest.mark.skipif(
    not os.environ.get("HIVE_TEST_DATABASE_URL"),
    reason="This projection contract requires the caller's shared PostgreSQL cluster.",
)


def test_postgres_native_readonly_projection_current_events_and_redaction(pg_store, tmp_path):
    store = pg_store
    auth = Auth(store)
    actor, token = auth.register("native-pg@example.test", "native-pg-password-123", "原生 PostgreSQL")
    runtime = Runtime(store, SecretVault(tmp_path), tmp_path)
    session = HiveSession(None, store, runtime, auth, time.time())
    session.principal, session.token = actor, token

    def fingerprint():
        with store._read_snapshot() as c:
            rows = [(row["kind"], row["id"], row["version"]) for row in c.execute(
                "SELECT kind,id,version FROM documents WHERE tenant_id=? ORDER BY kind,id", (actor.tenant_id,))]
        return rows, store.event_cursor(actor)

    before = fingerprint()
    empty = session.snapshot()
    assert empty["data"]["agents"] == empty["data"]["tasks"] == []
    assert session.poll() == []
    assert fingerprint() == before
    assert runtime.colony_engine.colony.settings(actor.tenant_id) is None

    root = runtime.create_task(actor, TaskCreate(title="Root", goal="Root"))
    child = runtime.create_task(actor, TaskCreate(title="Child", goal="Child"),
                                parent_id=root["id"], root_id=root["id"], parent_goal_version=1)
    before = fingerprint()
    snapshot = session.snapshot()
    agents = {row["sourceTaskId"]: row for row in snapshot["data"]["agents"]}
    assert set(agents) == {root["id"], child["id"]}
    assert agents[child["id"]]["sourceParentTaskId"] == root["id"]
    assert len(agents[child["id"]]["id"]) == 55
    assert fingerprint() == before

    store.update("tasks", child["id"], actor, {"status": "waiting_children"})
    frames = session.poll()
    assert any(frame["type"] == "agent.joined" and
               frame["data"]["agent"]["sourceTaskId"] == child["id"] and
               frame["data"]["agent"]["sourceStatus"] == "waiting_children" for frame in frames)

    marker = "Bearer TEST-CREDENTIAL-MARKER"
    store.emit(actor, child["id"], "worker.fault", {"error": marker, "arguments": {"key": marker}})
    logs = [frame for frame in session.poll() if frame["type"] == "log"]
    assert len(logs) == 1 and set(logs[0]["data"]) == {"level", "text"}
    assert child["id"] in logs[0].authority_tasks
    assert "TEST-CREDENTIAL-MARKER" not in json.dumps(logs)

    # Keep the historical event readable through Store while its source task is
    # outside the current generation, reproducing the independent review finding.
    store.update("tasks", root["id"], actor, {"goal_version": 2})
    current = session.snapshot()
    assert child["id"] not in json.dumps(current)
    for kind in ("worker.fault", "task.help_requested", "task.control"):
        store.emit(actor, child["id"], kind, {"error": marker, "summary": marker, "action": marker})
    frames = session.poll()
    assert not any(frame["type"] == "log" for frame in frames)
    assert "TEST-CREDENTIAL-MARKER" not in json.dumps(frames)
    assert runtime.colony_engine.colony.roster(actor.tenant_id) == []
