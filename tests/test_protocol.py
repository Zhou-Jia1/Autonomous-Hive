"""Hive Protocol v1 bridge: a real server, a real WebSocket client, a colony at work."""

import asyncio
import json
import random
import shutil
import socket
import subprocess
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
import uvicorn
import websockets
from test_colony import ColonyBrain
from test_postgres import pg_store as pg_store_fixture

from hive.api import create_app
from hive.auth import Auth
from hive.protocol import HiveSession
from hive.store import Store

CONSOLE = Path(__file__).resolve().parents[1] / 'console'
pg_store = pg_store_fixture


def free_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


@pytest.fixture
def server(tmp_path):
    app = create_app(tmp_path, run_workers=True)
    app.state.runtime.provider = ColonyBrain()
    app.state.runtime.colony_engine.rng = random.Random(3)
    app.state.runtime.colony_engine.colony.rng = random.Random(4)
    port = free_port()
    config = uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning", ws="websockets")
    instance = uvicorn.Server(config)
    thread = threading.Thread(target=instance.run, daemon=True)
    thread.start()
    deadline = time.time() + 20
    while not instance.started and time.time() < deadline:
        time.sleep(0.05)
    yield app, f"127.0.0.1:{port}"
    instance.should_exit = True
    thread.join(timeout=15)


def sign_up(base, email="lead@example.com"):
    response = httpx.post(
        f"http://{base}/api/auth/register", trust_env=False,
        json={"email": email, "password": "correct horse battery", "name": "Lead", "team_name": "Bees"},
    )
    response.raise_for_status()
    return response.cookies["hive_session"]


async def frames_until(socket_, predicate, timeout=90):
    seen = []
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            raw = await asyncio.wait_for(socket_.recv(), timeout=max(0.1, deadline - time.time()))
        except TimeoutError:
            break
        frame = json.loads(raw)
        seen.append(frame)
        if predicate(frame, seen):
            return seen
    raise AssertionError(f"condition not met; last frames: {[f.get('type') for f in seen[-12:]]}")


async def hello(base, token=None, origin=None):
    headers = {"Origin": origin} if origin else {}
    socket_ = await websockets.connect(f"ws://{base}/api/hive/ws", additional_headers=headers)
    await socket_.send(json.dumps({"v": 1, "type": "hello", "data": {"client": "test", **({"token": token} if token else {})}}))
    return socket_


@pytest.mark.asyncio
async def test_rejects_cross_site_origins_and_unauthenticated_clients(server):
    _app, base = server
    with pytest.raises(websockets.exceptions.InvalidStatus):
        await websockets.connect(f"ws://{base}/api/hive/ws", additional_headers={"Origin": "https://evil.example"})
    socket_ = await hello(base, token="not-a-session", origin="http://localhost:5173")
    frame = json.loads(await asyncio.wait_for(socket_.recv(), 10))
    assert frame == {"v": 1, "type": "error", "data": {"code": "unauthorized", "message": "Sign in to the hive to view this colony"}}
    with pytest.raises(websockets.exceptions.ConnectionClosed) as closed:
        await asyncio.wait_for(socket_.recv(), 10)
    assert closed.value.rcvd.code == 4401


