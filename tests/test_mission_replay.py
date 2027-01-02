"""Exercise native contribution turns, not replay-specific mock cells."""

import json
from pathlib import Path

import httpx
import pytest
from test_enterprise_swarm_publication import ProtocolProvider, actual_turn, decimal_case, decimal_pg_url  # noqa: F401
from test_enterprise_swarm_publication import swarm_case as swarm_fixture

from hive.auth import Auth
from hive.mission_replay import mission_replay
from hive.models import TaskCreate
from hive.runtime import Runtime
from hive.store import AccessError, ConflictError, NotFoundError

swarm_case = swarm_fixture


async def book_fair(runtime, user, grant, provider):
    """Script a small, fully local print decision. No network or real vendor data."""
    task = runtime.create_task(
        user,
        TaskCreate(
            title="周末书展 · 选择印刷方案",
            mode="colony",
            max_steps=80,
            quorum=2,
            goal="为周末书展印制 600 份导览册，预算 2,000 元，48 小时内送达。比较甲、乙两份报价，选出可行方案。",
            grant_id=grant["id"],
            provider_id=provider["id"],
        ),
    )
    store, engine = runtime.store, runtime.colony_engine
    agents = engine.colony.ensure(user.tenant_id, user.user_id)
    task = engine.seed(user, task, agents)
    case = runtime, user, task, agents, runtime.provider

    def cells(kind):
        return [x for x in store.list("cells", user, task["id"]) if x["type"] == kind]

    async def turn(role, work, focus, body, number=0):
        agent = [a for a in agents if a["caste"] == role][number]
        return await actual_turn(case, agent, work, focus, body)

    await turn(
        "orchestrator",
        "decompose",
        cells("question")[0]["id"],
        {
            "action": "ask",
            "summary": "分别核算总价和交期。",
            "questions": [{"text": "加上运费，哪家总价更低？"}, {"text": "哪家能在 48 小时内送达？"}],
        },
    )
    for i, (question, claim) in enumerate(
        zip(
            cells("question")[1:],
            [
                "甲每份 2.40 元，运费 150 元，合计 1,590 元。乙每份 2.80 元，运费 90 元，合计 1,770 元。",
                "甲承诺 72 小时送达，乙承诺 36 小时送达。只有乙符合 48 小时的交付要求。",
            ],
            strict=True,
        )
    ):
        await turn(
            "scout",
            "investigate",
            question["id"],
            {
                "action": "tool",
                "tool": "files.write",
                "summary": "记录演练报价。",
                "arguments": {"path": f"quote-{i}.txt", "content": claim},
            },
            i,
        )
        receipt = store.list("operations", user, task["id"])[-1]
        await turn(
            "scout",
            "investigate",
            question["id"],
            {
                "action": "report",
                "summary": "核对报价条件。",
                "findings": [{"claim": claim, "evidence": [receipt["id"]], "confidence": 1.0}],
            },
            i,
        )
    sources = [cell["id"] for cell in cells("finding")]
    await turn(
        "builder",
        "propose",
        None,
        {
            "action": "propose",
            "summary": "建议选择甲，总价 1,590 元，比乙少 180 元。",
            "builds_on": sources,
            "output": {"answer": "甲"},
        },
    )
    first = cells("candidate")[0]["id"]
    for i, reason in enumerate(
        ["甲的交期为 72 小时，超过时限 24 小时。", "方案只比较了价格，没有核对交货时间。"]
    ):
        await turn(
            "guard",
            "evaluate",
            first,
            {
                "action": "critique",
                "summary": reason,
                "stance": "refute",
                "severity": "critical",
                "issues": [["交期超出 48 小时上限。", "请先排除无法按时交付的方案。"][i]],
            },
            i,
        )
    await turn(
        "builder",
        "refine",
        first,
        {
            "action": "refine",
            "summary": "改选乙。总价 1,770 元，预算剩余 230 元。36 小时送达，比截止时间提前 12 小时。",
            "builds_on": sources,
            "output": {"answer": "乙"},
        },
        1,
    )
    revised = cells("candidate")[-1]["id"]
    for i, reason in enumerate(
        ["600 × 2.80 + 90 = 1,770 元，符合预算。", "乙的 36 小时交期符合要求，已补上首版遗漏的条件。"]
    ):
        await turn(
            "guard",
            "evaluate",
            revised,
            {
                "action": "critique",
                "summary": reason,
                "stance": "support",
            },
            i,
        )
    return task["id"]


