import json

import pytest

from hive.capability_catalog import catalogue_response
from hive.models import TaskCreate
from hive.runtime import Runtime
from hive.tools import ToolError


@pytest.mark.asyncio
async def test_large_catalogue_is_discovered_on_demand_and_revocation_removes_mounted_tools(environment):
    store, user, vault, grant, _ = environment
    runtime = Runtime(store, vault, store.data_dir)
    for index in range(45):
        store.create(
            "capabilities",
            {
                "name": f"custom.operation{index}",
                "description": "Measure ultraviolet telemetry"
                if index == 44
                else f"Business operation {index}",
                "input_schema": {"type": "object"},
                "output_schema": {"type": "object"},
                "executor_kind": "http",
                "configuration": {"url": "https://example.com/api"},
                "status": "active",
            },
            user,
        )
    task = runtime.create_task(
        user, TaskCreate(title="Discover", goal="A generic goal", grant_id=grant["id"])
    )
    assert len(runtime.tools.catalogue(user, task)) < len(runtime.tools.available(user, task))
    receipt = await runtime.tools.execute(
        user, task, "capabilities.search", {"query": "ultraviolet", "limit": 1}, "discover"
    )
    assert json.loads(runtime.tools.read_receipt(task, receipt))["mounted"] == ["custom.operation44"]
    current = store.get("tasks", task["id"], user)
    assert "custom.operation44" in {tool["name"] for tool in runtime.tools.catalogue(user, current)}
    store.update("grants", grant["id"], user, {"tools": ["capabilities.search"]})
    assert "custom.operation44" not in {tool["name"] for tool in runtime.tools.catalogue(user, current)}


def test_catalogue_reports_real_dependencies_and_unifies_sources(environment, monkeypatch):
    store, user, vault, _grant, _ = environment
    runtime = Runtime(store, vault, store.data_dir)
    monkeypatch.setattr("hive.capability_catalog.shutil.which", lambda name: None)
    catalog = catalogue_response(runtime.tools, user)
    assert len(catalog["items"]) >= 27
    python = next(item for item in catalog["items"] if item["name"] == "python.run")
    assert python["availability"] == "dependency_missing" and not python["available"]
    assert next(item for item in catalog["items"] if item["name"] == "table.write")["available"]


@pytest.mark.asyncio
async def test_edit_during_evaluation_cannot_publish_stale_capability(environment, monkeypatch):
    store, user, vault, grant, _ = environment
    runtime = Runtime(store, vault, store.data_dir)
    task = runtime.create_task(
        user, TaskCreate(title="Validate", goal="Evaluate candidate", grant_id=grant["id"])
    )
    candidate = store.create(
        "capabilities",
        {
            "name": "custom.changing",
            "description": "Change during evaluation",
            "executor_kind": "python",
            "input_schema": {"type": "object"},
            "output_schema": {"type": "object"},
            "configuration": {"code": "original"},
            "test_cases": [{"input": {}, "expected": {"ok": True}}],
            "status": "candidate",
        },
        user,
    )

    async def changing(*args):
        store.update("capabilities", candidate["id"], user, {"configuration": {"code": "changed"}})
        return {"ok": True}

    monkeypatch.setattr(runtime.tools, "run_python", changing)
    with pytest.raises(ToolError, match="changed during evaluation"):
        await runtime.tools.evaluate(user, candidate["id"], task)
    assert store.get("capabilities", candidate["id"], user)["status"] == "candidate"
