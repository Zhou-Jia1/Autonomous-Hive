"""Real native assistant API and resumable session event streams."""

import asyncio
import json
import os
from pathlib import Path
from typing import Annotated

from fastapi import APIRouter, Body, File, HTTPException, Query, Request, UploadFile
from fastapi.responses import FileResponse, RedirectResponse, StreamingResponse

from hive.platform_v1.api import PlatformRoute
from hive.store import AccessError, NotFoundError

from .contracts import AssistantCreate, AssistantUpdate, SessionCreate, StopTurn, TurnCreate
from .service import AssistantService

PREFIX = "/api/platform/v1/ai"


def install_assistant_routes(app, runtime, principal):
    service = AssistantService(runtime)
    runtime.assistant = service
    service.platform = getattr(app.state, "platform", None)
    app.state.assistant = service
    router = APIRouter(prefix=PREFIX, route_class=PlatformRoute, tags=["数字助理工作台"])
    from .console_chat import install_console_routes

    install_console_routes(router, service, principal)

    @router.get("/workspace")
    def workspace(request: Request):
        return service.workspace(principal(request))

    @router.get("/learning")
    def learning(request: Request, assistant_id: str | None = None):
        from .feature_api import _call

        return {"items": _call(service.learning.list, principal(request), assistant_id)}

    @router.post("/learning/{identifier}/corrections")
    def correct_learning(identifier: str, request: Request, body: Annotated[dict, Body()]):
        from .feature_api import _call, _key

        actor, key = principal(request), _key(request)
        return _call(service.learning.correct, actor, identifier, body, key)

    @router.get("/assistants")
    def assistants(request: Request, limit: int = Query(100, ge=1, le=1000), offset: int = Query(0, ge=0)):
        return service.list_assistants(principal(request), limit=limit, offset=offset)

    @router.post("/assistants", status_code=201)
    def create_assistant(request: Request, body: AssistantCreate):
        return service.create_assistant(
            principal(request), body.model_dump(), request.headers.get("idempotency-key")
        )

    @router.get("/assistants/{identifier}")
    def get_assistant(identifier: str, request: Request):
        return service.get_assistant(principal(request), identifier)

    @router.patch("/assistants/{identifier}")
    def update_assistant(identifier: str, request: Request, body: AssistantUpdate):
        return service.update_assistant(principal(request), identifier, body.model_dump(exclude_unset=True))

    @router.get("/sessions")
    def sessions(request: Request, limit: int = Query(100, ge=1, le=1000), offset: int = Query(0, ge=0)):
        return service.list_sessions(principal(request), limit=limit, offset=offset)

    @router.post("/sessions", status_code=201)
    def create_session(request: Request, body: SessionCreate):
        return service.create_session(
            principal(request), body.model_dump(), request.headers.get("idempotency-key")
        )

    @router.get("/sessions/{identifier}")
    def detail(identifier: str, request: Request):
        return service.detail(principal(request), identifier)

    @router.get("/sessions/{identifier}/messages")
    def history(
        identifier: str,
        request: Request,
        before: int | None = Query(None, ge=1),
        limit: int = Query(100, ge=1, le=500),
    ):
        return service.history(principal(request), identifier, before=before, limit=limit)

    @router.post("/sessions/{identifier}/turns", status_code=202)
    def send(identifier: str, request: Request, body: TurnCreate):
        result = service.submit_turn(
            principal(request), identifier, body.model_dump(), request.headers.get("idempotency-key")
        )
        return {**result, "turn": service.public_turn(result["turn"])}

    @router.get("/turns/{identifier}")
    def turn(identifier: str, request: Request):
        return service.public_turn(service.get_turn(principal(request), identifier))

    @router.post("/turns/{identifier}/stop")
    def stop(identifier: str, request: Request, body: StopTurn):
        return service.public_turn(
            service.stop(principal(request), identifier, body.reason, stop_task=body.stop_task)
        )

    @router.post("/turns/{identifier}/resume")
    def resume(identifier: str, request: Request):
        return service.public_turn(service.resume(principal(request), identifier))

    @router.get("/sessions/{identifier}/workspace")
    def session_workspace(identifier: str, request: Request):
        return service.session_workspace(principal(request), identifier)

    @router.post("/sessions/{identifier}/attachments", status_code=201)
    async def attachment(identifier: str, request: Request, file: Annotated[UploadFile, File()]):
        user = principal(request)
        return await asyncio.to_thread(
            service.upload, user, identifier, file.filename or "file.bin", file.file
        )

    @router.get("/sessions/{identifier}/events")
    def events(
        identifier: str, request: Request, after: int = Query(0, ge=0), limit: int = Query(200, ge=1, le=500)
    ):
        return service.events(principal(request), identifier, after=after, limit=limit)

    @router.get("/sessions/{identifier}/events/stream")
    async def stream(identifier: str, request: Request, after: int = Query(0, ge=0), compact: bool = False):
        from .console_chat import compact_event

        service.get_session(principal(request), identifier)
        try:
            cursor = max(after, int(request.headers.get("last-event-id", 0)))
        except ValueError:
            raise HTTPException(422, "事件游标格式无效。") from None

        async def records():
            nonlocal cursor
            while not await request.is_disconnected():
                try:
                    batch = await asyncio.to_thread(
                        service.events, principal(request), identifier, after=cursor
                    )
                except (HTTPException, AccessError, NotFoundError):
                    return
                for event in batch["items"]:
                    cursor = event["id"]
                    if compact:
                        event = compact_event(event)
                    yield "id: " + str(cursor) + "\ndata: " + json.dumps(event, ensure_ascii=False) + "\n\n"
                if not batch["items"]:
                    yield ": heartbeat\n\n"
                await asyncio.sleep(0.4)

        return StreamingResponse(
            records(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"},
        )

    app.include_router(router)
    from .feature_api import install_feature_routes

    install_feature_routes(app, service, principal)
    from .desktop_api import install_desktop_routes

    install_desktop_routes(app, service, principal)
    from .media_api import install_media_routes

    install_media_routes(app, service, principal)

    @app.get("/assistant", include_in_schema=False)
    def assistant_redirect():
        return RedirectResponse("/assistant/")

    @app.get("/assistant/", include_in_schema=False)
    def assistant_page():
        directory = Path(os.environ.get("HIVE_WEB_DIR", Path(__file__).resolve().parents[2] / "web/dist"))
        page = directory / "assistant.html"
        if not page.is_file():
            raise HTTPException(503, "请先构建数字助理工作台前端。")
        return FileResponse(page, headers={"Cache-Control": "no-store"})