def sample_data(page):
    """Keep real frame order and content, substitute presentation IDs and a fictional clock."""
    identifiers = {}
    frames = []
    for index, source in enumerate(page["frames"], 1):
        frame = {**source, "seq": index, "at": f"2026-01-01T02:00:{index * 4:02d}Z"}
        for key in ("cell", "question", "candidate", "previous"):
            if value := frame.get(key):
                frame[key] = identifiers.setdefault(value, f"cell-{len(identifiers) + 1:02}")
        frames.append(frame)
    return {"schema": page["schema"], "task": {**page["task"], "id": "book-fair"}, "frames": frames}


@pytest.mark.asyncio
async def test_offline_example_matches_real_homegrown_turns(environment):
    store, user, vault, grant, provider = environment
    runtime = Runtime(store, vault, store.data_dir, ProtocolProvider([]))
    identifier = await book_fair(runtime, user, grant, provider)
    page = mission_replay(store, user, identifier)
    assert page["task"]["status"] == "completed"
    assert page["skipped"] == page["earlier"] == 0
    assert [v["outcome"] for v in page["frames"] if v["kind"] == "decision"] == ["rejected", "approved"]
    assert sample_data(page) == json.loads(
        (Path(__file__).parents[1] / "web/src/replay/book-fair.json").read_text("utf8")
    )


@pytest.mark.asyncio
async def test_pinned_pages_exclude_new_work_and_isolate_private_material(swarm_case):
    runtime, user, task, agents, _ = swarm_case
    store, tid = runtime.store, task["id"]
    builder = next(a for a in agents if a["caste"] == "builder")
    guard = next(a for a in agents if a["caste"] == "guard")
    await actual_turn(
        swarm_case,
        builder,
        "propose",
        None,
        {
            "action": "propose",
            "summary": "First version",
            "output": {"answer": "PRIVATE_OUTPUT"},
            "explanation": "PRIVATE_RATIONALE",
        },
    )
    root = mission_replay(store, user, tid, limit=1)
    assert [x["kind"] for x in root["frames"]] == ["goal"]
    assert root["next_after"] == root["frames"][0]["seq"]
    candidate = next(c for c in store.list("cells", user, tid) if c["type"] == "candidate")
    await actual_turn(
        swarm_case,
        guard,
        "evaluate",
        candidate["id"],
        {"action": "critique", "summary": "Checked locally", "stance": "support"},
    )
    store.emit(
        user, tid, "colony.consensus.closed", {"id": candidate["id"], "outcome": "approved", "text": "FORGED"}
    )
    store.emit(user, tid, "colony.cell.recorded", {"cell_id": candidate["id"], "text": "FORGED"})
    cursor = {"after": root["next_after"], "through": root["through"], "snapshot": root["snapshot"]}
    second = mission_replay(store, user, tid, **cursor)
    assert second["next_after"] is None and [v["kind"] for v in second["frames"]] == ["candidate"]
    with store._read_snapshot() as c:
        count = dict(c.execute("SELECT COUNT(*) AS n, MAX(id) AS m FROM events").fetchone())
    full = mission_replay(store, user, tid)
    assert full["frames"][:-1] == root["frames"] + second["frames"]
    assert full["frames"][-1]["kind"] == "critique"
    assert full["frames"][-1]["candidate"] == second["frames"][0]["cell"]
    assert full["frames"][-1]["stance"] == "support"
    for forbidden in (
        "PRIVATE_",
        "FORGED",
        user.tenant_id,
        user.user_id,
        "turn_proof",
        "output",
        "provider_id",
        "contribution",
        "identity_version",
        "reputation",
        "grant_id",
    ):
        assert forbidden not in json.dumps(full)
    with store._read_snapshot() as c:
        assert dict(c.execute("SELECT COUNT(*) AS n, MAX(id) AS m FROM events").fetchone()) == count
    with pytest.raises(ConflictError):
        mission_replay(store, user, tid, **{**cursor, "snapshot": "0" * 64})
    store.update("tasks", tid, user, {"goal_version": 2, "goal": "Changed goal"})
    with pytest.raises(ConflictError):
        mission_replay(store, user, tid, **cursor)
    new = mission_replay(store, user, tid)
    assert new["frames"] == [] and new["earlier"] == 3


