"""Authenticated same-origin chat over HTTP and compact, resumable SSE hints."""

from __future__ import annotations

import asyncio
import json
import time
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, Request, UploadFile
from fastapi.responses import StreamingResponse
from pydantic import Field, ValidationError

from hive.platform_v1.api import _same_origin
from hive.models import Contract
from hive.store import AccessError

from . import preferences, threads, view


class AddPreference(Contract):
    content: str = Field(min_length=1, max_length=600)


class ChangePreference(AddPreference):
    version: int = Field(ge=1, strict=True)


def key(request: Request):
    values = request.headers.getlist("idempotency-key")
    if len(values) != 1 or not values[0].strip() or len(values[0]) > 200:
        raise ValueError("A unique Idempotency-Key is required for this request.")
    return values[0]


def install_chat_routes(app, runtime, principal):
    store = runtime.store

    def same_origin(request: Request):
        if (
            request.method not in {"HEAD", "GET"}
            and "hive_session" in request.cookies
            and not request.headers.get("authorization", "").startswith("Bearer ")
            and not _same_origin(request)
        ):
            raise AccessError("Sign in and submit changes from the same origin.")

    router = APIRouter(prefix="/api/chat", tags=["Hive Chat"], dependencies=[Depends(same_origin)])

    @router.get("")
    def directory(offset: int = Query(0, ge=0), user=Depends(principal)):
        return threads.directory(store, user, offset)

    @router.post("/sessions", status_code=201)
    def start(body: threads.OpenThread, request: Request, user=Depends(principal)):
        return threads.open_thread(store, user, body, key(request))

    @router.get("/sessions/{identifier}")
    def snapshot(
        identifier: str, before: int | None = Query(None, ge=1, le=2**63 - 1), user=Depends(principal)
    ):
        return view.snapshot(store, user, identifier, before)

    @router.post("/sessions/{identifier}/turns", status_code=202)
    def send(identifier: str, body: threads.Send, request: Request, user=Depends(principal)):
        return threads.send(runtime, user, identifier, body, key(request))

    @router.post("/sessions/{identifier}/files", status_code=202)
    def with_files(
        identifier: str,
        request: Request,
        message: Annotated[str, Form()],
        files: Annotated[list[UploadFile], File()],
        user=Depends(principal),
    ):
        try:
            data = threads.Send.model_validate_json(message)
        except ValidationError:
            raise ValueError("Check the attached message and its limits.") from None
        return threads.send(runtime, user, identifier, data, key(request), files)

    @router.post("/turns/{identifier}/{action}")
    def control(identifier: str, action: Literal["stop", "resume"], user=Depends(principal)):
        return threads.control(runtime, user, identifier, action)

    @router.get("/memories")
    def overview(offset: int = Query(0, ge=0), user=Depends(principal)):
        return preferences.overview(store, user, offset)

    @router.post("/memories")
    def remember(body: AddPreference, request: Request, user=Depends(principal)):
        with store._transaction() as c:
            actor = store._admit(c, user)
            return {"status": preferences.save(store, c, actor, body.content, "manual/" + key(request))}

    @router.patch("/memories/{identifier}")
    def edit(identifier: str, body: ChangePreference, user=Depends(principal)):
        return {"version": preferences.edit(store, user, identifier, body.version, body.content)}

    @router.delete("/memories/{identifier}")
    def forget(identifier: str, version: int = Query(ge=1), user=Depends(principal)):
        return {"version": preferences.edit(store, user, identifier, version)}

    @router.get("/sessions/{identifier}/stream")
    async def stream(
        identifier: str, request: Request, after: int = Query(0, ge=0, le=2**63 - 1), user=Depends(principal)
    ):
        await asyncio.to_thread(view.cursor, store, user, identifier)

        def poll():
            actor = principal(request)
            if (actor.user_id, actor.tenant_id) != (user.user_id, user.tenant_id):
                raise AccessError("Account changed.")
            return view.cursor(store, actor, identifier)

        async def updates():
            # Send only invalidation hints. The authenticated snapshot contains
            # the latest partial text and is safe to fetch twice after reconnect.
            last, heartbeat, delay = after, time.monotonic(), 0.12
            yield ": ready\n\n"
            while not await request.is_disconnected():
                try:
                    current = await asyncio.to_thread(poll)
                except (HTTPException, ValueError):
                    return
                if current > last:
                    event = {"id": current, "type": "chat.refresh", "payload": {"session_id": identifier}}
                    yield f"id: {current}\ndata: {json.dumps(event)}\n\n"
                    last, delay = current, 0.12
                else:
                    delay = min(delay * 1.4, 1.5)
                if time.monotonic() - heartbeat >= 12:
                    yield ": alive\n\n"
                    heartbeat = time.monotonic()
                await asyncio.sleep(delay)

        return StreamingResponse(
            updates(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"},
        )

    app.include_router(router)
