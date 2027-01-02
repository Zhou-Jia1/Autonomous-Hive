"""Actual result references, current authorization and durable tool execution."""
import json
import uuid
from concurrent.futures import ThreadPoolExecutor
from threading import Event

import pytest
from test_enterprise_tool_adapter_support import adapter_case as adapter_fixture
from test_enterprise_tool_adapter_support import supplier_context  # noqa: F401
from test_enterprise_tool_adapters import attach, create, submit
from test_supplier_support import decimal_case, decimal_pg_url  # noqa: F401

from hive.enterprise.permissions import AccessPolicy
from hive.enterprise.tool_models import TOOL_NAMES
from hive.enterprise.tool_receipts import EnterpriseReceiptResolver
from hive.store import AccessError

adapter_case = adapter_fixture


@pytest.fixture(autouse=True)
def forbid_models(monkeypatch):
    from hive.provider import ModelProvider

    async def forbidden(*args, **kwargs):
        raise AssertionError("Receipt checks use actual local services, never a model")

    monkeypatch.setattr(ModelProvider, "request", forbidden)


def task(c):
    return c.c.store.get("tasks", c.task["id"], c.user)


def archive(c, result):
    return c.tools.archive(task(c), uuid.uuid4().hex, result)


def test_real_options_projection_excludes_unbound_records_and_original_keys(adapter_case):
    c = adapter_case
    other = c.c.new_supplier()
    receipt = c.run("enterprise.supplier.options", {})
    durable = archive(c, receipt)
    projection = EnterpriseReceiptResolver(c.c.store).resolve(c.user, task(c), receipt)
    assert [row["id"] for row in projection["suppliers"]] == [c.c.supplier["id"]]
    assert other["id"] not in json.dumps(projection)
    assert "finance_profiles" not in projection and "contacts" not in projection
    assert set(projection["operations"]) == set(c.delegation["supplier_operations"])
    assert "enterprise_reference" in durable
    assert "suppliers" not in durable["summary"]


@pytest.mark.asyncio
async def test_actual_tools_execute_archives_only_reference_and_replays_current_projection(adapter_case):
    c = adapter_case
    args = c.registration()
    current = task(c)
    decision = c.c.store.create("decisions", {"status": "recorded", "goal_version": 1,
        "policy_version": 1, "step": 0, "decision": {"action": "tool",
        "tool": "enterprise.supplier.source.create", "arguments": args}}, c.user, task_id=current["id"])
    key = uuid.uuid4().hex
    receipt = await c.tools.execute(c.user, current, "enterprise.supplier.source.create", args,
                                    key, decision_id=decision["id"])
    projection = json.loads(receipt["summary"])
    assert projection["found"] and projection["source"]["version"] == 1
    assert projection["source"]["data"]["legal_name"] == args["request"]["data"]["legal_name"]
    operation = c.c.store.get("operations", receipt["operation_id"], c.user)
    assert operation["status"] == "completed"
    raw = json.loads(c.tools.read_receipt(current, operation["receipt"]))
    assert raw["protocol"] == "enterprise_receipt_v1"
    assert "identity_value" not in json.dumps(operation["receipt"])
    assert args["request"]["data"]["identity_value"] not in json.dumps(raw)
    again = await c.tools.execute(c.user, current, "enterprise.supplier.source.create", args,
                                  key, decision_id=decision["id"])
    assert json.loads(again["summary"])["source"]["id"] == projection["source"]["id"]
    assert len(c.c.store.list("enterprise_tool_intents", c.user)) == 1


@pytest.mark.parametrize("cause", ["grant", "field", "delegation"])
def test_completed_receipt_is_not_current_read_authority(adapter_case, cause):
    c = adapter_case
    _, ref, _, source = create(c)
    current = task(c)
    durable = archive(c, ref)
    resolver = EnterpriseReceiptResolver(c.c.store)
    assert resolver.resolve(c.user, current, ref)["found"]
    if cause == "grant":
        c.c.store.update("grants", c.grant["id"], c.user, {"revoked": True})
    elif cause == "field":
        AccessPolicy(c.c.store).save(c.user, source["object_key"], {
            "version": 0, "actions": {}, "fields": {"supplier_data": {"read": []}}})
    else:
        c.delegation_service.revoke(c.user, c.delegation["id"], c.delegation["version"], "本人撤销")
    denied = resolver.safe_receipt(c.user, current, durable)
    assert denied["protected_access"] == "unavailable"
    assert "identity_value" not in denied["summary"]
    with pytest.raises(AccessError):
        resolver.resolve(c.user, current, ref)


def test_late_successful_projection_is_discarded_after_real_field_withdrawal(adapter_case, monkeypatch):
    c = adapter_case
    _, ref, _, source = create(c)
    current = task(c)
    resolver = EnterpriseReceiptResolver(c.c.store)
    entered, release = Event(), Event()
    original = resolver._project

    def delayed(*args):
        value = original(*args)
        entered.set()
        assert release.wait(20)
        return value

    monkeypatch.setattr(resolver, "_project", delayed)
    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(resolver.resolve, c.user, current, ref)
        assert entered.wait(20)
        try:
            AccessPolicy(c.c.store).save(c.user, source["object_key"], {
                "version": 0, "actions": {}, "fields": {"supplier_data": {"read": []}}})
        finally:
            release.set()
        with pytest.raises(AccessError):
            future.result(timeout=20)


def test_actual_material_text_and_review_progress_are_rehydrated(adapter_case):
    c = adapter_case
    _, _, _, source = create(c)
    _, _, material, source = attach(c, source)
    ref = c.run("enterprise.materials.read", {"material_id": material["outcome"]["result_id"], "view": "text"})
    resolver = EnterpriseReceiptResolver(c.c.store)
    value = resolver.resolve(c.user, task(c), ref)
    assert value["text_available"] and "actual immutable" in value["content"]
    _, review_ref, _, _ = submit(c, source)
    value = resolver.resolve(c.user, task(c), review_ref)
    assert value["found"] and value["status"] == "waiting_review"
    assert value["process_status"] == "waiting_approval"
    assert "supplier_data" not in json.dumps(value) and "execution_origin" not in value


def test_unknown_uncommitted_material_intent_is_not_called_not_dispatched(adapter_case, monkeypatch):
    c = adapter_case
    _, _, _, source = create(c)

    def timed_out(*args, **kwargs):
        raise TimeoutError("controlled before formal upload")

    with monkeypatch.context() as change:
        change.setattr(c.adapter.record_materials, "upload", timed_out)
        with pytest.raises(TimeoutError):
            attach(c, source, name="attach-uncertain")
    ref = c.run("enterprise.materials.status", {"source_id": source["id"], "intent_id": "attach-uncertain"})
    assert ref["status"] == "unknown"
    value = EnterpriseReceiptResolver(c.c.store).resolve(c.user, task(c), ref)
    assert value["found"] is False and value["status"] == "unknown"


def test_discovery_mounts_fifteen_closed_schemas_only_under_explicit_binding(adapter_case):
    c = adapter_case
    available = {row["name"] for row in c.tools.available(c.user, task(c))}
    assert set(TOOL_NAMES) <= available
    other = c.c.store.create("tasks", {"title": "无业务委托", "goal": "普通私有任务",
        "mode": "hybrid", "status": "running", "grant_id": c.grant["id"], "lease_epoch": 1}, c.user)
    assert not set(TOOL_NAMES) & {row["name"] for row in c.tools.available(c.user, other)}