def test_same_team_does_not_mean_same_mission_or_snapshot(swarm_case):
    runtime, user, task, agents, _ = swarm_case
    auth, store = Auth(runtime.store), runtime.store
    peer, _ = auth.register(
        "viewer@example.test", "private local test", "Viewer", invite_token=auth.invite(user)
    )
    other, _ = auth.register("other@example.test", "other local test", "Other")
    with pytest.raises(AccessError):
        mission_replay(store, peer, task["id"])
    with pytest.raises(NotFoundError):
        mission_replay(store, other, task["id"])
    shared = runtime.create_task(
        user,
        TaskCreate(
            title="Team review",
            goal="Compare two examples",
            scope="team",
            mode="colony",
            grant_id=task["grant_id"],
            provider_id=task["provider_id"],
        ),
    )
    runtime.colony_engine.seed(user, shared, agents)
    public = mission_replay(store, peer, shared["id"])
    assert [v["summary"] for v in public["frames"]] == [shared["goal"]]
    with pytest.raises(ConflictError):
        mission_replay(store, user, shared["id"], through=public["through"], snapshot=public["snapshot"])
    with pytest.raises(NotFoundError):
        mission_replay(store, other, shared["id"])


def test_invalid_or_damaged_record_does_not_become_a_frame(swarm_case):
    runtime, user, task, _, _ = swarm_case
    store, tid = runtime.store, task["id"]
    for bad in (
        {"limit": 0},
        {"limit": 101},
        {"after": 1},
        {"after": -1},
        {"through": 3},
        {"after": 2**65},
        {"after": 4, "through": 3, "snapshot": "bad"},
    ):
        with pytest.raises(ValueError):
            mission_replay(store, user, tid, **bad)
    with store._transaction() as c:
        c.execute(
            "UPDATE events SET payload=? WHERE tenant_id=? AND task_id=? AND event_type=?",
            ('{"cell_digest":"changed"}', user.tenant_id, tid, "colony.cell.recorded"),
        )
    page = mission_replay(store, user, tid)
    assert not page["frames"] and page["skipped"] == 1


@pytest.mark.asyncio
async def test_replay_http_auth_paging_and_cache_headers(tmp_path):
    from hive.api import create_app

    app = create_app(tmp_path, run_workers=False)
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://testserver") as client,
    ):
        runtime = app.state.runtime
        owner, token = app.state.auth.register("owner@example.test", "local testing account", "Owner")
        task = runtime.create_task(owner, TaskCreate(title="Read only", goal="List facts", mode="colony"))
        endpoint = f"/api/tasks/{task['id']}/replay"
        assert (await client.get(endpoint)).status_code == 401
        client.headers["Authorization"] = f"Bearer {token}"
        response = await client.get(endpoint)
        assert response.status_code == 200, response.text
        assert "no-store" in response.headers["cache-control"]
        assert response.json()["frames"] == []
        assert response.json()["schema"] == "hive.replay.v1"
        for params in ({"limit": 101}, {"after": 3}, {"snapshot": "invalid"}, {"through": 2**64}):
            assert (await client.get(endpoint, params=params)).status_code == 422
        _, other = app.state.auth.register("guest@example.test", "local testing account", "Guest")
        client.headers["Authorization"] = f"Bearer {other}"
        assert (await client.get(endpoint)).status_code == 404


@pytest.mark.asyncio
async def test_report_aliases_keep_replay_query_instead_of_opening_the_workspace(tmp_path, monkeypatch):
    from hive.api import create_app

    ui = tmp_path / "web"
    (ui / "assets").mkdir(parents=True)
    (ui / "report.html").write_text("report", encoding="utf-8")
    (ui / "index.html").write_text("workspace", encoding="utf-8")
    monkeypatch.setenv("HIVE_WEB_DIR", str(ui))
    app = create_app(tmp_path / "data", run_workers=False)
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://testserver") as client,
    ):
        for path in ("/report", "/report/", "/report.html"):
            result = await client.get(path + "?demo=replay&step=9", follow_redirects=True)
            assert result.status_code == 200 and result.text == "report"
            assert str(result.url) == "http://testserver/legacy/report.html?demo=replay&step=9"
