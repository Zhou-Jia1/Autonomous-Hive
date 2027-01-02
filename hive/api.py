"""Authenticated HTTP control plane for the shared hive runtime."""

import asyncio
import json
import os
import re
import time
from contextlib import AsyncExitStack, asynccontextmanager
from pathlib import Path

from fastapi import Depends, FastAPI, HTTPException, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from jsonschema import Draft202012Validator
from pydantic import BaseModel, Field, ValidationError

from hive.auth import Auth, MemberStatusUpdate, SecretVault
from hive.capability_api import install_capability_routes, register_candidate
from hive.colony_api import install_colony_routes
from hive.content_api import install_content_routes
from hive.enterprise.api import install_enterprise_routes
from hive.enterprise.tool_models import StrictContract
from hive.mcp_api import install_mcp_routes
from hive.mcp_client import MCPError
from hive.model_routing import RoutePreview, RoutingUpdate, ordinary_configuration
from hive.models import (
    CapabilityCreate,
    GoalCreate,
    GrantCreate,
    ProviderCreate,
    ProviderProbe,
    TaskCreate,
    WorkflowCreate,
)
from hive.observability import install_observability_routes
from hive.postgres import open_store
from hive.protocol import install_protocol_routes
from hive.provider import ModelProvider, ProviderError, api_bases
from hive.runtime import Runtime
from hive.replay_eval import ReplayCheck, evaluate
from hive.store import AccessError, ConflictError, NotFoundError
from hive.tools import BUILTINS, ToolError


class Credentials(BaseModel):
    email: str
    password: str = Field(min_length=10, max_length=200)
    name: str = ""
    team_name: str = "My team"
    invite_token: str | None = None


class Control(BaseModel):
    action: str
    mode: str | None = None


