"""Server stamps describe the dispatched invocation, never a later database read."""
from copy import deepcopy

import pytest
from test_enterprise_artifact_publication import publication_case as publication_fixture
from test_enterprise_decimal import decimal_case as decimal_fixture
from test_enterprise_decimal import decimal_pg_url as decimal_pg_fixture
from test_enterprise_swarm_publication import swarm_case as swarm_fixture

from hive.enterprise.artifact_proofs import INPUT_PROTOCOL, task_input_digest, verifier_contract
from hive.enterprise.records import stable_id
from hive.models import TaskCreate

decimal_case = decimal_fixture
decimal_pg_url = decimal_pg_fixture
swarm_case = swarm_fixture
publication_case = publication_fixture


def test_real_producer_and_verifier_decisions_hold_exact_host_input_contract(publication_case):
    store, user, _, task, verifier, _ = publication_case
    for actual in (task, store.get("tasks", verifier["id"], user)):
        record = store.list("decisions", user, actual["id"])[0]
        assert record["input_contract_protocol"] == INPUT_PROTOCOL
        assert record["task_input_digest"] == task_input_digest(actual)
        assert record["verification_input_digest"] == stable_id(actual.get("verification_input"))
        assert not {"input_contract_protocol", "task_input_digest", "verification_input_digest"} & record["decision"].keys()
    actual = store.get("tasks", verifier["id"], user)
    contract = verifier_contract(task)
    assert all(stable_id(actual[key]) == stable_id(value) for key, value in contract.items())


@pytest.mark.asyncio
@pytest.mark.parametrize("field,value", [("goal", "Different internal goal without advancing epoch"),
    ("verification_input", {"goal": "different frozen verifier input"})])
async def test_stamp_is_not_backfilled_from_mutable_caller_or_post_rpc_database(swarm_case, field, value):
    runtime, user, colony_task, _, brain = swarm_case
    store = runtime.store
    task = runtime.create_task(user, TaskCreate(title="Invocation input freeze", goal="Original immutable invocation",
        grant_id=colony_task["grant_id"], provider_id=colony_task["provider_id"]))
    claimed = runtime.claim(user, task["id"])
    original = deepcopy(claimed)

    def changed_while_in_flight(context):
        assert context["goal"] == original["goal"]
        claimed[field] = value
        store.update("tasks", task["id"], user, {field: value})
        return {"action": "complete", "summary": "Protocol fixture output", "output": {"ok": True}}

    brain.decisions.append(changed_while_in_flight)
    await runtime.decide(user, claimed)
    record = store.list("decisions", user, task["id"])[0]
    assert record["input_contract_protocol"] == INPUT_PROTOCOL
    assert record["task_input_digest"] == task_input_digest(original)
    assert record["verification_input_digest"] == stable_id(original.get("verification_input"))
    current = store.get("tasks", task["id"], user)
    if field == "goal":
        assert record["task_input_digest"] != task_input_digest(current)
    else:
        assert record["verification_input_digest"] != stable_id(current["verification_input"])
