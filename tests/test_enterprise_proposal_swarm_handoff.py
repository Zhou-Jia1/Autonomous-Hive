"""Prepared colony output uses actual turns, votes and the same business handoff."""
import time
import uuid

import pytest
from test_enterprise_proposal_adoption import start_body
from test_enterprise_proposal_config import body, config_case, publish  # noqa: F401
from test_enterprise_proposal_tasks import (  # noqa: F401
    decimal_case,
    decimal_pg_url,
    forbidden_model,
    preparation,
    prepared,
    supplier_context,
)
from test_enterprise_proposal_tasks import prepare_case as prepare_fixture
from test_enterprise_swarm_publication import ProtocolProvider, actual_turn
from test_enterprise_swarm_publication import publish as publish_swarm

from hive.enterprise.artifact_proofs import read_verified_artifact
from hive.store import AccessError

prepare_case = prepare_fixture


@pytest.fixture
def colony_adoption_case(prepare_case):
    c = prepare_case
    c.processes = c.app.state.enterprise_processes
    c.definition = c.processes.create_definition(c.user, {"name": "采用真正蜂群节点", "nodes": [
        {"id": "draft", "type": "ai", "mode": "colony", "goal": "只整理内部声明",
         "output_schema": c.schema, "next": "review"},
        {"id": "review", "type": "approval", "approval": "all", "assignee_ids": [c.user.user_id], "next": "end"},
        {"id": "end", "type": "end"}]})
    mapping = body(c)
    mapping["spec"]["fixed_fields"]["/data/supplier_id"] = c.prep_record["id"]
    c.mapping = publish(c, mapping)
    c.input = c.records.create(c.user, {"object_key": "purchase_request", "title": "蜂群私有草稿输入", "scope": "private",
        "values": {"items": "资料", "quantity": 1, "unit": "台", "budget": "100", "currency": "CNY",
                   "delivery_date": c.until, "reason": "验证阶段衔接"}, "idempotency_key": uuid.uuid4().hex})
    request = preparation(c)
    request.update(record_id=c.input["id"], record_version=c.input["version"])
    c.prepared = prepared(c, request)
    runtime = c.app.state.runtime
    c.store.update("providers", c.prep_provider["id"], c.user, {"api_key": runtime.vault.seal("")})
    response = c.client.post("/api/enterprise/processes", json=start_body(c))
    assert response.status_code == 200, response.text
    c.processes.tick()
    runtime.provider = ProtocolProvider([])
    agents = runtime.colony_engine.colony.ensure(c.user.tenant_id, c.user.user_id)
    task = c.store.get("tasks", c.prepared["task"]["id"], c.user)
    mission = runtime.colony_engine.seed(c.user, task, agents)
    c.swarm = (runtime, c.user, mission, agents, runtime.provider)
    return c


@pytest.mark.asyncio
async def test_actual_prepared_colony_publication_waits_for_business_and_never_calls_model_afterward(colony_adoption_case, monkeypatch):
    c = colony_adoption_case
    runtime, user, mission, agents, brain = c.swarm
    forager = next(a for a in agents if a["caste"] == "forager")
    builder = next(a for a in agents if a["caste"] == "builder")
    await actual_turn(c.swarm, forager, "investigate", None, {"action": "tool", "summary": "生成本地合成内部声明原件",
        "tool": "files.write", "arguments": {"path": "declaration.txt", "content": "本地内部声明，非外部认证"}})
    operation = c.store.list("operations", user, mission["id"])[0]
    assert operation["status"] == "completed"
    await actual_turn(c.swarm, builder, "propose", None, {"action": "propose", "summary": "有真实工具回执的内部声明候选",
        "output": {"legal": "内部本地测试资料", "day": c.until}, "evidence": [operation["id"]]})
    candidate = next(item for item in c.store.list("cells", user, mission["id"]) if item["type"] == "candidate")
    with monkeypatch.context() as patch:
        patch.setattr(runtime.colony_engine, "check_commitment", lambda *args, **kwargs: False)
        # Preparation has explicit acceptance criteria: preserve its real
        # three-reviewer quorum rather than lowering the protocol for a test.
        for guard in [a for a in agents if a["caste"] == "guard"][:3]:
            await actual_turn(c.swarm, guard, "evaluate", candidate["id"],
                {"action": "critique", "summary": "实际持久核验", "stance": "support"})
    task = publish_swarm(c.swarm)
    assert task["status"] == "waiting_proposal" and task["enterprise_proposal_state"] == "verified"
    assert not task["memory_pending"]
    assert not c.store.list("memories", user, task_id=task["id"])
    messages = [event["payload"] for event in c.store.events(user, task_id=task["id"], limit=1000)
        if event["type"] == "colony.message"]
    assert all(item.get("summary") != "Verified result archived as experience" for item in messages)
    with c.store._read_snapshot() as connection:
        proof = read_verified_artifact(c.store, connection, user, task["id"], task["verified_artifact"])
    assert proof.output == {"legal": "内部本地测试资料", "day": c.until}
    assert task["id"] not in {row["id"] for row in runtime.colony_engine.active_missions()}
    calls = brain.calls
    with pytest.raises(AccessError):
        await runtime.colony_engine.ask(user, task, c.prep_provider, "不可再调用", {}, builder,
            {"work": "propose", "focus_id": None})
    assert brain.calls == calls
    from hive.enterprise.proposal_handoff import ready_proposals

    assert [item["id"] for item in ready_proposals(c.store, time.time())] == [task["id"]]
    c.processes.tick()
    assert c.processes.get(user, task["enterprise_process_id"])["current_node"] == "draft"