@pytest.mark.asyncio
@pytest.mark.parametrize('mission_path', ['direct', 'decomposed'])
async def test_console_drives_a_live_colony_mission_end_to_end(server, tmp_path, monkeypatch, mission_path):
    app, base = server
    token = sign_up(base)
    # This test explicitly operates a persistent colony. Opening the read-only
    # console no longer creates a roster as a side effect.
    owner = app.state.auth.authenticate(token)
    app.state.runtime.colony_engine.colony.ensure(owner.tenant_id, owner.user_id)
    socket_ = await hello(base, token=token, origin="http://localhost:5173")
    snapshot = json.loads(await asyncio.wait_for(socket_.recv(), 15))
    assert snapshot["type"] == "cluster.snapshot" and snapshot["seq"] == 0
    cluster, agents = snapshot["data"]["cluster"], snapshot["data"]["agents"]
    assert cluster["mode"] == "live" and cluster["name"] == "Bees"
    assert len(agents) == 13 and {agent["caste"] for agent in agents} == {
        "orchestrator", "scout", "forager", "builder", "guard", "keeper"
    }
    frames = [snapshot]

    for raw in ("   ", None):
        await socket_.send(json.dumps({"v": 1, "type": "command", "id": "empty", "data": {"type": "objective.submit", "text": raw}}))
        rejected = await frames_until(socket_, lambda f, _: f["type"] == "command.result")
        assert rejected[-1]["data"] == {"requestId": "empty", "ok": False, "error": "请输入任务目标。"}
        frames += rejected

    # commands fail clearly until a model and an authorization exist
    await socket_.send(json.dumps({"v": 1, "type": "command", "id": "r1", "data": {"type": "objective.submit", "text": "Pick the best option"}}))
    result = await frames_until(socket_, lambda f, _: f["type"] == "command.result")
    assert result[-1]["data"] == {"requestId": "r1", "ok": False, "error": "Connect a model first (Setup → Model)"}
    frames += result

    store, vault = app.state.store, app.state.runtime.vault
    user = app.state.auth.authenticate(token)
    store.create("providers", {"name": "Brain", "model": "scripted", "api_key": vault.seal(""), "base_url": "http://127.0.0.1:1", "max_output_tokens": 1024}, user)
    store.create("grants", {"name": "All tools", "tools": ["*"], "domains": [], "daily_tokens": None, "revoked": False}, user)

    # Exercise two legal schedules explicitly. This controls only the test's
    # initial allocation, not production policy or the model's contributions.
    engine = app.state.runtime.colony_engine
    allocate = engine.colony.allocate
    chosen = {'root': None, 'focus': None, 'scout': None}
    def legal_path(available, offers, shape):
        decompose = next((offer for offer in offers if offer['work'] == 'decompose'), None)
        if chosen['root'] is None and decompose:
            chosen['root'] = decompose['focus_id']
        questions = [offer for offer in offers if offer['work'] == 'investigate' and offer['focus_id'] != chosen['root']]
        if mission_path == 'decomposed' and chosen['focus'] is None and not questions:
            planner = next((agent for agent in available if agent['caste'] == 'orchestrator'), None)
            return [(planner, decompose)] if planner and decompose else []
        investigated = sum(role == 'scout' and work == 'investigate' and focus == chosen['focus']
            for _, role, work, focus in app.state.runtime.provider.calls)
        if investigated < 2:
            eligible = [offer for offer in offers if offer['work'] == 'investigate'
                and (offer['focus_id'] == chosen['focus'] if chosen['focus'] else
                     offer['focus_id'] == chosen['root'] if mission_path == 'direct' else offer['focus_id'] != chosen['root'])]
            scout = next((agent for agent in available if agent['caste'] == 'scout'
                and (chosen['scout'] is None or agent['id'] == chosen['scout'])), None)
            if not scout or not eligible:
                return []
            chosen['scout'], chosen['focus'] = scout['id'], eligible[0]['focus_id']
            return [(scout, eligible[0])]
        return allocate(available, [offer for offer in offers if mission_path != 'direct' or offer['work'] != 'decompose'], shape)
    monkeypatch.setattr(engine.colony, 'allocate', legal_path)

    objective = "天气" if mission_path == "direct" else "Recommend the best option with evidence"
    await socket_.send(json.dumps({"v": 1, "type": "command", "id": "r2", "data": {"type": "objective.submit", "text": objective, "priority": "high"}}))
    frames += await frames_until(socket_, lambda f, _: f["type"] == "command.result" and f["data"]["requestId"] == "r2")
    assert frames[-1]["data"]["ok"] is True
    mission_id = frames[-1]["data"]["ref"]
    assert store.get("tasks", mission_id, user)["goal"] == objective

    frames += await frames_until(
        socket_,
        lambda f, _: f["type"] == "task.completed" and f["data"]["id"] == mission_id,
        timeout=120,
    )
    await socket_.close()
    stream = tmp_path / 'frames.jsonl'
    stream.write_text('\n'.join(json.dumps(frame, ensure_ascii=False) for frame in frames), encoding='utf-8')

    events = [frame for frame in frames if "seq" in frame]
    assert [frame["seq"] for frame in events] == list(range(len(events))), "gap-free, ordered stream"
    types = {frame["type"] for frame in events}
    for kind in ("task.created", "task.assigned", "task.progress", "agent.state", "message.sent", "consensus.opened", "consensus.vote", "consensus.closed", "metrics.sample"):
        assert kind in types, kind
    handles = {agent["id"] for agent in agents}
    for frame in events:
        if frame["type"] == "agent.joined":
            handles.add(frame["data"]["agent"]["id"])
        elif frame["type"] == "agent.left":
            handles.discard(frame["data"]["id"])
        elif frame["type"] == "metrics.sample":
            assert frame["data"]["totalAgents"] == len(handles)
        elif frame["type"] == "message.sent":
            assert frame["data"]["from"] in handles and frame["data"]["to"] in handles | {"*"}
    created = [frame["data"]["task"] for frame in events if frame["type"] == "task.created"]
    assert created[0]["id"] == mission_id and created[0]["parentId"] is None and created[0]["priority"] == "high"
    cells = [task for task in created if task["parentId"] == mission_id]
    actual_cells = store.list('cells', user, mission_id)
    mapping = {'question': 'scout', 'finding': 'forager', 'candidate': 'builder', 'critique': 'guard'}
    expected = {cell['id']: mapping[cell['type']] for cell in actual_cells
        if cell['type'] != 'question' or cell.get('parent_id')}
    assert {task['id']: task['caste'] for task in cells} == expected
    assert len(cells) == len(expected), 'Every actual projected cell is announced exactly once'
    assert {task['caste'] for task in cells} >= {'forager', 'builder', 'guard'}
    questions = [cell for cell in actual_cells if cell['type'] == 'question' and cell.get('parent_id')]
    assert bool(questions) == (mission_path == 'decomposed')
    contributions = store.list('contributions', user, mission_id)
    assert any(item['caste'] == 'scout' and item['work'] == 'investigate' and item['status'] == 'applied'
        for item in contributions)
    scout_findings = [cell for cell in actual_cells if cell['type'] == 'finding' and cell.get('author_caste') == 'scout']
    assert scout_findings and all(cell.get('evidence') for cell in scout_findings)
    for cell in scout_findings:
        for evidence_id in cell['evidence']:
            operation = store.get('operations', evidence_id, user)
            assert operation['status'] == 'completed' and operation['task_id'] == mission_id
    (tmp_path / 'mission-evidence.json').write_text(json.dumps({'path': mission_path, 'expected_cells': expected,
        'observed_cells': {task['id']: task['caste'] for task in cells}, 'brain_calls': app.state.runtime.provider.calls,
        'scout_evidence_ids': [identifier for cell in scout_findings for identifier in cell['evidence']]}, indent=2), encoding='utf-8')
    consensus = [(frame["type"], frame["data"].get("outcome") or frame["data"].get("vote")) for frame in events if frame["type"].startswith("consensus")]
    assert ("consensus.closed", "approved") in consensus, (consensus, [f["type"] for f in events[-25:]])
    metrics = [frame["data"] for frame in events if frame["type"] == "metrics.sample"]
    assert max(item["throughputPerMin"] for item in metrics) > 0

    # the console's own zod schema accepts every frame we sent
    if shutil.which("npx") and (CONSOLE / "node_modules" / "zod").exists():
        checked = await asyncio.to_thread(
            subprocess.run,
            f'npx tsx scripts/validate-frames.ts "{stream}"',
            check=False,
            cwd=CONSOLE,
            capture_output=True,
            text=True,
            shell=True,
            timeout=120,
        )
        assert checked.returncode == 0, checked.stderr[-2000:]
        assert json.loads(checked.stdout.strip().splitlines()[-1])["invalid"] == 0


