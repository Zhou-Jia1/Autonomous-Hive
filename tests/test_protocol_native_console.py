"""Native console projection uses real SQLite tasks and the Store's current ACL."""

import asyncio
import io
import json
import time
import zipfile

import pytest

from hive.api import create_app
from hive.models import TaskCreate
from hive.protocol import HiveSession


@pytest.fixture
def case(tmp_path, monkeypatch):
    for name in ("HIVE_DATABASE_URL", "HIVE_SECURITY_WORKER_ENABLED",
                 "HIVE_ASSISTANT_WORKER_ENABLED", "HIVE_CODING_WORKER_ENABLED"):
        monkeypatch.delenv(name, raising=False)
    app = create_app(tmp_path, run_workers=False)
    owner, token = app.state.auth.register("native@example.test", "native-password-123", "原生工作")
    session = HiveSession(None, app.state.store, app.state.runtime, app.state.auth, time.time())
    session.principal, session.token = owner, token
    return app, owner, session


def task(case, title="Actual task", **values):
    app, owner, _ = case
    return app.state.runtime.create_task(owner, TaskCreate(title=title, goal=title), **values)


def fingerprint(store):
    with store._read_snapshot() as c:
        return [tuple(row) for row in c.execute("SELECT kind,id,version FROM documents ORDER BY kind,id")], tuple(
            c.execute("SELECT COUNT(*),MAX(id) FROM events").fetchone())


def native_agents(snapshot):
    return {row["sourceTaskId"]: row for row in snapshot["data"]["agents"]
            if row.get("sourceKind") == "native_task"}


def test_empty_snapshot_and_poll_never_create_colony_or_write(case):
    app, owner, session = case
    before = fingerprint(app.state.store)
    snapshot = session.snapshot()
    assert snapshot["data"]["agents"] == snapshot["data"]["tasks"] == []
    assert session.poll() == []
    assert fingerprint(app.state.store) == before
    assert app.state.store.system_query("colonies", owner.tenant_id) == []


def test_three_native_engines_and_hive_have_real_assignees_and_stable_short_ids(case):
    from hive.platform_v1.identity import IdentityService
    app, actor, session = case
    store, runtime = app.state.store, app.state.runtime
    grant = store.create("grants", {"name": "Local fixture", "tools": ["security.*", "coding.run", "files.read"],
                                     "domains": []}, actor)
    provider = store.create("providers", {"name": "Never called", "model": "fixture",
        "base_url": "http://127.0.0.1:1", "api_key": runtime.vault.seal("fixture-secret")}, actor)
    security = runtime.security_workbench
    assignment = IdentityService(store._security_platform_repository).bootstrap(
        actor, {"company_name": "Native fixture"})["assignment"]
    project = security.create_project(actor, {"name": "Native", "environment": "lab", "grant_id": grant["id"],
                                              "assignment_id": assignment["id"]}, "native-project")
    run = security.create_run(actor, project["id"], {}, "native-run")
    assistant = runtime.assistant
    profile = assistant.create_assistant(actor, {"name": "Native", "instructions": "Evidence", "provider_id": provider["id"],
                                                  "grant_id": grant["id"]})
    conversation = assistant.create_session(actor, {"assistant_id": profile["id"]})
    turn = assistant.submit_turn(actor, conversation["id"], {"content": "Native task"}, "native-turn")
    archive = io.BytesIO()
    with zipfile.ZipFile(archive, "w") as z:
        z.writestr("README.md", "Native source")
    coding = runtime.tools.coding
    source = coding.upload(actor, archive.getvalue(), "source.zip", grant["id"])
    coding_run = coding.create(actor, {"repository_id": source["id"], "goal": "Native coding",
                                      "grant_id": grant["id"], "provider_id": provider["id"]}, "native-coding")
    roots = [store.get("tasks", identifier, actor) for identifier in (run["task_id"], turn["task_id"], coding_run["task_id"])]
    roots.append(task(case))
    before = fingerprint(app.state.store)
    snapshot = session.snapshot()
    agents = native_agents(snapshot)
    assert set(agents) == {row["id"] for row in roots}
    assert {row["sourceEngine"] for row in agents.values()} == {"security", "assistant", "coding", "hive"}
    for projected in snapshot["data"]["tasks"]:
        agent = agents[projected["id"]]
        assert agent["taskId"] == agent["sourceTaskId"] == projected["id"]
        assert projected["assignee"] == agent["id"]
        assert agent["sourceRootTaskId"] == projected["id"] and agent["sourceParentTaskId"] is None
        assert agent["id"].startswith("native-") and len(agent["id"]) <= 64
    assert {key: row["id"] for key, row in native_agents(session.snapshot()).items()} == {
        key: row["id"] for key, row in agents.items()}
    assert fingerprint(app.state.store) == before


