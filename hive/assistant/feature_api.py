"""Authenticated assistant feature routes, plus purpose-bound device/webhook channels."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Body, Request
from fastapi.responses import HTMLResponse
from pydantic import ValidationError

from hive.platform_v1.api import PlatformRoute
from hive.platform_v1.contracts import PlatformError
from hive.store import AccessError, ConflictError, NotFoundError

from .features import AssistantFeatures

RequestBody = Annotated[dict, Body()]


def _call(method, *args, **kwargs):
    try:
        return method(*args, **kwargs)
    except PlatformError:
        raise
    except AccessError as error:
        raise PlatformError(403, getattr(error, "platform_code", "ASSISTANT_ACCESS_DENIED"), str(error)) from error
    except NotFoundError as error:
        raise PlatformError(404, "ASSISTANT_NOT_FOUND", str(error)) from error
    except ConflictError as error:
        raise PlatformError(409, "ASSISTANT_CONFLICT", str(error)) from error
    except ValidationError as error:
        raise PlatformError(
            422,
            "ASSISTANT_INPUT_INVALID",
            "Feature request fields are invalid",
            fields=[
                {
                    "field": ".".join(str(value) for value in item["loc"]),
                    "code": item["type"],
                    "message": item["msg"],
                }
                for item in error.errors()
            ],
        ) from error
    except ValueError as error:
        raise PlatformError(422, "ASSISTANT_INPUT_INVALID", str(error)) from error


def _key(request):
    key = request.headers.get("idempotency-key")
    if not key or len(key) > 200:
        raise PlatformError(
            422, "IDEMPOTENCY_KEY_REQUIRED", "Provide an Idempotency-Key header of 1-200 characters"
        )
    return key


def _token(request):
    header = request.headers.get("authorization", "")
    if not header.startswith("Bearer "):
        raise PlatformError(
            401, "DEVICE_CREDENTIAL_REQUIRED", "Device channel requires its own Bearer credential"
        )
    return header[7:]


def _fields(body, allowed, required=()):
    if set(body) - set(allowed) or set(required) - set(body):
        raise PlatformError(422, "ASSISTANT_INPUT_INVALID", "Request fields do not match this operation")


def install_feature_routes(app, service, principal):
    features = getattr(service, "features", None) or AssistantFeatures(service)
    if hasattr(service, "_features"):
        service._features = features
    else:
        service.features = features
    app.state.assistant_features = features
    router = APIRouter(prefix="/api/platform/v1/ai", route_class=PlatformRoute, tags=["数字助理特性"])

    @router.get("/memories")
    def memories(request: Request, assistant_id: str | None = None, session_id: str | None = None):
        return {"items": _call(features.list_memories, principal(request), assistant_id, session_id)}

    @router.post("/memories", status_code=201)
    def create_memory(request: Request, body: RequestBody):
        return _call(features.create_memory, principal(request), body, key=_key(request))

    @router.patch("/memories/{identifier}")
    def update_memory(identifier: str, request: Request, body: RequestBody):
        _key(request)
        return _call(features.update_memory, principal(request), identifier, body)

    @router.delete("/memories/{identifier}")
    def delete_memory(identifier: str, request: Request, version: int):
        _key(request)
        return _call(features.delete_memory, principal(request), identifier, version)

    @router.get("/skills")
    def skills(request: Request, assistant_id: str | None = None, session_id: str | None = None):
        return {"items": _call(features.list_skills, principal(request), assistant_id, session_id)}

    @router.post("/skills", status_code=201)
    def create_skill(request: Request, body: RequestBody):
        return _call(features.create_skill, principal(request), body, key=_key(request))

    @router.post("/skills/{identifier}/versions")
    def skill_version(identifier: str, request: Request, body: RequestBody):
        _key(request)
        return _call(features.add_skill_version, principal(request), identifier, body)

    @router.post("/skills/{identifier}/publish")
    def publish_skill(identifier: str, request: Request, body: RequestBody):
        _key(request)
        return _call(features.publish_skill, principal(request), identifier, body)

    @router.post("/skills/{identifier}/rollback")
    def rollback_skill(identifier: str, request: Request, body: RequestBody):
        _key(request)
        return _call(features.rollback_skill, principal(request), identifier, body)

    @router.get("/routines")
    def routines(request: Request, assistant_id: str | None = None, session_id: str | None = None):
        return {"items": _call(features.list_routines, principal(request), assistant_id, session_id)}

    @router.post("/routines", status_code=201)
    def create_routine(request: Request, body: RequestBody):
        return _call(features.create_routine, principal(request), body, key=_key(request))

    @router.patch("/routines/{identifier}")
    def update_routine(identifier: str, request: Request, body: RequestBody):
        _key(request)
        return _call(features.update_routine, principal(request), identifier, body)

    @router.get("/routines/{identifier}/runs")
    def routine_runs(identifier: str, request: Request):
        return {"items": _call(features.list_routine_runs, principal(request), identifier)}

    @router.post("/routines/{identifier}/run", status_code=202)
    def run_routine(identifier: str, request: Request, body: RequestBody):
        _fields(body, {"event_id"})
        return _call(
            features.run_routine, principal(request), identifier, body.get("event_id") or _key(request)
        )

    @router.post("/routines/{identifier}/webhook-token")
    def webhook_token(identifier: str, request: Request, body: RequestBody):
        _key(request)
        _fields(body, {"version"}, {"version"})
        return _call(features.create_webhook_token, principal(request), identifier, body["version"])

    @router.post("/routines/{identifier}/webhook", status_code=202)
    async def webhook(identifier: str, request: Request):
        # Read at most 64 KiB even when a peer omits Content-Length.
        chunks = bytearray()
        async for chunk in request.stream():
            chunks.extend(chunk)
            if len(chunks) > 65536:
                raise PlatformError(413, "WEBHOOK_TOO_LARGE", "Webhook body exceeds 64 KiB")
        return _call(
            features.webhook,
            identifier,
            request.headers.get("x-assistant-timestamp"),
            request.headers.get("x-assistant-event-id"),
            request.headers.get("x-assistant-signature"),
            bytes(chunks),
        )

    @router.get("/canvases")
    def canvases(request: Request, assistant_id: str | None = None, session_id: str | None = None):
        return {"items": _call(features.list_canvases, principal(request), assistant_id, session_id)}

    @router.post("/canvases", status_code=201)
    def create_canvas(request: Request, body: RequestBody):
        return _call(features.create_canvas, principal(request), body, key=_key(request))

    @router.patch("/canvases/{identifier}")
    def update_canvas(identifier: str, request: Request, body: RequestBody):
        _key(request)
        return _call(features.update_canvas, principal(request), identifier, body)

    @router.get("/canvases/{identifier}/preview", response_class=HTMLResponse)
    def canvas_preview(identifier: str, request: Request):
        document, headers = _call(features.preview_canvas, principal(request), identifier)
        return HTMLResponse(document, headers=headers)

    @router.get("/devices")
    def devices(request: Request):
        return {"items": _call(features.devices.list, principal(request))}

    @router.post("/devices", status_code=201)
    def register_device(request: Request, body: RequestBody):
        return _call(features.devices.register, principal(request), body, _key(request))

    @router.post("/devices/{identifier}/revoke")
    def revoke_device(identifier: str, request: Request, body: RequestBody):
        _key(request)
        _fields(body, {"version"}, {"version"})
        return _call(features.devices.revoke, principal(request), identifier, body["version"])

    @router.post("/devices/{identifier}/lease")
    def device_lease(identifier: str, request: Request, body: RequestBody):
        _key(request)
        return _call(features.devices.acquire_lease, principal(request), identifier, body)

    @router.post("/devices/{identifier}/lease/release")
    def release_device_lease(identifier: str, request: Request, body: RequestBody):
        _key(request)
        _fields(body, {"lease_id"}, {"lease_id"})
        return _call(features.devices.release_lease, principal(request), identifier, body["lease_id"])

    @router.get("/devices/{identifier}/commands")
    def device_commands(identifier: str, request: Request):
        return {"items": _call(features.devices.commands, principal(request), identifier)}

    @router.post("/devices/{identifier}/commands", status_code=202)
    def device_command(identifier: str, request: Request, body: RequestBody):
        return _call(features.devices.enqueue, principal(request), identifier, body, _key(request))

    @router.post("/devices/{identifier}/channel/poll")
    def device_poll(identifier: str, request: Request, body: RequestBody):
        return _call(features.devices.poll, identifier, _token(request), body)

    @router.post("/devices/{identifier}/channel/commands/{command_id}/receipt")
    def device_receipt(identifier: str, command_id: str, request: Request, body: RequestBody):
        return _call(features.devices.acknowledge, identifier, _token(request), command_id, body)

    @router.post("/devices/{identifier}/channel/commands/{command_id}/authorize")
    def device_authorize(identifier: str, command_id: str, request: Request, body: RequestBody):
        _fields(body, {"delivery_token"}, {"delivery_token"})
        return _call(
            features.devices.authorize_execution,
            identifier,
            _token(request),
            command_id,
            body["delivery_token"],
        )

    app.include_router(router)
    return features
