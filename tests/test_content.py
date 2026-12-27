import hashlib
import io
import json
import time
import zipfile

import pytest
from fastapi.testclient import TestClient

from hive.api import create_app
from hive.auth import Auth
from hive.materials import filename
from hive.models import Decision, TaskCreate, TaskTemplateCreate
from hive.provider import ModelResult
from hive.runtime import Runtime
from hive.store import AccessError
from hive.templates import Templates


def setup(environment):
    store, user, vault, grant, provider = environment
    runtime = Runtime(store, vault, store.data_dir)
    task = runtime.create_task(
        user,
        TaskCreate(
            title="Inputs",
            goal="Analyze supplied materials",
            grant_id=grant["id"],
            provider_id=provider["id"],
            start_paused=True,
        ),
    )
    return store, user, runtime, task


@pytest.mark.asyncio
async def test_materials_are_immutable_shared_with_children_and_universe_scoped(environment):
    _store, user, runtime, task = setup(environment)
    material = runtime.tools.materials.upload(
        user, task["id"], "source.csv", io.BytesIO(b"name,value\nA,7\n")
    )
    assert task["status"] == "paused"
    runtime.control(user, task["id"], "resume")
    claimed = runtime.claim(user, task["id"])
    runtime.spawn_children(user, claimed, [{"goal": "Analyze the source"}])
    child = runtime.children(user, task)[0]
    receipt = await runtime.tools.execute(user, child, "materials.copy", {"id": material["id"]}, "copy-input")
    copied = json.loads(runtime.tools.read_receipt(child, receipt))
    assert copied["sha256"] == hashlib.sha256(b"name,value\nA,7\n").hexdigest()
    runtime.tools.scoped_path(child, copied["path"]).write_text("Changed copy")
    _, original = runtime.tools.materials.path(user, material["id"])
    assert original.read_bytes() == b"name,value\nA,7\n"
    other = runtime.create_task(
        user, TaskCreate(title="Other", goal="Other context", grant_id=task["grant_id"])
    )
    with pytest.raises(AccessError, match="universe"):
        runtime.tools.materials.copy(user, other, material["id"])
    assert runtime.context(user, child)["materials"][0]["id"] == material["id"]
    runtime.tools.scoped_path(child, "result.txt").write_text("Child delivery")
    assert runtime.tools.materials.workspace(user, task["id"], universe=False)["files"] == []
    child_files = runtime.tools.materials.workspace(user, child["id"], universe=False)["files"]
    assert len(child_files) == 1 and child_files[0]["task_id"] == child["id"]
    assert runtime.tools.materials.workspace(user, task["id"])["files"] == child_files


def test_knowledge_ingestion_search_citations_and_scope_changes(environment):
    store, user, runtime, _task = setup(environment)
    knowledge = runtime.tools.knowledge
    source = knowledge.upload(
        user, "经营指标.md", io.BytesIO("营业收入增长百分之十五。\n现金流改善。".encode())
    )
    assert source["status"] == "queued"
    assert knowledge.process_one("test-indexer")
    ready = store.get("knowledge_sources", source["id"], user)
    assert ready["status"] == "ready" and ready["chunk_count"] == 1
    matches = knowledge.search(user, "营业收入")
    assert matches[0]["source_id"] == source["id"] and "百分之十五" in matches[0]["text"]
    assert matches[0]["citation"].endswith("#1")
    invite = Auth(store).invite(user)
    colleague, _ = Auth(store).register(
        "colleague@example.com", "a long test password", "Colleague", invite_token=invite
    )
    assert not knowledge.search(colleague, "营业收入")
    store.update("knowledge_sources", source["id"], user, {"scope": "team"})
    assert knowledge.search(colleague, "营业收入")
    store.update("knowledge_sources", source["id"], user, {"scope": "private"})
    with pytest.raises(AccessError):
        knowledge.read(colleague, matches[0]["id"])
    knowledge.delete(user, source["id"])
    assert knowledge.search(user, "营业收入") == []


def test_expired_ingestion_is_reclaimed_and_selected_sources_cannot_be_widened(environment):
    store, user, runtime, task = setup(environment)
    source = runtime.tools.knowledge.upload(
        user, "reference.txt", io.BytesIO(b"A durable source with distinctive evidence.")
    )
    store.update(
        "knowledge_sources",
        source["id"],
        user,
        {"status": "processing", "lease_until": time.time() - 5, "ingestion_owner": "dead-worker"},
    )
    assert runtime.tools.knowledge.process_one("replacement")
    assert runtime.tools.knowledge.search(user, "distinctive")
    store.update("tasks", task["id"], user, {"knowledge_source_ids": []})
    runtime.control(user, task["id"], "resume")
    runtime.spawn_children(user, runtime.claim(user, task["id"]), [{"goal": "A subtask"}])
    child = runtime.children(user, task)[0]
    assert runtime.tools.knowledge.search(user, "distinctive", task=child) == []
    assert not runtime.tools.knowledge.search(
        user, "distinctive", task={**child, "knowledge_source_ids": [source["id"]]}
    )


