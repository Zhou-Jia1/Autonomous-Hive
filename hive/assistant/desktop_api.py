"""Cookie-authenticated desktop APIs and revocable binary VNC channels."""

from __future__ import annotations

import asyncio
import json
import secrets
import time
from contextlib import suppress
from typing import Annotated

from fastapi import APIRouter, Body, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import HTMLResponse, Response

from hive.platform_v1.api import PlatformRoute
from hive.platform_v1.contracts import PlatformError
from hive.store import AccessError, ConflictError, NotFoundError

from .desktop import BASE, AssistantDesktop, DesktopUnavailable
from .feature_api import _call, _key

RequestBody = Annotated[dict, Body()]


def _desktop_call(method, *args, **kwargs):
    try:
        return _call(method, *args, **kwargs)
    except DesktopUnavailable as error:
        raise PlatformError(503, "ASSISTANT_DESKTOP_UNAVAILABLE", str(error)) from error


def install_desktop_routes(app, service, principal):
    desktops = getattr(service, "desktops", None) or AssistantDesktop(service)
    service.desktops = app.state.assistant_desktops = desktops
    router = APIRouter(prefix=BASE, route_class=PlatformRoute, tags=["助理执行桌面"])

    @router.get("")
    def list_desktops(request: Request, session_id: str | None = None):
        return _desktop_call(desktops.list, principal(request), session_id)

    @router.post("", status_code=201)
    def create(request: Request, body: RequestBody):
        return _desktop_call(desktops.create, principal(request), body, _key(request))

    @router.get("/{identifier}")
    def detail(identifier: str, request: Request):
        return _desktop_call(desktops.get, principal(request), identifier)

    @router.delete("/{identifier}")
    def close(identifier: str, request: Request):
        _key(request)
        return _desktop_call(desktops.close, principal(request), identifier)

    @router.post("/{identifier}/takeover")
    def takeover(identifier: str, request: Request, body: RequestBody):
        return _desktop_call(desktops.takeover, principal(request), identifier, body, _key(request))

    @router.post("/{identifier}/release")
    def release(identifier: str, request: Request, body: RequestBody):
        _key(request)
        if set(body) != {"lease_id"} or not isinstance(body["lease_id"], str):
            raise PlatformError(422, "ASSISTANT_INPUT_INVALID", "Release requires lease_id")
        return _desktop_call(desktops.release, principal(request), identifier, body["lease_id"])

    @router.post("/{identifier}/view")
    def view(identifier: str, request: Request):
        _key(request)
        return _desktop_call(desktops.view, principal(request), identifier)

    @router.post("/{identifier}/commands")
    def command(identifier: str, request: Request, body: RequestBody):
        return _desktop_call(desktops.command, principal(request), identifier, body, _key(request))

    @router.get("/{identifier}/commands")
    def commands(identifier: str, request: Request):
        return _desktop_call(desktops.commands, principal(request), identifier)

    @router.get("/{identifier}/commands/{command_id}")
    def receipt(identifier: str, command_id: str, request: Request):
        return _desktop_call(desktops.commands, principal(request), identifier, command_id)

    def cookie_name(identifier):
        return "hive_desktop_" + identifier[:24]

    @router.get("/{identifier}/viewer")
    def viewer(identifier: str, request: Request, token: str):
        _, capability = _desktop_call(desktops.channel, principal(request), identifier, token)
        nonce = secrets.token_urlsafe(18)
        options = json.dumps({"readOnly": not bool(capability["lease_id"])})
        html = """<!doctype html><html lang="zh-CN"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>助理隔离桌面</title>
<style>html,body{height:100%;margin:0;background:#17202c;color:#e4edf8;font:14px system-ui}#screen{height:calc(100% - 30px)}#state{height:30px;padding:0 10px;box-sizing:border-box;line-height:30px}</style>
<div id="state">正在连接执行桌面…</div><div id="screen"></div>
<script type="module" nonce="NONCE">
import RFB from './assets/core/rfb.js';
const options=OPTIONS;
const base=location.pathname.slice(0,location.pathname.lastIndexOf('/'));
const scheme=location.protocol==='https:'?'wss:':'ws:';
const rfb=new RFB(document.getElementById('screen'),scheme+'//'+location.host+base+'/stream');
rfb.viewOnly=options.readOnly;rfb.scaleViewport=true;rfb.resizeSession=false;
rfb.addEventListener('connect',()=>{document.getElementById('state').textContent=options.readOnly?'实时查看 · 只读':'人工控制 · 租约有效期间可操作';});
rfb.addEventListener('disconnect',()=>{document.getElementById('state').textContent='连接已关闭，请在工作台重新打开（授权或控制租约可能已变化）';});
history.replaceState(null,'',location.pathname);
</script></html>""".replace("NONCE", nonce).replace("OPTIONS", options)
        response = HTMLResponse(
            html,
            headers={
                "Referrer-Policy": "no-referrer",
                "X-Frame-Options": "SAMEORIGIN",
                "Content-Security-Policy": "default-src 'none'; script-src 'self' 'nonce-"
                + nonce
                + "'; style-src 'unsafe-inline'; img-src 'self' data:; connect-src 'self'; frame-ancestors 'self'; base-uri 'none'",
            },
        )
        response.set_cookie(
            cookie_name(identifier),
            token,
            max_age=max(1, int(capability["expires_at"] - time.time())),
            path=BASE + "/" + identifier + "/",
            httponly=True,
            secure=request.url.scheme == "https",
            samesite="strict",
        )
        return response

    @router.get("/{identifier}/assets/{path:path}")
    def asset(identifier: str, path: str, request: Request):
        raw, mime = _desktop_call(
            desktops.asset, principal(request), identifier, request.cookies.get(cookie_name(identifier)), path
        )
        return Response(raw, media_type=mime, headers={"X-Content-Type-Options": "nosniff"})

    @router.websocket("/{identifier}/stream")
    async def stream(identifier: str, websocket: WebSocket):
        writer = None
        workers = []
        try:
            origin = websocket.headers.get("origin")
            expected = ("https" if websocket.url.scheme == "wss" else "http") + "://" + websocket.url.netloc
            if origin != expected:
                raise AccessError("Desktop stream requires the current platform origin")
            scope = dict(websocket.scope)
            scope.update(type="http", scheme="https" if websocket.url.scheme == "wss" else "http")
            request = Request(scope)
            token = websocket.cookies.get(cookie_name(identifier)) or websocket.query_params.get("token")

            def current():
                return desktops.channel(principal(request), identifier, token)

            row, capability = await asyncio.to_thread(current)
            await asyncio.to_thread(desktops._container, row)
            reader, writer = await asyncio.open_connection(
                "127.0.0.1", row["control_port"] if capability["lease_id"] else row["view_port"]
            )
            await websocket.accept(
                subprotocol="binary" if "binary" in websocket.scope.get("subprotocols", []) else None
            )

            async def upstream():
                while True:
                    message = await websocket.receive()
                    if message["type"] == "websocket.disconnect":
                        return
                    packet = message.get("bytes")
                    if packet is None or len(packet) > 262144:
                        raise AccessError("Desktop stream accepts bounded binary frames")
                    await asyncio.to_thread(current)
                    writer.write(packet)
                    await writer.drain()

            async def downstream():
                while True:
                    packet = await reader.read(65536)
                    if not packet:
                        return
                    await asyncio.to_thread(current)
                    await websocket.send_bytes(packet)

            async def authority():
                while True:
                    await asyncio.sleep(0.5)
                    await asyncio.to_thread(current)

            workers = [asyncio.create_task(coroutine()) for coroutine in (upstream, downstream, authority)]
            done, _ = await asyncio.wait(workers, return_when=asyncio.FIRST_COMPLETED)
            for worker in done:
                worker.result()
        except (
            AccessError,
            NotFoundError,
            ConflictError,
            HTTPException,
            OSError,
            DesktopUnavailable,
            WebSocketDisconnect,
        ):
            pass
        finally:
            for worker in workers:
                worker.cancel()
            if workers:
                await asyncio.gather(*workers, return_exceptions=True)
            if writer:
                writer.close()
                with suppress(OSError):
                    await writer.wait_closed()
            try:
                await websocket.close(code=1008)
            except (RuntimeError, WebSocketDisconnect):
                pass

    app.include_router(router)
    return desktops