def test_true_child_chain_preserves_protocol_root_parent_semantics(case):
    root = task(case)
    child = task(case, "Child", parent_id=root["id"], root_id=root["id"])
    leaf = task(case, "Grandchild", parent_id=child["id"], root_id=root["id"])
    rows = {row["id"]: row for row in case[2].snapshot()["data"]["tasks"]}
    assert rows[leaf["id"]]["parentId"] == root["id"]
    assert rows[leaf["id"]]["sourceParentTaskId"] == child["id"]
    assert rows[leaf["id"]]["sourceRootTaskId"] == root["id"]


def test_projection_has_more_than_work_screen_preview_and_truthful_window_counts(case):
    roots = [task(case, f"Root {index}") for index in range(35)]
    snapshot = case[2].snapshot()
    assert len(native_agents(snapshot)) == len(roots)
    assert snapshot["data"]["view"] == {
        "taskTotal": 35, "taskShown": 35, "agentTotal": 35, "agentShown": 35, "complete": True}


@pytest.mark.parametrize("status,lease,state", [
    ("blocked", 0, "blocked"), ("waiting_children", 0, "waiting"),
    ("waiting_approval", 0, "blocked"), ("paused", 0, "paused"),
    ("running", 0, "blocked"), ("running", -10, "blocked"),
    ("running", 60, "acting"), ("completed", 0, "idle"),
])
def test_actual_status_and_expired_lease_are_not_invented_activity(case, status, lease, state):
    app, actor, session = case
    root = task(case)
    app.state.store.update("tasks", root["id"], actor,
                           {"status": status, "lease_until": time.time()+lease if lease else 0})
    agent = native_agents(session.snapshot())[root["id"]]
    assert agent["sourceStatus"] == status and agent["state"] == state


def test_placeholders_stale_generations_and_descendants_are_absent(case):
    _app, _actor, session = case
    placeholder = task(case, "Attachment", execution_engine="assistant_workspace")
    root = task(case, security_generation=2, goal_version=3)
    stale = task(case, "Old generation", parent_id=root["id"], root_id=root["id"], security_generation=1)
    old_child = task(case, "Old goal", parent_id=root["id"], root_id=root["id"],
                     security_generation=2, parent_goal_version=2)
    descendant = task(case, "Old child descendant", parent_id=old_child["id"], root_id=root["id"], security_generation=2)
    current = task(case, "Current", parent_id=root["id"], root_id=root["id"],
                   security_generation=2, parent_goal_version=3)
    wire = json.dumps(session.snapshot())
    assert current["id"] in wire
    assert all(row["id"] not in wire for row in (placeholder, stale, old_child, descendant))


def test_delta_updates_native_status_and_removes_revoked_child_with_readable_root(case):
    app, owner, session = case
    root = app.state.runtime.create_task(owner, TaskCreate(title="Root", goal="Root", scope="team"))
    child = app.state.runtime.create_task(owner, TaskCreate(title="PRIVATE CHILD", goal="child", scope="team"),
                                          parent_id=root["id"], root_id=root["id"])
    viewer, token = app.state.auth.register("viewer@example.test", "native-password-123", "同事",
                                            invite_token=app.state.auth.invite(owner))
    session.principal, session.token = viewer, token
    session.snapshot()
    app.state.store.update("tasks", child["id"], owner, {"status": "waiting_children"})
    frames = session.poll()
    assert any(frame["type"] == "agent.joined" and frame["data"]["agent"].get("sourceStatus") == "waiting_children"
               for frame in frames)
    app.state.store.update("tasks", child["id"], owner, {"scope": "private"})
    frames = session.poll()
    assert frames[0]["type"] == "cluster.snapshot"
    assert root["id"] in json.dumps(frames) and "PRIVATE CHILD" not in json.dumps(frames)
    assert child["id"] not in session.tasks


