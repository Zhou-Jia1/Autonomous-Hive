"""Source permissions fence real runtime entry points, including in-flight results."""

import pytest
from test_enterprise_fulfillment import case as case_fixture
from test_enterprise_fulfillment import configure_ai

from hive.enterprise.permissions import AccessPolicy
from hive.models import Decision, TaskCreate
from hive.provider import ModelResult, ProviderError
from hive.store import AccessError

case = case_fixture


def running(case):
    ai = configure_ai(case)
    runtime = case.service.runtime
    case.store.update("providers", ai["provider_id"], case.owner, {"api_key": runtime.vault.seal("controlled-test-only")})
    chain = case.chain()
    plan = case.service.create(case.owner, chain["project"]["id"], case.body(chain, ai=ai))["plan"]
    case.service.tick()
    plan = case.service.for_record(case.owner, chain["project"]["id"])["plans"][0]
    task = case.store.get("tasks", plan["task_id"], case.owner)
    task = case.store.update("tasks", task["id"], case.owner, {"status": "running", "lease_epoch": task["lease_epoch"] + 1})
    return runtime, task, ai


def revoke_source(case):
    AccessPolicy(case.store).save(case.owner, "project", {"version": 0, "fields": {"scope": {"read": []}}})


def test_contract_obligation_fulfills_only_with_its_bound_physical_delivery_acceptance(case):
    chain = case.chain()
    before = case.store.get("enterprise_records", chain["obligation"]["id"], case.owner)
    plan = case.service.create(case.owner, chain["obligation"]["id"], case.body(chain, source="obligation"))["plan"]
    case.service.tick()
    assert case.service.for_record(case.owner, plan["record_id"])["plans"][0]["state"] == "open"
    acceptance = case.accept(chain)
    case.service.tick()
    completed = case.service.for_record(case.owner, plan["record_id"])["plans"][0]
    assert completed["state"] == "completed" and completed["completion_acceptance_ids"] == [acceptance["id"]]
    after = case.store.get("enterprise_records", plan["record_id"], case.owner)
    assert after["values"] == before["values"] and not after.get("domain_locks", {}).get("fulfillment")


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", [False, True])
async def test_inflight_model_result_is_retained_and_charged_without_new_decision(case, failure):
    runtime, task, _ = running(case)

    class ControlledProvider:
        async def decide(self, *_):
            revoke_source(case)
            if failure:
                error = ProviderError("controlled failed response")
                error.billable_tokens, error.raw = 11, {"controlled": "failed"}
                raise error
            return ModelResult(Decision(action="complete", summary="controlled late result", output={"ok": True}), 37, {"controlled": "received"})

    runtime.provider = ControlledProvider()
    with pytest.raises(ProviderError if failure else AccessError):
        await runtime.decide(case.owner, task)
    assert case.store.query("decisions", case.owner, filters={"task_id": task["id"]}) == []
    receipts = case.store.query("operations", case.owner, filters={"task_id": task["id"]})
    assert len(receipts) == 1 and receipts[0]["name"] == "provider.request"
    assert receipts[0]["status"] == ("failed" if failure else "completed")
    assert receipts[0]["tokens"] == (11 if failure else 37)
    saved = case.store.get("tasks", task["id"], case.owner)
    assert saved["tokens_used"] == (11 if failure else 37) and saved["tokens_reserved"] == 0


@pytest.mark.asyncio
async def test_descendant_tool_rechecks_source_after_intent_before_executor(case, monkeypatch):
    runtime, task, ai = running(case)
    child = runtime.create_task(case.owner, TaskCreate(title="子蜂", goal="只读", grant_id=ai["grant_id"]), parent_id=task["id"])
    grandchild = runtime.create_task(case.owner, TaskCreate(title="孙蜂", goal="只读", grant_id=ai["grant_id"]), parent_id=child["id"])
    runtime._fulfillment_admit(case.owner, grandchild)
    original, dispatched = case.store.create_once, []

    def revoke_after_intent(kind, *args, **kwargs):
        result = original(kind, *args, **kwargs)
        if kind == "operations":
            revoke_source(case)
        return result

    async def executor(*args, **kwargs):
        dispatched.append(True)
        return {"unexpected": True}

    monkeypatch.setattr(case.store, "create_once", revoke_after_intent)
    monkeypatch.setattr(runtime.tools, "_dispatch", executor)
    with pytest.raises(AccessError):
        await runtime.tools.execute(case.owner, grandchild, "files.list", {}, "source-revoked-after-intent")
    assert not dispatched
    operation = case.store.query("operations", case.owner, filters={"task_id": grandchild["id"]})[0]
    assert operation["execution_outcome"] == "not_dispatched"
    with pytest.raises(AccessError):
        runtime._fulfillment_admit(case.owner, grandchild)