def test_mission_end_states_are_projected_truthfully():
    """Blocked is never shown as still running; closing a mission closes its open cells; resume re-opens."""
    session = HiveSession(None, None, SimpleNamespace(colony_engine=SimpleNamespace(colony=None)), None, time.time())
    t0, t1 = "2026-11-09T10:00:00+00:00", "2026-11-09T10:05:00+00:00"
    mission = {"id": "m1", "title": "Pick", "goal": "Pick", "mode": "colony", "status": "running", "priority": 0, "created_at": t0, "updated_at": t0}
    question = {"id": "q1", "task_id": "m1", "type": "question", "parent_id": "root", "status": "open", "text": "Which?", "created_at": t0, "updated_at": t0}

    running = session.project_task(mission)
    assert running["status"] == "running" and "endedAt" not in running
    assert session.project_cell(question)["status"] == "queued"

    blocked = session.project_task({**mission, "status": "blocked", "blocked_reason": "execution_budget", "updated_at": t1})
    frames = session.diff_task(running, blocked)
    assert [frame["type"] for frame in frames] == ["task.failed"]
    assert frames[0]["data"]["retryable"] is True and "execution_budget" in frames[0]["data"]["error"]
    assert blocked["endedAt"] > blocked["createdAt"]
    closed = session.project_cell(question)
    assert closed["status"] == "cancelled" and closed["endedAt"] == blocked["endedAt"]

    resumed = session.project_task({**mission, "status": "running", "updated_at": t1})
    frames = session.diff_task(blocked, resumed)
    assert [frame["type"] for frame in frames] == ["task.created"] and frames[0]["data"]["task"]["status"] == "running"
    assert session.project_cell(question)["status"] == "queued"