@pytest.mark.asyncio
@pytest.mark.parametrize("revocation", ["scope", "generation"])
async def test_send_lock_revalidates_each_child_and_old_queued_frames(case, revocation):
    app, owner, session = case
    root = app.state.runtime.create_task(owner, TaskCreate(title="Root", goal="Root", scope="team"))
    child = app.state.runtime.create_task(owner, TaskCreate(title="HIDDEN CHILD", goal="child", scope="team"),
                                          parent_id=root["id"], root_id=root["id"], parent_goal_version=1)
    viewer, token = app.state.auth.register("lock@example.test", "native-password-123", "同事",
                                            invite_token=app.state.auth.invite(owner))
    session.principal, session.token = viewer, token
    initial = session.snapshot()
    class Socket:
        def __init__(self):
            self.sent = []
        async def send_text(self, value): self.sent.append(json.loads(value))
    session.ws = Socket()
    await session.send_lock.acquire()
    pending = asyncio.create_task(session.send([initial]))
    await asyncio.sleep(0)
    if revocation == "scope":
        app.state.store.update("tasks", child["id"], owner, {"scope": "private"})
    else:
        app.state.store.update("tasks", root["id"], owner, {"goal_version": 2})
    # Reset caches while an old frame still waits: provenance must travel with it.
    session.snapshot()
    session.send_lock.release()
    await pending
    assert session.ws.sent[0]["type"] == "cluster.snapshot"
    assert "HIDDEN CHILD" not in json.dumps(session.ws.sent)


def test_native_and_unknown_agent_controls_fail_closed(case):
    root = task(case)
    app, _actor, session = case
    agent = native_agents(session.snapshot())[root["id"]]
    before = fingerprint(app.state.store)
    for identifier in (agent["id"], "native-unknown"):
        for action in ("agent.pause", "agent.resume", "agent.retire"):
            result = session.command({"type": action, "agentId": identifier})
            assert result["ok"] is False
    assert fingerprint(app.state.store) == before


def test_projection_whitelist_excludes_private_runtime_payloads(case):
    root = task(case, scratchpad="SECRET-SCRATCH", raw_model="SECRET-MODEL",
                arguments={"key": "SECRET-ARGUMENT"}, last_summary="SECRET-SUMMARY")
    wire = json.dumps(case[2].snapshot())
    assert root["id"] in wire and "SECRET-" not in wire


def test_bounded_window_counts_all_tasks_and_deltas_never_overflow_it(case, monkeypatch):
    import hive.protocol
    monkeypatch.setattr(hive.protocol, "AGENT_WINDOW", 3)
    for index in range(4):
        task(case, f"Visible {index}")
    snapshot = case[2].snapshot()
    assert len(snapshot["data"]["agents"]) == 3
    assert snapshot["data"]["view"] == {
        "taskTotal": 4, "taskShown": 3, "agentTotal": 4, "agentShown": 3, "complete": False}
    task(case, "Latest")
    frames = case[2].poll()
    assert frames[0]["type"] == "cluster.snapshot"
    assert len(frames[0]["data"]["agents"]) == 3
    assert frames[0]["data"]["view"]["taskTotal"] == 5
    assert len(case[2].agents) == 3


def test_native_whole_objective_control_routes_to_workspace(case):
    root = task(case)
    app, actor, session = case
    session.snapshot()
    assert session.command({"type": "task.cancel", "taskId": root["id"]})["ok"] is False
    assert app.state.store.get("tasks", root["id"], actor)["status"] == "queued"


def test_live_lease_expiry_changes_agent_without_document_event(case):
    app, actor, session = case
    root = task(case)
    app.state.store.update("tasks", root["id"], actor,
                           {"status": "running", "lease_until": time.time() + .15})
    assert native_agents(session.snapshot())[root["id"]]["state"] == "acting"
    time.sleep(.2)
    frames = session.poll()
    assert any(frame["type"] == "agent.joined" and frame["data"]["agent"]["state"] == "blocked"
               for frame in frames)


def test_existing_colony_records_and_cell_ids_keep_separate_provenance(case):
    app, actor, session = case
    colony = app.state.runtime.colony_engine.colony
    roster = colony.ensure(actor.tenant_id, actor.user_id)
    root = app.state.runtime.create_task(actor, TaskCreate(title="Colony", goal="Colony", mode="colony"))
    cell = app.state.store.create("cells", {"type": "finding", "text": "Finding", "status": "open"},
                                  actor, task_id=root["id"])
    before = fingerprint(app.state.store)
    snapshot = session.snapshot()
    assert len(snapshot["data"]["agents"]) == len(roster)
    assert all(row["sourceKind"] == "colony" for row in snapshot["data"]["agents"])
    projected = next(row for row in snapshot["data"]["tasks"] if row["id"] == cell["id"])
    assert projected["sourceKind"] == "colony" and projected["sourceTaskId"] == root["id"]
    assert projected["sourceTaskId"] != cell["id"]
    assert fingerprint(app.state.store) == before


