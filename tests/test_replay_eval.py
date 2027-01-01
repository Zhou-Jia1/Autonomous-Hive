"""A recorded run can be checked again without rerunning a provider or tool."""

import pytest
from test_mission_replay import ProtocolProvider, book_fair
from test_model_routing import ordinary_runtime

from hive.artifact_proofs import read_verified_artifact
from hive.auth import Auth
from hive.replay_eval import ReplayCheck, evaluate
from hive.runtime import Runtime
from hive.store import AccessError, NotFoundError


async def complete(environment, count=100):
    store, user, _, _, _ = environment
    engine, _model, task = ordinary_runtime(
        environment, usage={"input_tokens": count - 30, "output_tokens": 30}
    )
    await engine.execute_turn(user, engine.claim(user, task["id"]))
    verifier = next(t for t in store.list("tasks", user) if t.get("parent_id") == task["id"])
    await engine.execute_turn(user, engine.claim(user, verifier["id"]))
    engine.maintenance()
    return store.get("tasks", task["id"], user)


@pytest.mark.asyncio
async def test_compare_previous_delivery_with_typed_target_and_persisted_meter(environment):
    store, user, *_ = environment
    previous = await complete(environment)
    task = await complete(environment, 80)
    check = ReplayCheck(baseline_id=previous["id"], expected={"answer": 42}, fail_on_token_increase=True)
    before = store.list("reservations", user)
    result = evaluate(store, user, task["id"], check, read_verified_artifact)
    assert result["passed"] and result["comparable"] and result["same_output"]
    assert result["delta"]["tokens"] == -40
    for rule in (
        ReplayCheck(expected={"answer": "42"}),
        ReplayCheck(max_steps=1),
        ReplayCheck(max_tokens=100),
    ):
        assert not evaluate(store, user, task["id"], rule, read_verified_artifact)["passed"]
    swapped = ReplayCheck(baseline_id=task["id"], fail_on_token_increase=True)
    assert not evaluate(store, user, previous["id"], swapped, read_verified_artifact)["passed"]
    assert before == store.list("reservations", user)
    outsider, _ = Auth(store).register(
        "observer@example.test", "private actor validation", "Observer", invite_token=Auth(store).invite(user)
    )
    with pytest.raises((AccessError, NotFoundError)):
        evaluate(store, outsider, task["id"], check, read_verified_artifact)
    store.update("artifacts", task["verified_artifact"], user, {"output": {"answer": 42, "changed": True}})
    assert not evaluate(store, user, task["id"], check, read_verified_artifact)["passed"]


@pytest.mark.asyncio
async def test_replay_reads_verified_votes_and_does_not_assume_comparability(environment):
    store, user, vault, grant, provider = environment
    engine = Runtime(store, vault, store.data_dir, ProtocolProvider([]))
    identifier = await book_fair(engine, user, grant, provider)
    check = ReplayCheck(expected={"answer": "乙"})
    result = evaluate(store, user, identifier, check, read_verified_artifact)
    replay = result["run"]["replay"]
    assert result["passed"] and replay["approved"] == 1 and replay["refutations"] >= 1
    assert not evaluate(store, user, identifier, ReplayCheck(max_refutations=0), read_verified_artifact)[
        "passed"
    ]
    baseline = await complete(environment)
    mismatch = evaluate(
        store, user, identifier, ReplayCheck(baseline_id=baseline["id"]), read_verified_artifact
    )
    assert not mismatch["comparable"] and mismatch["delta"] is None and not mismatch["passed"]