@pytest.fixture(params=['sqlite', 'postgres'])
def projection(request, tmp_path):
    store = request.getfixturevalue('pg_store') if request.param == 'postgres' else Store(tmp_path)
    auth = Auth(store)
    owner, _ = auth.register('projection@example.com', 'protocol test password', 'Projection')
    session = HiveSession(None, store, SimpleNamespace(colony_engine=SimpleNamespace(colony=None)), None, time.time())
    session.principal = owner
    session.cursor = store.event_cursor(owner)
    return SimpleNamespace(store=store, auth=auth, owner=owner, session=session)


def projection_root(c, *, mode='colony', scope='private'):
    return c.store.create('tasks', {'title': 'Actual mission', 'goal': 'Actual mission',
        'mode': mode, 'status': 'queued', 'priority': 5}, c.owner, scope=scope)


def projection_cell(c, root, kind='question', *, scope='private', **values):
    return c.store.create('cells', {'type': kind, 'status': 'open', 'text': 'Actual cell', **values},
        c.owner, task_id=root['id'], scope=scope)


def projection_filler(c, root, count):
    # Use the real producer and visibility capture, never fabricate event rows.
    for index in range(count):
        c.store.emit(c.owner, root['id'], 'diagnostic.tick', {'index': index})


def created_ids(frames):
    return [frame['data']['task']['id'] for frame in frames if frame['type'] == 'task.created']


def assert_sequence(frames, first=1):
    assert [frame['seq'] for frame in frames] == list(range(first, first + len(frames)))


def test_actual_batch_registers_root_before_coalesced_cells(projection):
    c = projection
    root = projection_root(c)
    root_question = projection_cell(c, root, parent_id=None)
    question = projection_cell(c, root, parent_id=root_question['id'])
    c.store.update('cells', question['id'], c.owner, {'status': 'answered'})
    c.store.update('tasks', root['id'], c.owner, {'status': 'running'})
    finding = projection_cell(c, root, 'finding', question_id=question['id'])
    events = c.store.events(c.owner, after=c.session.cursor, limit=500)
    assert [(e['payload']['kind'], e['payload']['operation']) for e in events] == [
        ('tasks', 'created'), ('cells', 'created'), ('cells', 'created'),
        ('cells', 'updated'), ('tasks', 'updated'), ('cells', 'created')]
    frames = c.session.poll()
    assert created_ids(frames) == [root['id'], question['id'], finding['id']]
    assert c.session.tasks[question['id']]['status'] == 'done'
    assert root_question['id'] not in c.session.tasks
    assert_sequence(frames)
    assert c.session.poll() == []
    assert len(c.session.contributions) == 3