def test_long_task_identity_and_missing_colony_service_are_supported(case):
    from hive.native_console import agent_id
    root = task(case)
    assert len(agent_id(case[1].tenant_id, "x" * 64)) == 55
    case[2].colony = None
    assert root["id"] in native_agents(case[2].snapshot())


def test_queued_colony_root_counts_as_waiting_until_claimed_and_keeps_real_lifecycle(case):
    app, actor, session = case
    root = app.state.runtime.create_task(actor, TaskCreate(title="库存核对", goal="库存核对", mode="colony"))
    snapshot = session.snapshot()["data"]
    displayed = next(t for t in snapshot["tasks"] if t["id"] == root["id"])
    assert (displayed["status"], displayed["sourceStatus"], displayed["progress"]) == ("queued", "queued", 0)
    assert "startedAt" not in displayed
    assert snapshot["metrics"]["queueDepth"] == 1 and snapshot["metrics"]["tasksInFlight"] == 0
    for status, queued_count in (("running", 0), ("paused", 0), ("queued", 1)):
        changes = {"status": status}
        if status == "running":
            changes["colony_started_at"] = time.time()
        app.state.store.update("tasks", root["id"], actor, changes)
        frames = session.poll()
        updates = [f["data"]["task"] for f in frames if f["type"] == "task.created" and f["data"]["task"]["id"] == root["id"]]
        assert updates and updates[-1]["sourceStatus"] == status
        assert session.metrics(time.time())["queueDepth"] == queued_count


def test_native_metrics_do_not_count_waiting_work_as_executing_or_tokens_twice(case):
    app, actor, session = case
    root = task(case)
    child = task(case, parent_id=root["id"], root_id=root["id"])
    app.state.store.update("tasks", root["id"], actor, {"tokens_used": 100})
    app.state.store.update("tasks", child["id"], actor, {"status": "waiting_children", "tokens_used": 80})
    snapshot = session.snapshot()
    assert snapshot["data"]["metrics"]["tasksInFlight"] == 0
    session.sample_tokens(time.time())
    assert session.token_samples[-1][1] == 100


def test_native_agent_does_not_read_status_ahead_of_event_batch(case):
    app, actor, session = case
    root = task(case)
    session.snapshot()
    for index in range(500):
        app.state.store.emit(actor, root["id"], "diagnostic.tick", {"index": index})
    app.state.store.update("tasks", root["id"], actor, {"status": "blocked"})
    first = session.poll()
    assert not any(frame["type"] == "agent.joined" and frame["data"]["agent"].get("sourceStatus") == "blocked"
                   for frame in first)
    second = session.poll()
    assert any(frame["type"] == "agent.joined" and frame["data"]["agent"].get("sourceStatus") == "blocked"
               for frame in second)


def test_parent_chain_resolves_true_root_without_redundant_root_id(case):
    root = task(case)
    child = task(case, "Child", parent_id=root["id"])
    leaf = task(case, "Leaf", parent_id=child["id"])
    snapshot = case[2].snapshot()
    agents = native_agents(snapshot)
    assert agents[leaf["id"]]["sourceRootTaskId"] == root["id"]
    projected = next(row for row in snapshot["data"]["tasks"] if row["id"] == leaf["id"])
    assert projected["parentId"] == root["id"] and projected["sourceParentTaskId"] == child["id"]


@pytest.mark.parametrize("kind", ["worker.fault", "task.help_requested", "task.control"])
def test_stale_generation_events_are_not_reintroduced_as_console_logs(case, kind):
    app, actor, session = case
    root = task(case, goal_version=2)
    stale = task(case, "Old child", parent_id=root["id"], root_id=root["id"], parent_goal_version=1)
    session.snapshot()
    app.state.store.emit(actor, stale["id"], kind, {
        "error": "OLD-EVENT-MARKER", "summary": "OLD-EVENT-MARKER", "action": "OLD-EVENT-MARKER"})
    frames = session.poll()
    assert not any(frame["type"] == "log" for frame in frames)
    assert "OLD-EVENT-MARKER" not in json.dumps(frames)