@pytest.mark.parametrize("extension", ["pdf", "docx", "xlsx"])
def test_real_document_formats_are_ingested(environment, extension):
    store, user, runtime, task = setup(environment)
    from hive.toolkits.local import LocalTools

    local = LocalTools(runtime.tools, task)
    if extension == "xlsx":
        local.execute(
            "table.write", {"path": "source.xlsx", "columns": ["metric", "value"], "rows": [["revenue", 42]]}
        )
    else:
        local.execute(
            "document.create",
            {
                "path": f"source.{extension}",
                "title": "财务资料",
                "sections": [{"text": "Revenue growth improved. 收入改善。"}],
            },
        )
    with runtime.tools.scoped_path(task, f"source.{extension}").open("rb") as stream:
        source = runtime.tools.knowledge.upload(user, f"source.{extension}", stream)
    runtime.tools.knowledge.process_one("document-indexer")
    assert store.get("knowledge_sources", source["id"], user)["status"] == "ready"
    assert runtime.tools.knowledge.search(user, "revenue")


def test_templates_validate_parameters_capture_versions_and_keep_runtime_choices_separate(environment):
    store, user, runtime, task = setup(environment)
    body = TaskTemplateCreate(
        name="Reusable analysis",
        prompt="Analyze {{ subject }} with depth {{ depth }}",
        input_schema={
            "type": "object",
            "properties": {"subject": {"type": "string"}, "depth": {"type": "integer", "default": 2}},
            "required": ["subject"],
            "additionalProperties": False,
        },
        acceptance=["Include sources for {{ subject }}"],
    )
    template = store.create("task_templates", body.model_dump(exclude={"scope"}), user)
    templates = Templates(store, runtime)
    preview = templates.preview(user, template["id"], {"subject": "Revenue"})
    assert preview["draft"]["goal"] == "Analyze Revenue with depth 2"
    result = templates.launch(
        user, template["id"], {"subject": "Revenue"}, {"grant_id": task["grant_id"], "start_paused": True}
    )
    assert result["status"] == "paused" and result["token_budget"] is None
    store.update("task_templates", template["id"], user, {"prompt": "Changed template"})
    assert result["template_source"]["version"] == 1 and result["goal"] == "Analyze Revenue with depth 2"
    assert templates.from_task(user, result["id"], "Saved task")["scope"] == "private"


def test_content_api_upload_preview_bundle_and_tenant_isolation(tmp_path):
    app = create_app(tmp_path, run_workers=False)
    with TestClient(app) as client:
        client.post("/api/auth/register", json={"email": "owner@example.com", "password": "a long password"})
        task = client.post(
            "/api/tasks", json={"title": "Files", "goal": "Read inputs", "start_paused": True}
        ).json()
        uploaded = client.post(
            f"/api/tasks/{task['id']}/materials", files={"file": ("source.txt", b"Material content")}
        )
        assert uploaded.status_code == 200
        assert client.get(f"/api/materials/{uploaded.json()['id']}/download").content == b"Material content"
        app.state.runtime.tools.scoped_path(task, "report.txt").write_text("Delivery text")
        assert (
            client.get(f"/api/tasks/{task['id']}/preview", params={"path": "report.txt"}).json()["text"]
            == "Delivery text"
        )
        zipped = client.get(f"/api/tasks/{task['id']}/deliverables.zip")
        with zipfile.ZipFile(io.BytesIO(zipped.content)) as archive:
            assert archive.read(f"{task['id'][:12]}/report.txt") == b"Delivery text"
        source = client.post(
            "/api/knowledge/sources", files={"file": ("knowledge.txt", b"Indexed source evidence")}
        ).json()
        app.state.runtime.tools.knowledge.process_one("api-test")
        match = client.post("/api/knowledge/search", json={"query": "evidence"}).json()["matches"][0]
        assert client.get(f"/api/knowledge/citations/{source['id']}/1").json()["id"] == match["id"]
        client.post(
            "/api/auth/register", json={"email": "outsider@example.com", "password": "a long password"}
        )
        assert client.get(f"/api/materials/{uploaded.json()['id']}/download").status_code == 404
        assert client.get(f"/api/tasks/{task['id']}/workspace").status_code == 404
        assert client.get(f"/api/knowledge/chunks/{match['id']}").status_code in {403, 404}
        assert client.get("/api/knowledge/sources").json() == []


