"""Authenticated platform media routes; no public filesystem or upstream URLs."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, BackgroundTasks, Body, Request
from fastapi.responses import Response

from hive.platform_v1.api import PlatformRoute
from hive.platform_v1.contracts import PlatformError

from .feature_api import _call, _key
from .media import BASE, UPLOAD_LIMIT, AssistantMedia, MediaUnavailable

RequestBody = Annotated[dict, Body()]


def _media_call(method, *args, **kwargs):
    try:
        return _call(method, *args, **kwargs)
    except MediaUnavailable as error:
        raise PlatformError(503, "ASSISTANT_MEDIA_UNAVAILABLE", str(error)) from error


def install_media_routes(app, service, principal):
    media = getattr(service, "media", None) or AssistantMedia(service)
    service.media = app.state.assistant_media = media
    router = APIRouter(prefix=BASE, route_class=PlatformRoute, tags=["助理多模态"])

    @router.get("/capabilities")
    def capabilities(request: Request, session_id: str):
        return _media_call(media.health, principal(request), session_id)

    @router.get("/settings")
    def settings(request: Request, session_id: str):
        return _media_call(media.settings, principal(request), session_id)

    @router.put("/settings")
    def update_settings(request: Request, body: RequestBody):
        _key(request)
        return _media_call(media.update_settings, principal(request), body)

    @router.get("/jobs")
    def jobs(request: Request, session_id: str):
        return _media_call(media.list, principal(request), session_id)

    def execute(actor, identifier):
        from hive.store import AccessError, ConflictError, NotFoundError

        try:
            media.execute_prepared(actor, identifier)
        except (AccessError, ConflictError, NotFoundError):
            # _execute reconciles its durable receipt before refusing delivery.
            pass

    @router.post("/jobs", status_code=202)
    def create(request: Request, body: RequestBody, background: BackgroundTasks):
        actor = principal(request)
        job = _media_call(media.prepare, actor, body, _key(request))
        if job["status"] == "prepared" and not job["request_sent"]:
            background.add_task(execute, actor, job["id"])
        return job

    @router.get("/jobs/{identifier}")
    def detail(identifier: str, request: Request):
        return _media_call(media.get, principal(request), identifier)

    @router.post("/jobs/{identifier}/refresh")
    def refresh(identifier: str, request: Request, background: BackgroundTasks):
        _key(request)
        actor = principal(request)
        job = _media_call(media.get, actor, identifier)
        if job["status"] == "prepared" and not job["request_sent"]:
            background.add_task(execute, actor, identifier)
            return job
        return _media_call(media.refresh, actor, identifier)

    @router.post("/jobs/{identifier}/cancel")
    def cancel(identifier: str, request: Request):
        _key(request)
        return _media_call(media.cancel, principal(request), identifier)

    @router.post("/uploads", status_code=201)
    async def upload(request: Request, session_id: str, name: str):
        import asyncio

        actor, key = principal(request), _key(request)
        length = request.headers.get("content-length")
        if length and (not length.isdigit() or int(length) > UPLOAD_LIMIT):
            raise PlatformError(413, "ASSISTANT_MEDIA_TOO_LARGE", "Media upload exceeds the byte limit")
        # Authorize before reading the body, then enforce limits while streaming.
        _media_call(media._authority, actor, {"session_id": session_id, "kind": "audio.transcribe"})
        raw = bytearray()
        async for chunk in request.stream():
            if len(chunk) > UPLOAD_LIMIT - len(raw):
                raise PlatformError(413, "ASSISTANT_MEDIA_TOO_LARGE", "Media upload exceeds the byte limit")
            raw.extend(chunk)
        return await asyncio.to_thread(
            _media_call,
            media.upload,
            actor,
            session_id,
            name,
            bytes(raw),
            request.headers.get("content-type"),
            key,
        )

    @router.get("/assets/{identifier}/content")
    def content(identifier: str, request: Request):
        row, raw = _media_call(media.asset, principal(request), identifier)
        from urllib.parse import quote

        return Response(
            raw,
            media_type=row["content_type"],
            headers={
                "X-Content-Type-Options": "nosniff",
                "Cache-Control": "private, no-store",
                "Content-Disposition": "inline; filename*=UTF-8''" + quote(row["name"], safe=""),
                "Content-Security-Policy": "default-src 'none'; sandbox",
            },
        )

    app.include_router(router)
    return media
