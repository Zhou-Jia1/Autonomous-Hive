"""Actual maintenance state, page progress and identity isolation without model calls."""
import asyncio
import json
from types import SimpleNamespace

import pytest
from test_enterprise_decimal import decimal_case as decimal_fixture
from test_enterprise_decimal import decimal_pg_url as pg_fixture

from hive.auth import Auth, SecretVault
from hive.models import Decision, TaskCreate
from hive.runtime import Runtime

DEPENDENCY_ERROR = "A dependent task requires intervention"
decimal_case = decimal_fixture
decimal_pg_url = pg_fixture


class NoModel:
    def __init__(self):
        self.calls = 0

    async def decide(self, *args, **kwargs):
        self.calls += 1
        raise AssertionError("Maintenance must not invoke any model")


@pytest.fixture
def maintenance_case(decimal_case):
    store, owner, _ = decimal_case
    model = NoModel()
    runtime = Runtime(store, SecretVault(store.data_dir), store.data_dir, model)
    grant = store.create("grants", {"name": "Local maintenance fixture", "tools": ["files.read"],
                                 "domains": [], "revoked": False, "daily_tokens": None}, owner)

    def task(title, actor=None, **state):
        actor = actor or owner
        selected_grant = state.pop("grant_id", grant["id"] if actor == owner else None)
        return runtime.create_task(actor, TaskCreate(title=title, goal=title + " synthetic maintenance outcome",
                                   grant_id=selected_grant), **state)

    yield SimpleNamespace(**locals())
    (store.data_dir / "maintenance-model-calls.json").write_text(json.dumps({"calls": model.calls,
        "store_backend": type(store).__name__}), encoding="utf-8")
    assert model.calls == 0


def blocked_pair(c, mode="children", *, actor=None, child_status="blocked"):
    actor = actor or c.owner
    if mode == "children":
        parent = c.task("Parent waiting for child", actor,
                        status="blocked", error=DEPENDENCY_ERROR, blocked_reason="dependency")
        child = c.task("Child needs human input", actor, parent_id=parent["id"],
                       parent_goal_version=1, status=child_status, blocked_reason="user_input")
    else:
        root = c.task("Independent workflow root", actor)
        child = c.task("Upstream workflow outcome", actor, parent_id=root["id"],
                       workflow_step="upstream", parent_goal_version=1, status=child_status,
                       blocked_reason="user_input")
        parent = c.task("Downstream workflow outcome", actor, parent_id=root["id"],
                        parent_goal_version=1, workflow_step="downstream", depends_on=["upstream"],
                        status="blocked", error=DEPENDENCY_ERROR, blocked_reason="dependency")
    return parent, child


@pytest.mark.parametrize("mode", ["children", "dependencies"])
def test_unchanged_blocked_parent_does_not_change_version_timestamp_or_events(maintenance_case, mode):
    c = maintenance_case
    parent, _ = blocked_pair(c, mode)
    before = c.store.get("tasks", parent["id"], c.owner)
    cursor = c.store.event_cursor(c.owner)
    for _ in range(3):
        c.runtime.maintenance()
    after = c.store.get("tasks", parent["id"], c.owner)
    assert after == before, {"before_version": before["version"], "after_version": after["version"]}
    assert c.store.event_cursor(c.owner) == cursor


@pytest.mark.parametrize("mode", ["children", "dependencies"])
def test_actual_reason_change_child_restart_and_completion_still_advance(maintenance_case, mode):
    c = maintenance_case
    parent, child = blocked_pair(c, mode)
    before = c.store.update("tasks", parent["id"], c.owner, {"blocked_reason": "provider"})
    c.runtime.maintenance()
    normalized = c.store.get("tasks", parent["id"], c.owner)
    assert normalized["version"] == before["version"] + 1
    assert normalized["blocked_reason"] == "dependency"
    c.store.update("tasks", child["id"], c.owner, {"status": "queued", "blocked_reason": None})
    c.runtime.maintenance()
    waiting = c.store.get("tasks", parent["id"], c.owner)
    assert waiting["status"] == "waiting_" + mode
    assert waiting["error"] is None and waiting["blocked_reason"] is None
    c.store.update("tasks", child["id"], c.owner, {"status": "completed"})
    c.runtime.maintenance()
    assert c.store.get("tasks", parent["id"], c.owner)["status"] == "queued"


def test_cancelled_parent_and_revoked_capability_grant_are_not_resumed(maintenance_case):
    c = maintenance_case
    parent, _ = blocked_pair(c, child_status="completed")
    c.runtime.control(c.owner, parent["id"], "cancel")
    cancelled = c.store.get("tasks", parent["id"], c.owner)
    c.store.update("grants", c.grant["id"], c.owner, {"revoked": True})
    capability = c.task("Revoked capability stays blocked", status="blocked", blocked_reason="capability",
                        error="Need files.read", help_request={"required_tools": ["files.read"]})
    for _ in range(2):
        c.runtime.maintenance()
    assert c.store.get("tasks", parent["id"], c.owner) == cancelled
    assert c.store.get("tasks", capability["id"], c.owner)["status"] == "blocked"
    assert c.store.get("grants", c.grant["id"], c.owner)["revoked"] is True


