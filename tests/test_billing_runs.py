"""Task-level cost comparisons need complete, unique charges for every reservation."""
from decimal import Decimal
import json

import pytest

from hive.billing import BillingService
from hive.billing_runs import summarize_runs
from hive.model_routing import RoutingUpdate
from test_billing import csv
from test_model_routing import ordinary_runtime, setup


def fixtures():
    calls, charges, roots = [], {}, {}
    for key, strategy, amounts in (("a", "priority", ("1.5", "0.5")), ("b", "economy", ("0.4", "1.8", "0.2"))):
        state = {"state": "completed", "used": len(amounts) * 11, "reserved": 0, "revision": 1, "entries": {}}
        for index, amount in enumerate(amounts):
            ref = key + str(index)
            state["entries"][ref] = 11
            charges[len(calls)] = ("CNY", Decimal(amount))
            root = index == 0
            calls.append({"root_task": key, "source_task": key if root else key+"-child", "goal_version": 1,
                "reservation_ref": ref, "complete": True, "input_tokens": 6, "output_tokens": 5, "eligible_count": 2,
                "cohort": "same" if root else None, "candidate_signature": "p1", "created_at": "2026-11",
                "strategy": strategy, "selected_by": strategy, "stage": "review" if index==len(amounts)-1 else "work"})
        roots[key] = state
    return calls, charges, roots


def test_all_calls_in_completed_family_including_retries():
    calls, charges, roots = fixtures()
    report = summarize_runs(calls, charges, roots)
    assert report["coverage"] == {"total": 2, "eligible": 2, "paired": 2, "unpaired": 0, "exclusions": {}, "legacy_calls": 0}
    row, = report["comparisons"]
    assert row == {"currency": "CNY", "pairs": 1, "priority": "2.0", "economy": "2.4",
                   "difference": "-0.4", "priority_calls": 2, "economy_calls": 3,
                   "cheaper": 0, "equal": 0, "costlier": 1}


@pytest.mark.parametrize("fault,reason", [
    ("no-charge", "statement_gap"), ("expired", "settlement_gap"), ("incomplete", "not_completed"),
    ("second-revision", "revision_changed"), ("doubled", "receipt_gap"), ("pinned", "mixed_routing"),
    ("changed-candidates", "candidate_changed"), ("cross-currency", "multiple_currencies"),
    ("units", "usage_gap"), ("extra-reservation", "receipt_gap"), ("reused", "receipt_gap"),
])
def test_incomplete_or_incomparable_bills_do_not_claim_task_savings(fault, reason):
    calls, charges, roots = fixtures()
    if fault == "no-charge":
        del charges[3]
    elif fault == "expired":
        roots["b"]["entries"]["b1"] = None
    elif fault == "incomplete":
        roots["b"]["state"] = "running"
    elif fault == "second-revision":
        roots["b"]["revision"] = 2
    elif fault == "doubled":
        calls[3]["reservation_ref"] = "b0"
    elif fault == "pinned":
        calls[3]["selected_by"] = "pinned"
    elif fault == "changed-candidates":
        calls[3]["candidate_signature"] = "changed"
    elif fault == "cross-currency":
        charges[3] = ("USD", Decimal("0.01"))
    elif fault == "units":
        roots["b"]["used"] += 1
    elif fault == "extra-reservation":
        roots["b"]["entries"]["untracked"] = 10
    elif fault == "reused":
        calls[3]["reservation_ref"] = "a1"
    report = summarize_runs(calls, charges, roots)
    assert not report["comparisons"]
    assert report["coverage"]["exclusions"] == {reason: 1}


def test_incompatible_runs_stay_unpaired_and_older_calls_are_not_guessed():
    calls, charges, roots = fixtures()
    calls[2]["cohort"] = "other"
    calls.append({"source_task": "legacy"})
    report = summarize_runs(calls, charges, roots)
    assert not report["comparisons"]
    assert report["coverage"]["legacy_calls"] == 1
    assert report["coverage"]["unpaired"] == 2


async def exercise_full_cost(environment):
    router, user, large, small = setup(environment)
    billing = BillingService(router.store)
    sources = []
    for stage, provider in (("priority", large), ("economy", small)):
        if stage == "economy":
            router.update(user, RoutingUpdate(version=0, policy={"strategy": stage}))
        runtime, model, task = ordinary_runtime(environment, scope="team")
        raw_request = model.request

        async def with_id(*args, **kwargs):
            response, base = await raw_request(*args, **kwargs)
            response.headers["x-request-id"] = f"{stage}-{len(model.requests)}"
            return response, base

        model.request = with_id
        await runtime.execute_turn(user, runtime.claim(user, task["id"]))
        verifier = next(t for t in router.store.list("tasks", user)
                        if t.get("is_verifier") and t["parent_id"] == task["id"])
        await runtime.execute_turn(user, runtime.claim(user, verifier["id"]))
        runtime.maintenance()
        sources.append(task["id"])
        part = billing.import_bill(user, provider["id"], csv(f"{stage}-1,{provider['model']},70,30,CNY,0.1"))
        assert not billing.report(user)["task_runs"]["comparisons"]
        cost = "0.5" if stage == "priority" else "0.25"
        last = billing.import_bill(user, provider["id"], csv(f"{stage}-2,{provider['model']},70,30,CNY,{cost}"))
    result = billing.report(user, limit=1)
    grouped = result["task_runs"]
    assert grouped["coverage"]["paired"] == 2
    pair, = grouped["comparisons"]
    assert pair["pairs"] == pair["cheaper"] == 1 and Decimal(pair["difference"]) == Decimal("0.25")
    assert not any(key in json.dumps(result) for key in sources + ["Calculate an answer", "priority-1"])
    assert billing.report(user, batch_id=part["batch_id"])["task_runs"] is None
    billing.void(user, last["batch_id"])
    after = billing.report(user)["task_runs"]
    assert not after["comparisons"] and after["coverage"]["exclusions"] == {"statement_gap": 1}


async def test_full_task_cost_real_reservations(environment):
    await exercise_full_cost(environment)

