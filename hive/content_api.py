"""Authenticated materials, document knowledge, delivery and task-template APIs."""

import asyncio
from typing import Annotated

from fastapi import Depends, File, Form, Query, UploadFile
from fastapi.responses import FileResponse, StreamingResponse
from pydantic import Field

from hive.models import Contract, Scope, TaskTemplateCreate
from hive.templates import Templates


class SearchKnowledge(Contract):
    query: str = Field(min_length=1, max_length=2000)
    limit: int = Field(default=6, ge=1, le=10)
    source_ids: list[str] | None = Field(default=None, max_length=200)


class TemplateParameters(Contract):
    parameters: dict = Field(default_factory=dict)
    settings: dict = Field(default_factory=dict)
    expected_version: int | None = Field(default=None, ge=1)


def install_content_routes(app, store, runtime, principal):
    materials, knowledge = runtime.tools.materials, runtime.tools.knowledge
    templates = Templates(store, runtime)

    @app.get("/api/tasks/{task_id}/materials")
    def task_materials(task_id: str, user=Depends(principal)):
        task = store.get("tasks", task_id, user)
        return materials.list(user, task)

    @app.post("/api/tasks/{task_id}/materials")
    async def upload_material(task_id: str, file: Annotated[UploadFile, File()], user=Depends(principal)):
        try:
            return await asyncio.to_thread(materials.upload, user, task_id, file.filename, file.file)
        finally:
            await file.close()

    @app.get("/api/materials/{material_id}/download")
    def download_material(material_id: str, user=Depends(principal)):
        material, path = materials.path(user, material_id)
        return FileResponse(path, filename=material["name"])

    @app.get("/api/tasks/{task_id}/workspace")
    def workspace(task_id: str, include_inputs: bool = False, universe: bool = True, user=Depends(principal)):
        return materials.workspace(user, task_id, include_inputs, universe)

    @app.get("/api/tasks/{task_id}/preview")
    def preview_file(
        task_id: str,
        path: str,
        offset: int = Query(0, ge=0),
        page: int = Query(1, ge=1),
        user=Depends(principal),
    ):
        return materials.preview(user, task_id, path, offset, page)

    @app.get("/api/tasks/{task_id}/deliverables.zip")
    async def bundle(task_id: str, universe: bool = True, user=Depends(principal)):
        path = await asyncio.to_thread(materials.bundle, user, task_id, universe)

        async def content():
            try:
                with path.open("rb") as stream:
                    while data := await asyncio.to_thread(stream.read, 65536):
                        yield data
            finally:
                path.unlink(missing_ok=True)

        return StreamingResponse(
            content(),
            media_type="application/zip",
            headers={"Content-Disposition": 'attachment; filename="hive-deliverables.zip"'},
        )

    @app.get("/api/knowledge/sources")
    def sources(user=Depends(principal)):
        return knowledge.list(user)

    @app.post("/api/knowledge/sources")
    async def upload_source(
        file: Annotated[UploadFile, File()],
        scope: Annotated[Scope, Form()] = "private",
        user=Depends(principal),
    ):
        try:
            return await asyncio.to_thread(knowledge.upload, user, file.filename, file.file, scope)
        finally:
            await file.close()

    @app.post("/api/knowledge/search")
    def search_knowledge(body: SearchKnowledge, user=Depends(principal)):
        return {"matches": knowledge.search(user, body.query, body.limit, source_ids=body.source_ids)}

    @app.get("/api/knowledge/chunks/{chunk_id}")
    def read_knowledge(chunk_id: str, user=Depends(principal)):
        return knowledge.read(user, chunk_id)

    @app.get("/api/knowledge/citations/{source_id}/{ordinal}")
    def citation(source_id: str, ordinal: int, user=Depends(principal)):
        store.get("knowledge_sources", source_id, user)
        with store._connect() as connection:
            row = connection.execute(
                "SELECT id FROM knowledge_chunks WHERE source_id=? AND ordinal=? AND tenant_id=?",
                (source_id, ordinal - 1, user.tenant_id),
            ).fetchone()
        if row is None:
            raise ValueError("Knowledge citation does not exist")
        return knowledge.read(user, row["id"])

    @app.get("/api/knowledge/sources/{source_id}/download")
    def download_source(source_id: str, user=Depends(principal)):
        source = store.get("knowledge_sources", source_id, user)
        return FileResponse(knowledge.path(source), filename=source["name"])

    @app.post("/api/knowledge/sources/{source_id}/retry")
    def retry_source(source_id: str, user=Depends(principal)):
        return knowledge.retry(user, source_id)

    @app.patch("/api/knowledge/sources/{source_id}")
    def source_settings(source_id: str, body: dict, user=Depends(principal)):
        if set(body) != {"scope"} or body["scope"] not in {"private", "team"}:
            raise ValueError("Source settings support scope: private or team")
        source = store.get("knowledge_sources", source_id, user)
        if source["status"] == "processing":
            raise ValueError("Wait for ingestion to finish before changing sharing")
        return store.update("knowledge_sources", source_id, user, body)

    @app.delete("/api/knowledge/sources/{source_id}")
    def delete_source(source_id: str, user=Depends(principal)):
        return knowledge.delete(user, source_id)

    @app.get("/api/templates")
    def list_templates(user=Depends(principal)):
        return store.query("task_templates", user, limit=5000, order_by=[("created_at", "desc")])

    @app.post("/api/templates")
    def create_template(body: TaskTemplateCreate, user=Depends(principal)):
        return store.create("task_templates", body.model_dump(exclude={"scope"}), user, scope=body.scope)

    @app.patch("/api/templates/{template_id}")
    def edit_template(
        template_id: str, body: TaskTemplateCreate, version: int | None = None, user=Depends(principal)
    ):
        return store.update("task_templates", template_id, user, body.model_dump(), expected_version=version)

    @app.delete("/api/templates/{template_id}")
    def delete_template(template_id: str, user=Depends(principal)):
        store.delete("task_templates", template_id, user)
        return {"deleted": True}

    @app.post("/api/templates/{template_id}/preview")
    def preview_template(template_id: str, body: TemplateParameters, user=Depends(principal)):
        return templates.preview(user, template_id, body.parameters)

    @app.post("/api/templates/{template_id}/launch")
    def launch_template(template_id: str, body: TemplateParameters, user=Depends(principal)):
        return templates.launch(user, template_id, body.parameters, body.settings, body.expected_version)

    @app.post("/api/tasks/{task_id}/template")
    def save_template(task_id: str, body: dict, user=Depends(principal)):
        return templates.from_task(user, task_id, body.get("name"))
