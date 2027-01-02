"""Authenticated native security workbench endpoints."""

from __future__ import annotations

import asyncio
import os
from pathlib import Path
from typing import Annotated

from fastapi import APIRouter, Body, File, Form, HTTPException, Query, Request, UploadFile
from fastapi.responses import FileResponse, RedirectResponse, Response

from hive.assistant.feature_api import _call, _key
from hive.platform_v1.api import PlatformRoute

from .project_drafts import ProjectDrafts
from .review_summary import ProjectReviewSummary, review_summary

BodyObject = Annotated[dict, Body()]
PREFIX = "/api/platform/v1/security"


def install_security_routes(app, runtime, principal):
    from .service import SecurityService

    service = SecurityService(runtime)
    runtime.security_workbench = app.state.security_workbench = service
    runtime.store._security_service = service
    router = APIRouter(prefix=PREFIX, route_class=PlatformRoute, tags=["安全蜂巢工作区"])
    drafts = ProjectDrafts(service)

    @router.get("/project-drafts")
    def project_drafts(request: Request):
        return {"items": _call(drafts.list, principal(request))}

    @router.post("/project-drafts", status_code=201)
    def save_project_draft(request: Request, body: BodyObject):
        return _call(drafts.save, principal(request), body, _key(request))

    @router.patch("/project-drafts/{identifier}")
    def update_project_draft(identifier: str, request: Request, body: BodyObject):
        return _call(drafts.save, principal(request), body, _key(request), identifier)

    @router.post("/sources", status_code=201)
    async def source_upload(
        request: Request, file: Annotated[UploadFile, File()], grant_id: Annotated[str, Form()]
    ):
        from hive.coding.sources import MAX_UPLOAD

        from .sources import upload_source

        actor = principal(request)
        content = await file.read(MAX_UPLOAD + 1)
        if len(content) > MAX_UPLOAD:
            raise HTTPException(413, "源码 ZIP 最大为 50 MB。")
        row = await asyncio.to_thread(
            _call,
            upload_source,
            service,
            actor,
            content,
            file.filename or "source.zip",
            grant_id,
            _key(request),
        )
        return {
            key: row.get(key) for key in ("id", "name", "status", "sha256", "files", "bytes", "created_at")
        }

    @router.get("/workspace")
    def workspace(request: Request):
        actor = principal(request)
        from .executor import Executor

        executor = Executor(service)
        health = executor.health(actor) if hasattr(executor, "health") else {"checks": []}
        return {
            "projects": _call(service.list_projects, actor),
            "providers": [
                {key: row.get(key) for key in ("id", "name", "model", "enabled")}
                for row in service.store.query("providers", actor, limit=1000)
            ],
            "grants": [
                {key: row.get(key) for key in ("id", "name", "tools", "domains", "revoked", "expires_at")}
                for row in service.store.query("grants", actor, limit=1000)
            ],
            "capabilities": health,
        }

    @router.get("/projects")
    def projects(request: Request):
        return {"items": _call(service.list_projects, principal(request))}

    @router.post("/projects", status_code=201)
    def create_project(request: Request, body: BodyObject):
        return _call(service.create_project, principal(request), body, _key(request))

    @router.get("/projects/{identifier}")
    def project(identifier: str, request: Request):
        return _call(service.project, principal(request), identifier)

    @router.patch("/projects/{identifier}")
    def update_project(identifier: str, request: Request, body: BodyObject):
        return _call(service.update_project, principal(request), identifier, body, _key(request))

    @router.get("/projects/{identifier}/workspace")
    def project_workspace(identifier: str, request: Request):
        return _call(service.workspace, principal(request), identifier)

    @router.get("/projects/{identifier}/assets")
    def assets(identifier: str, request: Request):
        return {"items": _call(service.list_assets, principal(request), identifier)}

    @router.post("/projects/{identifier}/assets", status_code=201)
    def add_asset(identifier: str, request: Request, body: BodyObject):
        return _call(service.add_asset, principal(request), identifier, body, _key(request))

    @router.post("/projects/{identifier}/runs", status_code=202)
    def create_run(identifier: str, request: Request, body: BodyObject):
        return _call(service.create_run, principal(request), identifier, body, _key(request))

    @router.get("/runs/{identifier}")
    def run(identifier: str, request: Request):
        return _call(service.get_run, principal(request), identifier)

    @router.post("/runs/{identifier}/stop")
    def stop_run(identifier: str, request: Request, body: BodyObject):
        return _call(service.stop_run, principal(request), identifier, body, _key(request))

    @router.post("/runs/{identifier}/resume")
    def resume_run(identifier: str, request: Request, body: BodyObject):
        return _call(service.resume_run, principal(request), identifier, body, _key(request))

    @router.post("/runs/{identifier}/retest", status_code=202)
    def retest_run(identifier: str, request: Request, body: BodyObject):
        return _call(service.retest_run, principal(request), identifier, body, _key(request))

    @router.get("/projects/{identifier}/coverage")
    def coverage(identifier: str, request: Request):
        return _call(service.coverage, principal(request), identifier)

    @router.get("/projects/{identifier}/review-summary", response_model=ProjectReviewSummary)
    def project_review_summary(identifier: str, request: Request):
        return _call(review_summary, service, principal(request), identifier)

    @router.get("/projects/{identifier}/events")
    def events(identifier: str, request: Request, after: int = Query(0, ge=0)):
        return _call(service.events, principal(request), identifier, after=after)

    @router.get("/projects/{identifier}/findings")
    def findings(identifier: str, request: Request):
        return {"items": _call(service.workspace, principal(request), identifier)["findings"]}

    @router.post("/projects/{identifier}/findings", status_code=201)
    def create_finding(identifier: str, request: Request, body: BodyObject):
        return _call(service.create_finding, principal(request), identifier, body, _key(request))

    @router.get("/findings/{identifier}")
    def finding(identifier: str, request: Request):
        return _call(service.get_finding, principal(request), identifier)

    @router.patch("/findings/{identifier}")
    def update_finding(identifier: str, request: Request, body: BodyObject):
        return _call(service.update_finding, principal(request), identifier, body, _key(request))

    @router.get("/evidence/{identifier}")
    def evidence(identifier: str, request: Request):
        return _call(service.get_evidence, principal(request), identifier)

    @router.get("/evidence/{identifier}/content")
    def evidence_content(identifier: str, request: Request):
        return Response(
            _call(service.evidence_content, principal(request), identifier),
            media_type="application/json",
            headers={
                "Cache-Control": "private, no-store",
                "X-Content-Type-Options": "nosniff",
                "Content-Disposition": 'attachment; filename="security-evidence.json"',
            },
        )

    @router.post("/projects/{identifier}/traffic/import", status_code=201)
    async def import_traffic(identifier: str, request: Request, body: BodyObject):
        actor, key = principal(request), _key(request)
        return await asyncio.to_thread(_call, service.import_traffic, actor, identifier, body, key)

    @router.post("/projects/{identifier}/reports", status_code=201)
    def create_report(identifier: str, request: Request, body: BodyObject):
        return _call(service.create_report, principal(request), identifier, body, _key(request))

    @router.get("/reports/{identifier}/content")
    def report_content(identifier: str, request: Request):
        return Response(
            _call(service.report_content, principal(request), identifier),
            media_type="application/json",
            headers={
                "Cache-Control": "private, no-store",
                "X-Content-Type-Options": "nosniff",
                "Content-Disposition": 'attachment; filename="security-report.json"',
            },
        )

    app.include_router(router)

    from .commercial_api import install_commercial_routes

    install_commercial_routes(app, service, principal)

    @app.get("/security", include_in_schema=False)
    def security_redirect():
        return RedirectResponse("/security/")

    @app.get("/security/", include_in_schema=False)
    def security_page():
        root = Path(os.environ.get("HIVE_WEB_DIR", Path(__file__).resolve().parents[2] / "web/dist"))
        path = root / "security.html"
        if not path.is_file():
            raise HTTPException(503, "请先构建安全蜂巢工作区前端。")
        return FileResponse(path, headers={"Cache-Control": "no-store"})

    return service
