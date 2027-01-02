"""A verified model output is an atomic handoff, not a completed business action."""
import pytest
from test_enterprise_proposal_adoption import adoption_case as adoption_fixture
from test_enterprise_proposal_adoption import started
from test_enterprise_proposal_config import config_case  # noqa: F401
from test_enterprise_proposal_tasks import (  # noqa: F401
    decimal_case,
    decimal_pg_url,
    forbidden_model,
    prepare_case,
    supplier_context,
)
from test_runtime import ScriptedProvider

from hive.enterprise.artifact_proofs import EVENT, read_verified_artifact
from hive.store import AccessError

adoption_case = adoption_fixture


async def verified_candidate(c):
    runtime = c.app.state.runtime
    # Preparation fixtures intentionally store no model credentials. A real
    # Runtime still opens the saved key even for this deterministic provider.
    c.store.update("providers", c.prep_provider["id"], c.user, {"api_key": runtime.vault.seal("")})
    process = started(c)
    c.processes.tick()
    def candidate(context):
        return {"action": "complete", "summary": "明确标记为内部声明的合约输出",
                "output": {"legal": "本地内部合成资料", "day": c.until},
                "evidence": [context["recent_operations"][0]["id"]]}
    runtime.provider = ScriptedProvider([
        {"action": "tool", "summary": "保存用于本地协议测试的内部声明",
         "tool": "files.write", "arguments": {"path": "internal-declaration.txt", "content": "本地内部合成资料；不是外部核验"}},
        candidate,
        {"action": "complete", "summary": "独立确定性协议核验",
         "output": {"passed": True, "issues": []}},
    ])
    task = c.store.get("tasks", c.prepared["task"]["id"], c.user)
    await runtime.execute_turn(c.user, runtime.claim(c.user, task["id"]))
    assert c.store.get("tasks", task["id"], c.user)["status"] == "queued"
    await runtime.execute_turn(c.user, runtime.claim(c.user, task["id"]))
    task = c.store.get("tasks", task["id"], c.user)
    assert task["status"] == "waiting_children", task.get("error")
    verifier = runtime.children(c.user, task)[0]
    await runtime.execute_turn(c.user, runtime.claim(c.user, verifier["id"]))
    review = c.store.list("artifacts", c.user, task_id=verifier["id"])[0]
    task = c.store.get("tasks", task["id"], c.user)
    assert c.store.get("tasks", verifier["id"], c.user)["status"] == "completed"
    assert runtime.provider.calls == 3
    return process, runtime, task, review


@pytest.mark.asyncio
async def test_actual_verified_output_waits_for_business_and_stays_strongly_readable(adoption_case):
    c = adoption_case
    process, _, task, review = await verified_candidate(c)
    result = c.store.finalize_verified(c.user, task["id"], task["version"], task["pending_artifact"],
                                       review["id"], review["output"])
    assert result["status"] == "waiting_proposal"
    assert result["enterprise_proposal_state"] == "verified" and not result["memory_pending"]
    assert result["lease_until"] == 0 and result["verified_artifact"] == task["pending_artifact"]
    with c.store._read_snapshot() as connection:
        proof = read_verified_artifact(c.store, connection, c.user, task["id"], result["verified_artifact"])
    assert proof.output == {"legal": "本地内部合成资料", "day": c.until}
    c.processes.tick()
    actual = c.processes.get(c.user, process["id"])
    assert actual["current_node"] == "draft" and actual["status"] in {"waiting_ai", "waiting_proposal"}
    assert not c.store.list("enterprise_tool_intents", c.user)
    import time

    from hive.enterprise.proposal_handoff import ready_proposals
    assert [item["id"] for item in ready_proposals(c.store, time.time())] == [task["id"]]


@pytest.mark.asyncio
async def test_revocation_before_finalization_leaves_no_partial_publication(adoption_case):
    c = adoption_case
    _, _, task, review = await verified_candidate(c)
    before = c.store.get("artifacts", task["pending_artifact"], c.user)
    c.store.update("grants", c.prep_grant["id"], c.user, {"revoked": True})
    with pytest.raises(AccessError):
        c.store.finalize_verified(c.user, task["id"], task["version"], task["pending_artifact"],
                                  review["id"], review["output"])
    # A trusted database inspection verifies atomicity after public access is revoked.
    assert c.store.system_get("artifacts", before["id"], c.user.tenant_id) == before
    actual = c.store.system_get("tasks", task["id"], c.user.tenant_id)
    assert actual["status"] == "waiting_children" and not actual.get("verified_artifact")
    with c.store._read_snapshot() as connection:
        assert connection.execute("SELECT COUNT(*) AS n FROM events WHERE tenant_id=? AND task_id=? AND event_type=?",
            (c.user.tenant_id, task["id"], EVENT)).fetchone()["n"] == 0


@pytest.mark.asyncio
async def test_explicit_resume_after_verified_handoff_preserves_business_phase(adoption_case):
    c = adoption_case
    _, runtime, task, review = await verified_candidate(c)
    result = c.store.finalize_verified(c.user, task["id"], task["version"], task["pending_artifact"],
                                       review["id"], review["output"])
    path = f"/api/enterprise/tool-bridge/tasks/{task['id']}"
    paused = c.client.post(path+"/actions", json={"action": "pause", "version": result["version"]})
    assert paused.status_code == 200, paused.text
    control = c.client.get(path+"/control").json()
    assert control["status"] == "paused" and control["can_resume"] is True
    resumed = c.client.post(path+"/actions", json={"action": "resume", "version": control["version"]})
    assert resumed.status_code == 200, resumed.text
    actual = c.store.get("tasks", task["id"], c.user)
    assert actual["status"] == "waiting_proposal" and actual["enterprise_proposal_state"] == "verified"
    assert actual["verified_artifact"] == result["verified_artifact"] and runtime.provider.calls == 3
    assert c.client.post(path+"/actions", json={"action": "resume", "version": actual["version"]}).status_code == 409
    assert c.store.get("tasks", task["id"], c.user) == actual