@pytest.mark.parametrize('mode', ['colony', 'hybrid'])
def test_future_root_version_retains_children_across_actual_500_event_boundary(projection, mode):
    c = projection
    root = projection_root(c, mode=mode)
    if mode == 'colony':
        child = projection_cell(c, root, parent_id='root-question')
    else:
        child = c.store.create('tasks', {'title': 'Diagnostic child', 'parent_id': root['id'],
                'root_id': root['id'], 'status': 'queued', 'is_diagnostic': True}, c.owner)
    projection_filler(c, root, 498)
    updated = c.store.update('tasks', root['id'], c.owner, {'status': 'running'})
    first = c.session.poll()
    assert first == [] and root['id'] not in c.session.missions
    pending = c.session.pending_cells if mode == 'colony' else c.session.pending_tasks
    assert child['id'] in pending
    second = c.session.poll()
    assert created_ids(second) == [root['id'], child['id']]
    assert c.session.missions[root['id']]['version'] == updated['version']
    assert not c.session.pending_cells and not c.session.pending_tasks
    assert_sequence(second)
    assert c.session.poll() == []


def test_future_cell_version_is_not_projected_early_or_counted_twice(projection):
    c = projection
    root = projection_root(c)
    c.session.poll()
    first_seq = c.session.seq
    child = projection_cell(c, root, parent_id='root-question')
    projection_filler(c, root, 499)
    c.store.update('cells', child['id'], c.owner, {'status': 'answered'})
    assert c.session.poll() == []
    assert child['id'] in c.session.pending_cells and child['id'] not in c.session.tasks
    assert len(c.session.contributions) == 1
    frames = c.session.poll()
    assert created_ids(frames) == [child['id']]
    assert c.session.tasks[child['id']]['status'] == 'done'
    assert len(c.session.contributions) == 1 and not c.session.pending_cells
    assert_sequence(frames, first_seq + 1)
    assert c.session.poll() == []


def test_terminal_root_marker_follows_all_same_batch_child_projections(projection):
    c = projection
    root = projection_root(c)
    question = projection_cell(c, root, parent_id='root-question')
    c.store.update('cells', question['id'], c.owner, {'status': 'answered'})
    finding = projection_cell(c, root, 'finding', question_id=question['id'])
    c.store.update('tasks', root['id'], c.owner, {'status': 'completed'})
    frames = c.session.poll()
    assert set(created_ids(frames)) == {root['id'], question['id'], finding['id']}
    assert frames[-1]['type'] == 'task.completed' and frames[-1]['data']['id'] == root['id']
    assert c.session.tasks[root['id']]['status'] == 'done'
    assert_sequence(frames)
    assert c.session.poll() == []


def test_pending_identifiers_do_not_bypass_current_parent_privacy(projection):
    c = projection
    viewer, _ = c.auth.register('viewer@example.com', 'protocol test password', 'Viewer',
        invite_token=c.auth.invite(c.owner))
    c.session.principal = viewer
    c.session.cursor = c.store.event_cursor(viewer)
    root = projection_root(c, scope='team')
    question = projection_cell(c, root, parent_id='root-question', scope='team')
    projection_filler(c, root, 498)
    c.store.update('tasks', root['id'], c.owner, {'status': 'running'})
    assert c.session.poll() == []
    assert question['id'] in c.session.pending_cells
    c.store.update('tasks', root['id'], c.owner, {'scope': 'private'})
    assert c.session.poll() == []
    assert not c.session.pending_cells and not c.session.pending_tasks
    assert not c.session.tasks and not c.session.missions

