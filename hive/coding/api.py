"""Coding API with existing HttpOnly/Bearer sessions and per-job relay tokens."""
from typing import Annotated

from fastapi import APIRouter, File, Form, HTTPException, Query, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse

from hive.http_boundary import PlatformRoute
from hive.provider import ProviderError
from hive.store import AccessError, ConflictError

from .models import CodingCancel, CodingResume, CodingRunCreate
from .service import RUNS, SOURCES
from .sources import MAX_UPLOAD


def install_coding_routes(app, runtime, principal):
    service = runtime.tools.coding
    router = APIRouter(prefix="/api/coding", route_class=PlatformRoute, tags=["Parallel coding"])

    @router.get("/status")
    def status(request: Request):
        principal(request)
        return service.health()

    @router.get("/repositories")
    def repositories(request: Request, limit: int = Query(50, ge=1, le=200), offset: int = Query(0, ge=0)):
        user = principal(request)
        rows = service.store.query(SOURCES, user, limit=limit, offset=offset, order_by=[("created_at", "desc")])
        return {"items": [{key: row.get(key) for key in ("id", "name", "status", "sha256", "files", "bytes", "created_at")}
                          for row in rows if row["owner_id"] == user.user_id],
                "next_offset": offset + len(rows) if len(rows) == limit else None}

    @router.post("/repositories", status_code=201)
    async def upload(request: Request, file: Annotated[UploadFile, File()], grant_id: Annotated[str, Form()]):
        user = principal(request)
        content = await file.read(MAX_UPLOAD + 1)
        if len(content) > MAX_UPLOAD:
            raise HTTPException(413, "Source ZIP files must be 50 MB or smaller.")
        from starlette.concurrency import run_in_threadpool
        row = await run_in_threadpool(service.upload, user, content, file.filename or "source.zip", grant_id)
        return {key: row.get(key) for key in ("id", "name", "status", "sha256", "files", "bytes", "created_at")}

    @router.get("/runs")
    def runs(request: Request, limit: int = Query(50, ge=1, le=200), offset: int = Query(0, ge=0)):
        return service.list(principal(request), limit=limit, offset=offset)

    @router.post("/runs", status_code=202)
    def create(request: Request, body: CodingRunCreate):
        return service.create(principal(request), body, request.headers.get("idempotency-key"))

    @router.get("/runs/{identifier}")
    def get(identifier: str, request: Request):
        return service.get(principal(request), identifier)

    @router.post("/runs/{identifier}/cancel")
    def cancel(identifier: str, request: Request, body: CodingCancel):
        return service.cancel(principal(request), identifier, body.reason)

    @router.post("/runs/{identifier}/resume")
    def resume(identifier: str, request: Request, body: CodingResume):
        return service.resume(principal(request), identifier, body.reason)

    @router.get("/runs/{identifier}/events")
    def events(identifier: str, request: Request, after: int = Query(0, ge=0), limit: int = Query(100, ge=1, le=200)):
        return service.events(principal(request), identifier, after=after, limit=limit)

    @router.get("/runs/{identifier}/files/{name}")
    def download(identifier: str, name: str, request: Request):
        user = principal(request)
        run = service._owned(user, RUNS, identifier)
        service.admit(user, run)
        if name not in {"candidate.zip", "changes.patch", "plan.json"}:
            raise HTTPException(404)
        file = service.result_file(run, name)
        return FileResponse(file, filename=name)

    # A separate route intentionally uses the narrow job capability instead of
    # a user session. Supplier credentials stay behind this authenticated relay.
    @app.post("/api/coding/relay/{identifier}/v1/chat/completions", include_in_schema=False)
    async def relay(identifier: str, request: Request):
        authorization = request.headers.get("authorization", "")
        if not authorization.startswith("Bearer "):
            return JSONResponse({"error": {"message": "Invalid coding model session."}}, status_code=401)
        content = bytearray()
        async for chunk in request.stream():
            content.extend(chunk)
            if len(content) > 2_000_000:
                return JSONResponse({"error": {"message": "Model request too large."}}, status_code=413)
        import json
        try:
            payload = json.loads(content)
            return await service.relay(identifier, authorization[7:], payload)
        except AccessError:
            return JSONResponse({"error": {"message": "Coding model session expired."}}, status_code=403)
        except ConflictError:
            return JSONResponse({"error": {"message": "Task or authorization budget temporarily unavailable."}}, status_code=409)
        except ProviderError as error:
            return JSONResponse({"error": {"message": "Model provider request failed. Check the connection settings for this task."}},
                                status_code=error.status_code if error.status_code and 400 <= error.status_code < 600 else 502)
        except (ValueError, TypeError):
            return JSONResponse({"error": {"message": "Malformed model request."}}, status_code=422)

    app.include_router(router)