def create_app(data_dir=None, run_workers=True, database_url=None):
    directory = Path(data_dir or os.environ.get("HIVE_DATA_DIR", ".hive")).resolve()
    store = open_store(directory, database_url or os.environ.get("HIVE_DATABASE_URL"))
    auth = Auth(store)
    vault = SecretVault(directory)
    runtime = Runtime(store, vault, directory)

    @asynccontextmanager
    async def lifespan(app):
        async with AsyncExitStack() as resources:
            if hasattr(store, "close"):
                resources.callback(store.close)
            resources.push_async_callback(drain_probe)
            resources.push_async_callback(runtime.stop)
            security_runner = None
            if run_workers or os.environ.get("HIVE_SECURITY_WORKER_ENABLED") == "true":
                from hive.security_workbench.worker import SecurityRunner
                security_runner = app.state.security_runner = SecurityRunner(runtime.security_workbench)
            await runtime.start(
                general=run_workers,
                coding=os.environ.get("HIVE_CODING_WORKER_ENABLED") == "true",
                assistant=os.environ.get("HIVE_ASSISTANT_WORKER_ENABLED") == "true",
                security_runner=security_runner,
            )
            yield

    app = FastAPI(title="Autonomous Hive", version="0.5.0", lifespan=lifespan)
    from hive.api_cache import ApiNoStoreMiddleware

    app.add_middleware(ApiNoStoreMiddleware)
    app.state.store, app.state.auth, app.state.runtime = store, auth, runtime

    @app.exception_handler(ValueError)
    async def bad_request(request, error):
        status = 422
        if isinstance(error, NotFoundError):
            status = 404
        elif isinstance(error, AccessError):
            status = 403
        elif isinstance(error, ConflictError):
            status = 409
        return JSONResponse({"detail": str(error)}, status_code=status)

    @app.exception_handler(RequestValidationError)
    async def validated_request_error(request, error):
        from hive.enterprise.procurement_finance_contract import PREFIX

        if request.url.path == PREFIX + '/accounts/secrets':
            # Default validation responses include the invalid input. This
            # endpoint alone receives plaintext bank fields before sealing.
            return JSONResponse({'detail': '账户资料格式不符合要求，请检查主体、账户字段及币种。'}, status_code=422)
        # The default FastAPI response echoes rejected values (including keys,
        # passwords and uploaded metadata). Keep the field path and error type;
        # custom validator messages and ctx may also include the submitted data.
        detail = []
        for issue in error.errors():
            kind = issue["type"]
            message = issue["msg"]
            if kind in {"value_error", "assertion_error"}:
                message = "字段值不符合要求，请检查输入。"
            detail.append({"type": kind, "loc": list(issue["loc"]), "msg": message})
        return JSONResponse({"detail": detail}, status_code=422)

    @app.exception_handler(ToolError)
    async def tool_request_error(request, error):
        return JSONResponse({"detail": str(error)}, status_code=409)

    @app.exception_handler(MCPError)
    async def mcp_request_error(request, error):
        return JSONResponse({"detail": str(error)}, status_code=409)

    def session_token(request: Request):
        authorization = request.headers.get("authorization", "")
        if authorization.startswith("Bearer "):
            return authorization[7:]
        return request.cookies.get("hive_session")

    def principal(request: Request):
        token = session_token(request)
        if not token:
            raise HTTPException(401, "Sign in to continue")
        try:
            actor = auth.authenticate(token)
        except AccessError as exc:
            raise HTTPException(401, "Session is invalid or expired") from exc
        # A cookie may change in another browser tab while a command is offline.
        # This optional header can only reject a request, never select an actor.
        expected = request.headers.getlist("x-expected-user-id")
        if expected and expected != [actor.user_id]:
            if request.url.path.startswith("/api/platform/v1/"):
                from hive.platform_v1.contracts import PlatformError
                raise PlatformError(409, "SESSION_CHANGED", "当前登录账号已更换，请刷新工作区。")
            raise HTTPException(409, "当前登录账号已更换，请刷新工作区。")
        return actor

    def session(response, token):
        response.set_cookie(
            "hive_session",
            token,
            httponly=True,
            samesite="strict",
            max_age=604800,
            secure=os.environ.get("HIVE_COOKIE_SECURE") == "true",
        )

    def safe_provider(item):
        return {
            **{key: value for key, value in item.items() if key != "api_key"},
            "has_api_key": bool(vault.open(item["api_key"])),
        }

    install_mcp_routes(app, store, vault, runtime, principal)
    install_observability_routes(app, store, runtime, principal)
    install_capability_routes(app, store, runtime, principal, BUILTINS)
    install_content_routes(app, store, runtime, principal)
    install_colony_routes(app, store, runtime, principal)
    install_protocol_routes(app, store, runtime, auth)
    install_enterprise_routes(app, store, runtime, principal)
    from hive.coding.api import install_coding_routes
    install_coding_routes(app, runtime, principal)
    from hive.assistant.api import install_assistant_routes
    install_assistant_routes(app, runtime, principal)
    from hive.dialogue.api import install_chat_routes
    install_chat_routes(app, runtime, principal)
    from hive.security_workbench.api import install_security_routes
    install_security_routes(app, runtime, principal)
    from hive.work_screen import install_work_screen
    install_work_screen(app, runtime, principal)
    from hive.platform_v1.api import install_platform_routes
    install_platform_routes(app, store, runtime, principal)
    runtime.assistant.platform = app.state.platform

    @app.get("/api/health")
    def health():
        return {
            "status": "ok",
            "version": "0.5.0",
            **({"release": os.environ["HIVE_RELEASE_ID"]} if os.environ.get("HIVE_RELEASE_ID") else {}),
        }

    def database_ready():
        try:
            if getattr(store, "cluster", None):
                store.cluster.status()
            with store._read_snapshot() as connection:
                connection.execute("SELECT 1 FROM documents LIMIT 1").fetchone()
            return True
        except Exception:  # noqa: BLE001 - do not reflect driver exceptions in a public readiness response
            return False

    probe = None

    async def drain_probe():
        if probe is not None and not probe.done():
            await asyncio.shield(probe)

    @app.get("/api/ready")
    async def ready():
        # Share one outstanding read across probes, even when a database is slow.
        nonlocal probe
        if probe is None or probe.done():
            probe = asyncio.create_task(asyncio.to_thread(database_ready))
        try:
            database = await asyncio.wait_for(asyncio.shield(probe), timeout=2.0)
        except TimeoutError:
            database = False
        status = runtime.queue_status()
        available = database and status["ready"]
        return JSONResponse({
            "status": "ready" if available else "unavailable",
            "database": database,
            "general_workers": status["general_workers"],
            "consumers": len(status["queues"]),
            "ready_consumers": sum(q["state"] == "ready" for q in status["queues"].values()),
        }, status_code=200 if available else 503)

    @app.post("/api/auth/register")
    def register(body: Credentials, response: Response):
        user, token = auth.register(
            body.email,
            body.password,
            body.name or body.email.split("@")[0],
            body.team_name,
            body.invite_token,
        )
        session(response, token)
        return user.as_dict()

    @app.post("/api/auth/login")
    def login(body: Credentials, response: Response):
        user, token = auth.login(body.email, body.password)
        session(response, token)
        return user.as_dict()

    @app.post("/api/auth/logout")
    def logout(request: Request, response: Response, user=Depends(principal)):
        token = session_token(request)
        auth.logout(token)
        response.delete_cookie("hive_session")
        return {"ok": True}

    @app.get("/api/auth/me")
    def me(user=Depends(principal)):
        return user.as_dict()

    @app.get("/api/members")
    def members(user=Depends(principal)):
        return auth.members(user)

    @app.put("/api/members/{user_id}/status")
    def member_status(user_id: str, body: MemberStatusUpdate, user=Depends(principal)):
        return auth.set_member_status(user, user_id, body)

    @app.post("/api/invitations")
    def invitation(user=Depends(principal)):
        return {"token": auth.invite(user)}

    @app.delete("/api/members/{user_id}")
    def remove_member(user_id: str, user=Depends(principal)):
        auth.remove_member(user, user_id)
        return {"ok": True}

    @app.get("/api/metrics")
    def metrics(user=Depends(principal)):
        tasks = store.list("tasks", user)
        nodes = store.worker_snapshots()
        shared = (
            {
                "active_workers": sum(item["active_workers"] for item in nodes),
                "capacity": sum(item["capacity"] for item in nodes),
            }
            if nodes
            else {}
        )
        return {
            **runtime.metrics(),
            **shared,
            "worker_nodes": len(nodes),
            "local_runtime": runtime.queue_status(),
            "visible_tasks": len(tasks),
            "completed_tasks": sum(task["status"] == "completed" for task in tasks),
            "tokens_used": sum(task.get("tokens_used", 0) for task in tasks if not task.get("parent_id")),
        }

    @app.get("/api/runtime/workers")
    def workers(user=Depends(principal)):
        from hive.placement import public_workers
        return {"items": public_workers(store)}

    @app.get("/api/runtime/cluster")
    def cluster_status(user=Depends(principal)):
        if user.role != "admin":
            raise HTTPException(403, "只有管理员可查看部署信息。")
        member = getattr(store, "cluster", None)
        if not member:
            return {"enabled": False, "members": []}
        status = member.status()
        live = {(n["node_id"], n["generation"]) for n in status["members"]}
        status["workers"] = [{k: node.get(k) for k in (
            "worker_id", "node_id", "node_generation", "pool", "draining", "capacity", "active_workers")}
            for node in store.worker_snapshots() if (node.get("node_id"), node.get("node_generation")) in live]
        return status

    @app.post("/api/tasks/{task_id}/evaluate")
    def historical_eval(task_id: str, body: ReplayCheck, user=Depends(principal)):
        """Check recorded delivery and replay evidence. Never rerun historical operations."""
        from hive.enterprise.artifact_proofs import read_verified_artifact
        return evaluate(store, user, task_id, body, read_verified_artifact)

    @app.get("/api/tasks/{task_id}/budget")
    def run_budget(task_id: str, user=Depends(principal)):
        """Current hold, debit and remaining allowance for the entire root."""
        from hive.run_budget import summary
        with store._read_snapshot() as c:
            task = store._get(c, "tasks", task_id, user)
            root = store._get(c, "tasks", task["root_id"], user) if task.get("root_id") else task
            return summary(root)

    @app.post("/api/tasks/{task_id}/handoff")
    def handoff(task_id: str, body: dict, user=Depends(principal)):
        from hive.placement import request_handoff
        return request_handoff(store, user, task_id, body.get("worker_id"), body.get("version"))

    @app.get("/api/tasks")
    def tasks(user=Depends(principal)):
        return store.list("tasks", user)

    @app.post("/api/tasks")
    def task_create(body: TaskCreate, user=Depends(principal)):
        Draft202012Validator.check_schema(body.output_schema)
        return runtime.create_task(user, body)

    @app.get("/api/tasks/{task_id}")
    def task_detail(task_id: str, user=Depends(principal)):
        task = store.get("tasks", task_id, user)
        try:
            available_tools = runtime.tools.catalogue(user, task)
        except (AccessError, NotFoundError):
            available_tools = None
        children = [child for child in store.list("tasks", user) if child.get("parent_id") == task_id]
        current_version = task.get("goal_version", 1)
        return {
            **task,
            "artifacts": store.list("artifacts", user, task_id=task_id),
            "operations": store.list("operations", user, task_id=task_id),
            "children": children,
            "current_children": [
                child for child in children if child.get("parent_goal_version", 1) == current_version
            ],
            "historical_children": [
                child for child in children if child.get("parent_goal_version", 1) != current_version
            ],
            "available_tools": available_tools,
        }

    @app.patch("/api/tasks/{task_id}")
    def task_settings(task_id: str, body: dict, user=Depends(principal)):
        if set(body) - {"title", "priority", "token_budget", "cost_budget", "max_steps"}:
            raise ValueError("Task settings support title, priority, token_budget, cost_budget and max_steps")

        def apply_settings(task):
            values = {key: task[key] for key in TaskCreate.model_fields if key in task}
            validated = TaskCreate.model_validate({**values, **body})
            if validated.token_budget is not None and validated.token_budget < task.get(
                "tokens_used", 0
            ) + task.get("tokens_reserved", 0):
                raise ValueError("Budget must cover consumed and reserved tokens")
            if validated.max_steps < max(task.get("step", 0), task.get("total_steps_used", 0)):
                raise ValueError("Step budget must cover completed execution steps")
            if "cost_budget" in body:
                from hive.run_budget import remaining
                old = task.get("cost_budget")
                new = validated.cost_budget
                if task.get("parent_id") or task.get("execution_engine") or task["owner_id"] != user.user_id:
                    raise AccessError("Only the native run owner may adjust its cost budget")
                if old is None and task.get("total_steps_used", 0):
                    raise ValueError("Prior calls have no cost meter. Start a new run to set this budget")
                if old and (new is None or old["currency"] != new.currency):
                    raise ValueError("An active cost ledger cannot be removed or converted")
                if new and remaining({**task, "cost_budget": new.model_dump()}) < 0:
                    raise ValueError("Budget must cover consumed and reserved cost")
            return {key: value for key, value in validated.model_dump().items() if key in body}

        return store.mutate("tasks", task_id, user, apply_settings)

    @app.post("/api/tasks/{task_id}/control")
    def task_control(task_id: str, body: Control, user=Depends(principal)):
        if body.action == "mode" and body.mode not in {"orchestrated", "hybrid", "hive"}:
            raise ValueError("Unknown execution mode")
        return runtime.control(user, task_id, body.action, body.mode)

    @app.post("/api/tasks/{task_id}/feedback")
    def task_feedback(task_id: str, body: dict, user=Depends(principal)):
        task = store.get("tasks", task_id, user)
        feedback = str(body.get("message", "")).strip()
        if not feedback:
            raise ValueError("Feedback must contain a message")
        if task["status"] in {"completed", "cancelled", "failed"}:
            return runtime.create_task(
                user,
                TaskCreate(
                    title=f"Follow-up · {task['title']}"[:200],
                    goal=task["goal"] + "\nUser feedback: " + feedback,
                    mode=task["mode"],
                    scope=task["scope"],
                    grant_id=task.get("grant_id"),
                    provider_id=task.get("provider_id"),
                    token_budget=task["token_budget"],
                    cost_budget=task.get("cost_budget"),
                ),
                previous_task_id=task_id,
            )
        changed = store.append_feedback(user, task_id, feedback)
        store.emit(user, task_id, "task.feedback", {"message": feedback})
        return changed

    @app.get("/api/tasks/{task_id}/files/{file_path:path}")
    def file_download(task_id: str, file_path: str, user=Depends(principal)):
        task = store.get("tasks", task_id, user)
        path = runtime.tools.scoped_path(task, file_path)
        if not path.is_file():
            raise HTTPException(404, "File does not exist")
        return FileResponse(path, filename=path.name)

    @app.get("/api/events")
    def events(after: int = 0, task_id: str | None = None, user=Depends(principal)):
        return store.events(user, task_id=task_id, after=after)

    @app.get("/api/events/stream")
    async def event_stream(request: Request, after: int = 0, user=Depends(principal)):
        async def stream():
            try:
                cursor = max(after, int(request.headers.get("last-event-id", 0)))
            except ValueError:
                cursor = after
            while not await request.is_disconnected():
                try:
                    current_user = await asyncio.to_thread(principal, request)
                    records = await asyncio.to_thread(store.events, current_user, after=cursor)
                except (HTTPException, AccessError):
                    return
                for record in records:
                    cursor = record["id"]
                    yield f"id: {cursor}\ndata: {json.dumps(record, ensure_ascii=False)}\n\n"
                if not records:
                    yield ": heartbeat\n\n"
                await asyncio.sleep(1)

        return StreamingResponse(
            stream(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    @app.get("/api/providers")
    def providers(user=Depends(principal)):
        return [safe_provider(item) for item in store.list("providers", user)]

    @app.post("/api/providers")
    def provider_create(body: ProviderCreate, user=Depends(principal)):
        api_bases(body.base_url)
        data = body.model_dump(mode="json")
        data["api_key"] = vault.seal(body.api_key)
        return safe_provider(store.create("providers", data, user))

    @app.get("/api/providers/routing")
    def routing_settings(user=Depends(principal)):
        """当前账号的普通蜂巢任务模型策略。"""
        return runtime.model_router.settings(user)

    @app.put("/api/providers/routing")
    def routing_update(body: RoutingUpdate, user=Depends(principal)):
        """按版本替换模型策略，执行与独立复核可分别配置。"""
        return runtime.model_router.update(user, body)

    @app.post("/api/providers/route-preview")
    def route_preview(body: RoutePreview, user=Depends(principal)):
        """按当前策略预估一次调用，不发起模型请求，不占用预算。"""
        try:
            return runtime.model_router.choose(user, body.model_dump(), body.input_tokens).preview()
        except ProviderError as exc:
            raise HTTPException(409, {"code": exc.code or "no_available_provider",
                                      "message": str(exc), "retry_after": exc.retry_after}) from exc

    @app.get("/api/providers/routing/usage")
    def routing_usage(limit: int = 50, offset: int = 0, user=Depends(principal)):
        """仅返回本账号已记录的普通模型决策。费用按调用时配置的单价折算。"""
        if not 1 <= limit <= 200 or offset < 0:
            raise HTTPException(422, "分页参数无效。")
        return runtime.model_router.usage(user, limit, offset)

    from hive.billing_api import install_billing_routes
    install_billing_routes(app, store, principal)

    def probe_configuration(body, user, require_model=False):
        current = {}
        if body.provider_id:
            existing = store.get("providers", body.provider_id, user)
            current = {key: existing[key] for key in ProviderCreate.model_fields if key in existing}
            current["api_key"] = vault.open(existing["api_key"])
        changes = body.model_dump(exclude_unset=True, exclude_none=True, exclude={"provider_id"})
        current.update(changes)
        if require_model and not current.get("model"):
            raise ValueError("请先填写或选择要测试的模型。")
        current.setdefault("name", "连接检查")
        current.setdefault("model", "model-list")
        configuration = ordinary_configuration(ProviderCreate.model_validate(current).model_dump(mode="json"))
        api_bases(configuration["base_url"])
        configuration["timeout_seconds"] = min(configuration["timeout_seconds"], 60)
        configuration["max_output_tokens"] = min(configuration["max_output_tokens"], 1024)
        return configuration

    def probe_error(error):
        messages = {
            401: "密钥验证失败，请检查 API Key。",
            403: "当前密钥没有此接口或模型的访问权限。",
            404: "未找到模型接口，请检查 API 地址是否包含正确的 API 前缀。",
            429: "模型服务正在限流，请稍后重试。",
        }
        if error.code == "timeout":
            message = "请求超时，请检查网络或稍后重试。"
        elif error.code == "transport":
            message = "无法连接模型服务，请检查 API 地址、网络和证书。"
        elif error.code == "models_format":
            message = "服务未返回兼容的模型列表，可手动填写模型标识后测试。"
        elif error.code == "decision_format":
            message = "服务已响应，但模型未通过结构化输出检查，请尝试其他模型或检查兼容性。"
        else:
            message = messages.get(
                error.status_code, "模型服务拒绝请求，请检查模型标识、输出参数及服务状态。"
            )
        if error.status_code:
            message += f"（HTTP {error.status_code}）"
        return HTTPException(504 if error.code == "timeout" else 502, message)

    @app.post("/api/providers/models")
    async def provider_models(body: ProviderProbe, user=Depends(principal)):
        configuration = await asyncio.to_thread(probe_configuration, body, user)
        try:
            async with asyncio.timeout(configuration["timeout_seconds"]):
                return await ModelProvider().list_models(configuration, configuration["api_key"])
        except TimeoutError as exc:
            raise probe_error(ProviderError("Probe timed out", code="timeout")) from exc
        except ProviderError as exc:
            raise probe_error(exc) from exc

    @app.post("/api/providers/test")
    async def provider_test(body: ProviderProbe, user=Depends(principal)):
        configuration = await asyncio.to_thread(probe_configuration, body, user, True)
        started = time.perf_counter()
        try:
            async with asyncio.timeout(configuration["timeout_seconds"]):
                result = await ModelProvider().decide(
                    configuration,
                    configuration["api_key"],
                    'Return only this JSON: {"action":"complete","summary":"Connection test passed",'
                    '"output":{"ok":true}}. This is a connection check. Do not call tools.',
                    {"test": "hive_connection", "instruction": "Return the requested JSON object."},
                )
        except TimeoutError as exc:
            raise probe_error(ProviderError("Probe timed out", code="timeout")) from exc
        except ProviderError as exc:
            raise probe_error(exc) from exc
        if result.decision.action != "complete" or result.decision.output.get("ok") is not True:
            raise HTTPException(502, "模型已响应，但未按要求完成结构化输出测试。")
        from hive.assistant.task_protocols import usage_tokens
        reported = usage_tokens(result.raw, configuration)
        return {
            "ok": True,
            "model": configuration["model"],
            "base_url": result.resolved_base_url,
            "latency_ms": round((time.perf_counter() - started) * 1000),
            "tokens": result.tokens,
            "usage_reported": isinstance(reported, int) and not isinstance(reported, bool) and reported >= 0,
            "message": "模型响应正常，已通过结构化输出测试。",
        }

    @app.patch("/api/providers/{provider_id}")
    def provider_update(provider_id: str, body: dict, user=Depends(principal)):
        existing = store.get("providers", provider_id, user)
        expected = body.pop("expected_version", existing["version"])
        if type(expected) is not int or expected != existing["version"]:
            raise HTTPException(409, "模型连接已变更，请刷新后重试。")
        current = {key: existing[key] for key in ProviderCreate.model_fields if key in existing}
        current["api_key"] = vault.open(existing["api_key"])
        # Never reuse a previous model's rate card when a legacy client retargets the endpoint.
        if any(field in body and current.get(field) != body[field] for field in ("base_url", "model")):
            current.pop("routing", None)
        try:
            updated = ProviderCreate.model_validate({**current, **body}).model_dump(mode="json")
        except ValidationError as exc:
            raise HTTPException(422, "模型配置无效，请检查接口协议、单价及参数。") from exc
        api_bases(updated["base_url"])
        updated["api_key"] = vault.seal(updated["api_key"])
        return safe_provider(store.update("providers", provider_id, user, updated, expected_version=existing["version"]))

    @app.get("/api/credentials")
    def credentials(user=Depends(principal)):
        return [
            {key: value for key, value in item.items() if key != "encrypted_headers"}
            for item in store.query("credentials", user)
        ]

    @app.post("/api/credentials")
    def credential_create(body: dict, user=Depends(principal)):
        headers = body.get("headers")
        if (
            not body.get("name")
            or not isinstance(headers, dict)
            or not all(isinstance(key, str) and isinstance(value, str) for key, value in headers.items())
        ):
            raise ValueError("Credentials require a name and an object of HTTP header strings")
        document = store.create(
            "credentials",
            {"name": str(body["name"])[:200], "encrypted_headers": vault.seal(json.dumps(headers))},
            user,
        )
        return {key: value for key, value in document.items() if key != "encrypted_headers"}

    @app.delete("/api/credentials/{credential_id}")
    def credential_delete(credential_id: str, user=Depends(principal)):
        store.delete("credentials", credential_id, user)
        return {"ok": True}

    @app.get("/api/grants")
    def grants(user=Depends(principal)):
        return store.list("grants", user)

    @app.post("/api/grants")
    def grant_create(body: GrantCreate, user=Depends(principal)):
        return store.create("grants", {**body.model_dump(), "revoked": False}, user)

    @app.post("/api/grants/{grant_id}/revoke")
    def grant_revoke(grant_id: str, user=Depends(principal)):
        return store.update("grants", grant_id, user, {"revoked": True})

    @app.patch("/api/grants/{grant_id}")
    def grant_update(grant_id: str, body: dict, request: Request, user=Depends(principal)):
        header = request.headers.get("if-match")
        expected = None
        if header is not None:
            version = re.fullmatch(r'(?:"([1-9][0-9]{0,18})"|([1-9][0-9]{0,18}))', header.strip())
            if version is None:
                raise HTTPException(422, "If-Match 需要单个有效版本号。")
            expected = int(version.group(1) or version.group(2))

        def changes(existing):
            if expected is not None and expected != existing["version"]:
                raise ConflictError("授权已变化，请重新核对后保存。")
            current = {key: existing[key] for key in GrantCreate.model_fields if key in existing}
            valid = GrantCreate.model_validate({**current, **body}).model_dump()
            return {key: valid[key] for key in body}

        return store.mutate("grants", grant_id, user, changes)

    @app.get("/api/workflows")
    def workflows(user=Depends(principal)):
        return store.list("workflows", user)

    @app.post("/api/workflows")
    def workflow_create(body: WorkflowCreate, user=Depends(principal)):
        return store.create("workflows", body.model_dump(exclude={"scope"}), user, scope=body.scope)

    @app.patch("/api/workflows/{workflow_id}")
    def workflow_update(workflow_id: str, body: WorkflowCreate, user=Depends(principal)):
        return store.update("workflows", workflow_id, user, body.model_dump())

    @app.get("/api/goals")
    def goals(user=Depends(principal)):
        return store.list("goals", user)

    @app.post("/api/goals")
    def goal_create(body: GoalCreate, user=Depends(principal)):
        for kind, identifier in [("grants", body.grant_id), ("providers", body.provider_id)]:
            if identifier:
                store.get(kind, identifier, user)
        return store.create(
            "goals",
            {**body.model_dump(exclude={"scope"}), "enabled": True, "next_run_at": time.time()},
            user,
            scope=body.scope,
        )

    @app.patch("/api/goals/{goal_id}")
    def goal_update(goal_id: str, body: dict, user=Depends(principal)):
        if set(body) - {"enabled"} or not isinstance(body.get("enabled"), bool):
            raise ValueError("Supply enabled as a boolean")
        return store.update("goals", goal_id, user, body)

    @app.post("/api/goals/{goal_id}/trigger")
    def goal_trigger(goal_id: str, body: dict, user=Depends(principal)):
        goal = store.get("goals", goal_id, user)
        if not goal.get("enabled"):
            raise ValueError("Goal is paused")
        key = str(body.get("key") or time.time_ns())
        return runtime.launch_goal(user, goal, key)

    @app.post("/api/signals")
    def signal(body: dict, user=Depends(principal)):
        event_type = str(body.get("type", "")).strip()
        key = str(body.get("key", "")).strip()
        if not event_type or not key:
            raise ValueError("Signals require type and a stable deduplication key")
        launched = []
        for goal in store.list("goals", user):
            if goal.get("enabled") and goal.get("event_type") == event_type:
                result = runtime.launch_goal(user, goal, key, trigger_context=body.get("payload"))
                if result:
                    launched.append(result["id"])
        return {"task_ids": launched}

    @app.get("/api/memories")
    def memories(user=Depends(principal)):
        return store.list("memories", user)

    @app.post("/api/memories/{card_id}/evaluate")
    def memory_evaluate(card_id: str, body: dict, user=Depends(principal)):
        if not isinstance(body.get("passed"), bool):
            raise ValueError("passed must be boolean")  # noqa: TRY004 - HTTP validation contract
        return runtime.memory.evaluate(
            user, card_id, body["passed"], body.get("evidence", []), body.get("note", "")
        )

    @app.post("/api/memories/{card_id}/revoke")
    def memory_revoke(card_id: str, user=Depends(principal)):
        return store.update("memories", card_id, user, {"status": "revoked"})

    @app.post("/api/memories/{card_id}/share")
    def memory_share(card_id: str, user=Depends(principal)):
        card = store.get("memories", card_id, user)
        if card.get("status") != "active":
            raise ValueError("An experience must be active before sharing")
        return store.update("memories", card_id, user, {"scope": "team"})

    @app.get("/api/capabilities")
    def capabilities(user=Depends(principal)):
        return {
            "builtin": BUILTINS,
            "custom": store.list("capabilities", user),
            "mcp": runtime.tools.mcp.definitions(user),
        }

    @app.post("/api/capabilities")
    def capability_create(body: CapabilityCreate, user=Depends(principal)):
        Draft202012Validator.check_schema(body.input_schema)
        Draft202012Validator.check_schema(body.output_schema)
        return register_candidate(store, user, body, BUILTINS)

    @app.post("/api/capabilities/{capability_id}/revoke")
    def capability_revoke(capability_id: str, user=Depends(principal)):
        return store.update("capabilities", capability_id, user, {"status": "revoked"})

    @app.post("/api/capabilities/{capability_id}/evaluate")
    async def capability_evaluate(capability_id: str, body: dict, user=Depends(principal)):
        if not body.get("task_id"):
            raise ValueError("A task workspace and its authorization are required for evaluation")
        task = await asyncio.to_thread(store.get, "tasks", body["task_id"], user)
        return await runtime.tools.evaluate(user, capability_id, task)

    @app.post("/api/operations/{operation_id}/reconcile")
    def reconcile(operation_id: str, body: dict, user=Depends(principal)):
        operation = store.get("operations", operation_id, user)
        from hive.enterprise.tool_models import TOOL_NAMES

        if operation.get("name") in TOOL_NAMES:
            raise AccessError("企业操作仅允许按原意图与实际领域结果恢复，不能手工宣称成功或失败。")
        if operation["status"] not in {"started", "unknown"}:
            raise ValueError("Only an unconfirmed operation can be reconciled")
        if body.get("status") not in {"completed", "failed"} or not body.get("evidence"):
            raise ValueError("Reconciliation requires status and external evidence")
        receipt = {"summary": str(body["evidence"]), "reconciled": True}
        if "output" in body:
            task = store.get("tasks", operation["task_id"], user)
            receipt = {
                **runtime.tools.archive(task, operation_id, body["output"]),
                "reconciled": True,
                "reconciliation_evidence": str(body["evidence"]),
            }
        if body["status"] == "failed":
            for decision in store.query(
                "decisions", user, filters={"task_id": operation["task_id"], "step": operation.get("step", 0)}
            ):
                store.update("decisions", decision["id"], user, {"status": "rejected"})
        return store.update(
            "operations",
            operation_id,
            user,
            {"status": body["status"], "receipt": receipt},
            expected_version=operation["version"],
        )

    @app.post("/api/operations/{operation_id}/recover-enterprise")
    def recover_enterprise(operation_id: str, body: StrictContract, user=Depends(principal)):
        from hive.enterprise.tool_invocation import require_user_control

        # Empty, closed request: status/evidence/output and model actor fields
        # never become proof, and never select a different business method.
        require_user_control()
        operation = store.get("operations", operation_id, user)
        task = store.get("tasks", operation["task_id"], user)
        if operation["owner_id"] != user.user_id:
            raise AccessError("仅原操作本人可恢复当前企业回执。")
        recovered = runtime.tools.recover_enterprise_operation(operation, principal=user)
        # Re-check after recovery before returning any current protected bytes.
        store.get("tasks", task["id"], user)
        result = {"id": recovered["id"], "status": recovered["status"],
                  "execution_outcome": recovered.get("execution_outcome")}
        if recovered.get("receipt", {}).get("enterprise_reference"):
            result["receipt"] = runtime.tools.resolve_receipt(user, task, recovered["receipt"])
        return result

    # The Alveary hive console (built with `npm run build:hive` in console/).
    source = Path(__file__).resolve().parent.parent
    default_console = source / "console/dist-hive"
    if not (default_console / "index.html").is_file():
        default_console = source.parent / "dist-hive"
    console = Path(os.environ.get("HIVE_CONSOLE_DIR", default_console))
    if (console / "index.html").exists():
        app.mount("/console", StaticFiles(directory=console, html=True), name="console")

        @app.get("/")
        def console_home():
            return RedirectResponse("/console/")

    frontend = Path(os.environ.get("HIVE_WEB_DIR", Path(__file__).resolve().parent.parent / "web" / "dist"))
    if frontend.exists():
        app.mount("/legacy", StaticFiles(directory=frontend, html=True), name="legacy")
        app.mount("/assets", StaticFiles(directory=frontend / "assets"), name="assets")

        @app.get("/platform", include_in_schema=False)
        @app.get("/platform/", include_in_schema=False)
        @app.get("/platform.html", include_in_schema=False)
        @app.get("/enterprise/", include_in_schema=False)
        @app.get("/coding/", include_in_schema=False)
        @app.get("/report", include_in_schema=False)
        @app.get("/report.html", include_in_schema=False)
        @app.get("/report/", include_in_schema=False)
        def application_entry(request: Request):
            # Relative links inside the multipage build must resolve under /legacy/.
            page = request.url.path.strip("/").removesuffix(".html")
            if page not in {"platform", "enterprise", "coding", "report"} or not (frontend / f"{page}.html").is_file():
                raise HTTPException(503, "当前应用入口缺失，请检查前端发布包。")
            query = f"?{request.url.query}" if request.url.query else ""
            return RedirectResponse(f"/legacy/{page}.html{query}")

        @app.get("/{path:path}")
        def index(path: str):
            if path.startswith("api/"):
                raise HTTPException(404)
            return FileResponse(frontend / "index.html")

    return app