def test_overlapping_dependency_and_capability_selectors_recover_exactly_once(maintenance_case):
    c = maintenance_case
    task = c.task("Capability help whose user summary equals dependency text", status="blocked",
                  error=DEPENDENCY_ERROR, blocked_reason="capability",
                  help_request={"required_tools": ["files.read"], "summary": DEPENDENCY_ERROR})
    c.runtime.maintenance()
    after = c.store.get("tasks", task["id"], c.owner)
    assert after["status"] == "queued"
    assert after["version"] == task["version"] + 1
    assert after["discovered_tools"] == ["files.read"]
    assert len([event for event in c.store.events(c.owner)
                if event["type"] == "task.capability_matched" and event["task_id"] == task["id"]]) == 1


def completed_pending_memory(c, person):
    task = c.task("Verified local fixture before memory distillation", person)
    asyncio.run(c.runtime.apply(person, c.runtime.claim(person, task["id"]), Decision(
        action="complete", summary="Deterministic synthetic fixture, no external facts", output={"fixture": True})))
    parent = c.store.get("tasks", task["id"], person)
    verifier = c.runtime.children(person, parent)[0]
    asyncio.run(c.runtime.apply(person, c.runtime.claim(person, verifier["id"]), Decision(
        action="complete", summary="Independent task checks deterministic fixture",
        output={"passed": True, "issues": []})))
    verdict = c.store.list("artifacts", person, task_id=verifier["id"])[0]
    return c.store.finalize_verified(person, parent["id"], parent["version"], parent["pending_artifact"],
                                     verdict["id"], verdict["output"])


def test_disabled_completed_memory_owner_cannot_abort_other_tenant_maintenance(maintenance_case):
    c = maintenance_case
    person, _ = Auth(c.store).register("pending-member@test.local", "pending memory password", "Pending member",
                                      invite_token=Auth(c.store).invite(c.owner))
    completed = completed_pending_memory(c, person)
    assert completed["status"] == "completed" and completed["memory_pending"] is True
    Auth(c.store).set_member_status(c.owner, person.user_id,
                                   {"enabled": False, "version": 0, "reason": "Normal local suspension"})
    disabled_before = c.store.system_get("tasks", completed["id"], person.tenant_id)
    foreign, _ = Auth(c.store).register("other-maintenance@test.local", "other maintenance password", "Other tenant")
    parent, _ = blocked_pair(c, actor=foreign, child_status="completed")
    c.runtime.maintenance()
    assert c.store.get("tasks", parent["id"], foreign)["status"] == "queued"
    assert c.store.system_get("tasks", completed["id"], person.tenant_id) == disabled_before
    assert c.store.query("memories", filters={"owner_id": person.user_id}, limit=1) == []
    assert next(item for item in Auth(c.store).members(c.owner) if item["user_id"] == person.user_id)["enabled"] is False


@pytest.mark.parametrize("selector", ["dependency", "capability"])
def test_blocked_selector_reaches_actual_task_beyond_first_5000(maintenance_case, selector):
    c = maintenance_case
    retired = c.store.create("grants", {"name": "Actually withdrawn old grant", "tools": ["files.write"],
                                       "domains": [], "revoked": False, "daily_tokens": None}, c.owner)
    retired = c.store.update("grants", retired["id"], c.owner, {"revoked": True})
    if selector == "dependency":
        for index in range(5000):
            # A capability help summary may legally equal this dependency text.
            # Such genuine unresolved tasks match the dependency selector and
            # remain blocked, isolating page progress from child-query density.
            c.task(f"Still unavailable capability {index}", status="blocked", error=DEPENDENCY_ERROR,
                   blocked_reason="capability", help_request={"required_tools": ["files.write"],
                                                              "summary": DEPENDENCY_ERROR}, grant_id=retired["id"])
        target, _ = blocked_pair(c, child_status="completed")
        filters = {"status": "blocked", "error": DEPENDENCY_ERROR}
    else:
        for index in range(5000):
            c.task(f"Unavailable writing capability {index}", status="blocked", blocked_reason="capability",
                   error="Need files.write", help_request={"required_tools": ["files.write"]}, grant_id=retired["id"])
        target = c.task("Available reading capability after 5000", status="blocked", blocked_reason="capability",
                        error="Need files.read", help_request={"required_tools": ["files.read"]})
        filters = {"status": "blocked", "blocked_reason": "capability"}
    first = c.store.query("tasks", filters=filters, limit=5000)
    assert len(first) == 5000 and target["id"] not in {row["id"] for row in first}
    tail = c.store.query("tasks", filters=filters, limit=5000, offset=5000)
    assert len(tail) == 1 and tail[0]["id"] == target["id"]
    grant_before = c.store.get("grants", c.grant["id"], c.owner)
    observed = []
    for tick in range(3):
        c.runtime.maintenance()
        current = c.store.get("tasks", target["id"], c.owner)
        observed.append({"tick": tick + 1, "status": current["status"], "version": current["version"]})
        if current["status"] == "queued":
            break
    (c.store.data_dir / f"page-observations-{selector}.json").write_text(json.dumps({
        "selector": selector, "store_backend": type(c.store).__name__, "first_page_size": len(first),
        "tail_size": len(tail), "target_in_first": False, "target_in_tail": True,
        "model_calls": c.model.calls, "observed": observed}), encoding="utf-8")
    assert current["status"] == "queued", {"selector": selector, "observed": observed}
    assert c.store.get("grants", c.grant["id"], c.owner) == grant_before
    assert c.store.get("grants", retired["id"], c.owner) == retired
    if selector == "capability":
        assert current["discovered_tools"] == ["files.read"]
