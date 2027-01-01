"""A handoff changes work context without creating a separate coordination job."""

import asyncio
import json

import pytest
from pydantic import ValidationError

from hive.models import Decision, TaskCreate
from hive.runtime import SYSTEM, Runtime
from hive.specialist import current_handoff
from hive.store import AccessError, ConflictError


def relay(**changes):
    return Decision(
        action="handoff",
        summary="The two receipts are available.",
        handoff={
            "specialty": "Freight comparison",
            "next_step": "Check delivery fees.",
            "tools": ["files.read"],
            **changes,
        },
    )


def test_handoff_changes_lease_and_specialty_without_a_coordinator(environment):
    store, user, vault, grant, provider = environment
    runtime = Runtime(store, vault, store.data_dir)
    successor = Runtime(store, vault, store.data_dir)
    task = runtime.create_task(
        user,
        TaskCreate(
            title="Compare", goal="Compare two quotes", provider_id=provider["id"], grant_id=grant["id"]
        ),
    )
    first = runtime.claim(user, task["id"])
    asyncio.run(runtime.apply(user, first, relay()))
    with pytest.raises(ConflictError):
        runtime.commit(user, first, {"status": "completed"})
    next_turn = successor.claim(user, task["id"])
    assert next_turn["lease_epoch"] > first["lease_epoch"]
    assert next_turn["lease_owner"] == successor.worker_id != runtime.worker_id
    assert next_turn["goal"] == first["goal"] and next_turn["tool_scope"] == ["files.read"]
    assert len(store.list("tasks", user)) == 1
    ctx = successor.context(user, next_turn)
    assert ctx["specialist_handoff"]["specialty"] == "Freight comparison"
    assert [item["name"] for item in ctx["tools"]] == ["files.read"]
    assert "specialist" in successor.genetics.compile(next_turn, ctx, SYSTEM)[0]
    with pytest.raises(AccessError):
        asyncio.run(successor.apply(user, next_turn, relay(tools=["files.write"])))
    with pytest.raises(ValueError, match="Repeated"):
        asyncio.run(successor.apply(user, next_turn, relay()))
    assert current_handoff({**next_turn, "goal_version": 2}) is None
    assert current_handoff({**next_turn, "policy_version": 2}) is None
    asyncio.run(successor.apply(user, next_turn, relay(specialty="Synthesis", tools=[])))
    last = runtime.claim(user, task["id"])
    assert not runtime.context(user, last)["tools"]
    assert last["id"] == task["id"] and last["step"] == 2


def test_handoff_rejects_foreign_or_unverified_evidence(environment):
    store, user, vault, grant, _provider = environment
    runtime = Runtime(store, vault, store.data_dir)
    one, two = [
        runtime.create_task(user, TaskCreate(title=word, goal=word, grant_id=grant["id"]))
        for word in ("First", "Second")
    ]
    live = runtime.claim(user, one["id"])
    for kind, source, state in [("artifacts", one, "produced"), ("operations", two, "completed")]:
        record = store.create(kind, {"status": state}, user, task_id=source["id"])
        d = relay()
        d.evidence = [record["id"]]
        with pytest.raises(ValueError):
            asyncio.run(runtime.apply(user, live, d))
    assert not store.get("tasks", live["id"], user).get("specialist_handoff")


def test_frozen_stages_cannot_switch_roles(environment):
    store, _user, vault, _grant, _provider = environment
    runtime = Runtime(store, vault, store.data_dir)
    for values in (
        {"is_verifier": True},
        {"mode": "orchestrated"},
        {"mode": "colony"},
        {"is_workflow_step": True},
        {"execution_engine": "external"},
    ):
        assert "handoff" not in runtime.genetics.allowed_actions({"mode": "hybrid", **values})
    for fields in (
        {"action": "handoff", "summary": "test"},
        {**relay().model_dump(), "action": "wait"},
        {**relay().model_dump(), "output": {"bad": "extra"}},
    ):
        with pytest.raises(ValidationError):
            Decision.model_validate(fields)
    with pytest.raises(ValidationError):
        relay(specialty="  ")
    assert json.loads(relay().model_dump_json())["action"] == "handoff"


@pytest.mark.asyncio
async def test_specialist_to_verified_result_and_replay_fences(environment):
    import httpx
    from test_model_routing import FixtureModel, config

    from hive.artifact_proofs import read_verified_artifact
    from hive.replay_eval import ReplayCheck, evaluate

    class Script(FixtureModel):
        async def request(self, configuration, api_key, resource, payload=None):
            self.requests.append(payload)
            rows = [
                {
                    "action": "handoff",
                    "summary": "The records have been normalized.",
                    "handoff": {
                        "specialty": "Parcel counts",
                        "next_step": "Add the parcel counts.",
                        "tools": [],
                    },
                },
                {"action": "complete", "summary": "The total is 42.", "output": {"answer": 42}},
                {
                    "action": "complete",
                    "summary": "Independent total checked.",
                    "output": {"passed": True, "issues": []},
                },
            ]
            row = rows[len(self.requests) - 1]
            return httpx.Response(
                200, json={"choices": [{"message": {"content": json.dumps(row)}}], "usage": self.usage}
            ), configuration["base_url"]

    store, user, vault, grant, provider = environment
    store.update("providers", provider["id"], user, config("fixture", 1))
    model = Script()
    agents = [Runtime(store, vault, store.data_dir, model) for _ in range(3)]
    first, second, review = agents
    task = first.create_task(
        user,
        TaskCreate(
            title="Parcels",
            goal="Add 20 and 22 parcels.",
            mode="hive",
            grant_id=grant["id"],
            cost_budget={"currency": "CNY", "amount": "1"},
        ),
    )
    key = task["id"]
    await first.execute_turn(user, first.claim(user, key))
    moved = store.get("tasks", key, user)
    assert moved.get("specialist_handoff", {}).get("specialty") == "Parcel counts", moved.get("error")
    await second.execute_turn(user, second.claim(user, key))
    assert "Parcel counts" in json.dumps(model.requests[1])
    (verifier,) = [t for t in store.list("tasks", user) if t.get("parent_id") == key]
    assert verifier["is_verifier"]
    await review.execute_turn(user, review.claim(user, verifier["id"]))
    review.maintenance()
    result = evaluate(store, user, key, ReplayCheck(expected={"answer": 42}), read_verified_artifact)
    assert result["passed"] and result["run"]["metrics"]["specialist_handoffs"] == 1
    assert result["run"]["cost"]["used"] == "0.00039"
    assert len(model.requests) == 3 and result["run"]["metrics"]["tokens"] == 300
    store.update(
        "tasks", key, user, {"specialist_handoff": {**moved["specialist_handoff"], "summary": "altered"}}
    )
    assert not evaluate(store, user, key, ReplayCheck(), read_verified_artifact)["passed"]