def test_delivery_rejects_nonportable_or_traversing_names(environment, monkeypatch):
    _store, user, runtime, task = setup(environment)
    for name in ["../source.txt", "..\\source.txt", "CON.txt", "report. ", "report:stream", 'a"b.txt']:
        with pytest.raises(ValueError, match="filename"):
            filename(name)
    assert filename("经营指标.xlsx") == "经营指标.xlsx"
    monkeypatch.setattr(
        runtime.tools.materials,
        "workspace",
        lambda *_, **__: {"files": [{"path": "..\\escape.txt", "bytes": 1}], "truncated": False},
    )
    with pytest.raises(ValueError, match="filename"):
        runtime.tools.materials.bundle(user, task["id"])


def test_template_api_rejects_invalid_parameters_and_stale_versions(tmp_path):
    app = create_app(tmp_path, run_workers=False)
    with TestClient(app) as client:
        client.post("/api/auth/register", json={"email": "owner@example.com", "password": "a long password"})
        definition = {
            "name": "Parameterized task",
            "prompt": "Analyze {{subject}}",
            "input_schema": {
                "type": "object",
                "properties": {"subject": {"type": "string"}},
                "required": ["subject"],
                "additionalProperties": False,
            },
        }
        template = client.post("/api/templates", json=definition).json()
        assert client.post(f"/api/templates/{template['id']}/preview", json={}).status_code == 422
        assert (
            client.post(
                f"/api/templates/{template['id']}/preview", json={"parameters": {"subject": 7}}
            ).status_code
            == 422
        )
        client.patch(f"/api/templates/{template['id']}", json={**definition, "description": "Revised"})
        stale = client.post(
            f"/api/templates/{template['id']}/launch",
            json={"parameters": {"subject": "Revenue"}, "expected_version": template["version"]},
        )
        assert stale.status_code == 409
        assert client.get("/api/tasks").json() == []


def test_shared_tasks_require_shared_knowledge_sources(environment):
    store, user, runtime, _task = setup(environment)
    source = runtime.tools.knowledge.upload(user, "private.txt", io.BytesIO(b"Private information"))
    body = TaskCreate(
        title="Shared", goal="Review sources", scope="team", knowledge_source_ids=[source["id"]]
    )
    with pytest.raises(AccessError, match="shared knowledge"):
        runtime.create_task(user, body)
    store.update("knowledge_sources", source["id"], user, {"scope": "team"})
    assert runtime.create_task(user, body)["scope"] == "team"


@pytest.mark.asyncio
async def test_worker_delivers_report_using_uploaded_material_and_cited_knowledge(environment):
    store, user, runtime, task = setup(environment)
    material = runtime.tools.materials.upload(user, task["id"], "input.csv", io.BytesIO(b"revenue\n115\n"))
    source = runtime.tools.knowledge.upload(
        user, "reference.txt", io.BytesIO(b"Revenue increased 15 percent")
    )
    runtime.tools.knowledge.process_one("integration-indexer")
    store.update("tasks", task["id"], user, {"knowledge_source_ids": [source["id"]]})
    citation = f"knowledge:{source['id']}#1"
    decisions = [
        {"action": "tool", "tool": "materials.copy", "arguments": {"id": material["id"]}},
        {"action": "tool", "tool": "knowledge.search", "arguments": {"query": "revenue"}},
        {
            "action": "tool",
            "tool": "document.create",
            "arguments": {
                "path": "report.docx",
                "title": "Revenue report",
                "sections": [{"heading": "Source", "text": f"Revenue increased 15 percent. {citation}"}],
            },
        },
        {"action": "complete", "output": {"report": "report.docx", "source": citation}},
        {"action": "complete", "output": {"passed": True, "issues": []}},
    ]

    class ControlledProvider:
        async def decide(self, configuration, api_key, system, context):
            item = decisions.pop(0)
            if item.get("tool") == "materials.copy":
                assert context["materials"][0]["id"] == material["id"]
            if item["action"] == "complete":
                item["evidence"] = [
                    operation["id"] for operation in store.list("operations", user, task_id=task["id"])
                ]
            decision = Decision.model_validate({"summary": "Controlled integration test", **item})
            return ModelResult(decision, 100, {"test_fixture": True})

    runtime.provider = ControlledProvider()
    runtime.control(user, task["id"], "resume")
    for _ in range(4):
        await runtime.execute_turn(user, runtime.claim(user, task["id"]))
        current = store.get("tasks", task["id"], user)
        assert not current.get("faults"), current.get("error")
    verifier = runtime.children(user, task)[0]
    await runtime.execute_turn(user, runtime.claim(user, verifier["id"]))
    runtime.maintenance()
    assert store.get("tasks", task["id"], user)["status"] == "completed"
    artifact = store.list("artifacts", user, task_id=task["id"])[0]
    assert artifact["status"] == "verified" and artifact["output"]["source"] == citation
    assert len(artifact["evidence"]) == 3
    files = runtime.tools.materials.workspace(user, task["id"])["files"]
    assert [file["path"] for file in files] == ["report.docx"]
    assert "Revenue increased" in runtime.tools.materials.preview(user, task["id"], "report.docx")["text"]