@pytest.mark.parametrize("kind", ["worker.fault", "task.help_requested", "task.control"])
def test_native_event_log_has_only_deterministic_safe_fields(case, kind):
    app, actor, session = case
    root = task(case)
    session.snapshot()
    marker = "Bearer TEST-CREDENTIAL-MARKER"
    payload = {name: marker for name in ("error", "summary", "kind", "action", "scratchpad", "raw", "arguments")}
    app.state.store.emit(actor, root["id"], kind, payload)
    frames = session.poll()
    logs = [frame for frame in frames if frame["type"] == "log"]
    assert len(logs) == 1
    assert set(logs[0]["data"]) == {"level", "text"}
    assert root["id"] in logs[0].authority_tasks
    assert "TEST-CREDENTIAL-MARKER" not in json.dumps(frames)
    app.state.store.emit(actor, root["id"], kind, {"error": "Different arbitrary body", "summary": "Different body"})
    again = next(frame for frame in session.poll() if frame["type"] == "log")
    assert again["data"] == logs[0]["data"]


@pytest.mark.asyncio
@pytest.mark.parametrize("revocation", ["scope", "generation"])
async def test_queued_native_event_source_is_rechecked_after_send_lock(case, revocation):
    app, owner, session = case
    root = app.state.runtime.create_task(owner, TaskCreate(title="Root", goal="Root", scope="team"))
    child = app.state.runtime.create_task(owner, TaskCreate(title="Child", goal="Child", scope="team"),
                                          parent_id=root["id"], root_id=root["id"], parent_goal_version=1)
    viewer, token = app.state.auth.register("event-lock@example.test", "native-password-123", "同事",
                                            invite_token=app.state.auth.invite(owner))
    session.principal, session.token = viewer, token
    session.snapshot()
    app.state.store.emit(owner, child["id"], "task.help_requested", {"summary": "Bearer TEST-CREDENTIAL-MARKER"})
    frames = session.poll()
    logs = [frame for frame in frames if frame["type"] == "log"]
    assert len(logs) == 1 and child["id"] in logs[0].authority_tasks
    class Socket:
        def __init__(self): self.sent = []
        async def send_text(self, value): self.sent.append(json.loads(value))
    session.ws = Socket()
    await session.send_lock.acquire()
    # Queue the individual frame, without retaining the outer batch metadata.
    pending = asyncio.create_task(session.send(logs))
    await asyncio.sleep(0)
    if revocation == "scope":
        app.state.store.update("tasks", child["id"], owner, {"scope": "private"})
    else:
        app.state.store.update("tasks", root["id"], owner, {"goal_version": 2})
    session.snapshot()
    session.send_lock.release()
    await pending
    assert [frame["type"] for frame in session.ws.sent] == ["cluster.snapshot"]
    assert child["id"] not in json.dumps(session.ws.sent)
    assert "TEST-CREDENTIAL-MARKER" not in json.dumps(session.ws.sent)


@pytest.mark.parametrize("status", ["blocked", "failed"])
def test_native_status_events_dehydrate_error_and_title_credentials(case, status):
    app, actor, session = case
    root = task(case)
    session.snapshot()
    app.state.store.update("tasks", root["id"], actor, {
        "title": "Credential Bearer TITLE-CREDENTIAL-MARKER", "status": status,
        "error": "Bearer ERROR-CREDENTIAL-MARKER", "blocked_reason": "Bearer REASON-CREDENTIAL-MARKER"})
    frames = session.poll()
    wire = json.dumps(frames)
    assert all(marker not in wire for marker in (
        "TITLE-CREDENTIAL-MARKER", "ERROR-CREDENTIAL-MARKER", "REASON-CREDENTIAL-MARKER"))


def test_native_events_outside_display_window_cannot_create_logs(case, monkeypatch):
    import hive.protocol
    monkeypatch.setattr(hive.protocol, "AGENT_WINDOW", 1)
    old = task(case, "Outside window")
    task(case, "Visible")
    case[2].snapshot()
    assert old["id"] not in case[2].tasks
    case[0].state.store.emit(case[1], old["id"], "worker.fault", {"error": "UNSHOWN-MARKER"})
    assert not any(frame["type"] == "log" for frame in case[2].poll())
