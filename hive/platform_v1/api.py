"""Real platform API using existing authenticated sessions and scoped services."""
from __future__ import annotations

import re
import uuid
from urllib.parse import urlsplit

from fastapi import APIRouter, Body, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute

from . import catalog
from .authorization import AuthorizationService
from .commands import CommandService
from .contracts import PlatformError, require_version
from .identity import IdentityService
from .org_service import OrgService
from .persistence import PlatformRepository
from .records import RecordsService
from .workflow import WorkflowService

PREFIX = "/api/platform/v1"


def _same_origin(request):
    origin = request.headers.get("origin")
    if not origin:
        referer = request.headers.get("referer")
        if referer:
            parsed = urlsplit(referer)
            origin = f"{parsed.scheme}://{parsed.netloc}"
    return origin == f"{request.url.scheme}://{request.url.netloc}"


class PlatformRoute(APIRoute):
    def get_route_handler(self):
        inner = super().get_route_handler()

        async def handle(request):
            request_id = uuid.uuid4().hex
            request.state.platform_request_id = request_id
            try:
                cookie_write = (request.method not in {"GET", "HEAD", "OPTIONS"}
                    and request.cookies.get("hive_session")
                    and not request.headers.get("authorization", "").startswith("Bearer "))
                if cookie_write and not _same_origin(request):
                    raise PlatformError(403, "ORIGIN_REJECTED", "会话写入请求须来自当前平台来源。")
                response = await inner(request)
            except PlatformError as error:
                response = JSONResponse(error.envelope(request_id), status_code=error.status)
            except HTTPException as error:
                message = "请先登录真实工作空间。" if error.status_code == 401 else "当前请求无法完成。"
                response = JSONResponse(PlatformError(error.status_code, "UNAUTHENTICATED"
                    if error.status_code == 401 else "REQUEST_REJECTED", message).envelope(request_id),
                    status_code=error.status_code)
            except RequestValidationError as error:
                fields = [{"field": ".".join(str(x) for x in item["loc"]),
                           "code": item["type"], "message": "请求字段格式不符合契约。"}
                          for item in error.errors()]
                response = JSONResponse(PlatformError(422, "VALIDATION_FAILED",
                    "请检查请求字段。", fields=fields).envelope(request_id), status_code=422)
            response.headers["X-Request-Id"] = request_id
            response.headers["Cache-Control"] = "no-store"
            return response

        return handle


def _body(body, allowed, required=()):
    unknown = set(body) - set(allowed)
    missing = set(required) - set(body)
    if unknown or missing:
        raise PlatformError(422, "INVALID_INPUT", "请求字段与接口契约不一致。",
            fields=[{"field": key, "code": "unknown_field" if key in unknown else "required",
                     "message": "字段未知。" if key in unknown else "缺少必填字段。"}
                    for key in sorted(unknown | missing)])
    return body


def _integer(value, default=None):
    if value is None:
        return default
    if isinstance(value, bool) or not re.fullmatch(r"\d+", str(value)):
        raise PlatformError(422, "QUERY_INVALID", "分页及版本参数必须为非负整数。")
    return int(value)


def _query(request):
    params = request.query_params
    filters = {}
    for key in params:
        if key.startswith("f."):
            filters[key[2:]] = [part for value in params.getlist(key) for part in value.split(",") if part]
    return {"limit": _integer(params.get("limit"), 20), "offset": _integer(params.get("offset"), 0),
            "state": [part for value in params.getlist("state") for part in value.split(",") if part],
            "filters": filters, "search": params.get("search", ""), "sort": params.get("sort", "created_at"),
            "order": params.get("order", "desc"), "mine": params.get("mine") == "1"}


def _version(request, body):
    value = body.get("version")
    header = request.headers.get("if-match")
    if header:
        parsed = _integer(header.strip('"'))
        if value is not None and value != parsed:
            raise PlatformError(422, "VERSION_MISMATCH", "If-Match 与请求版本不一致。")
        value = parsed
    return require_version(value)


class PlatformServices:
    def __init__(self, store):
        self.repo = PlatformRepository(store)
        self.identity = IdentityService(self.repo)
        self.authorization = AuthorizationService(self.repo)
        self.org = OrgService(self.repo, self.identity, self.authorization)
        self.commands = CommandService(self.repo, self.authorization)
        self.records = RecordsService(self.repo, self.authorization)
        self.workflow = WorkflowService(self.repo, self.authorization, self.records, self.identity)
        self.notifications = self.workflow.notifications
        self.records.workflow = self.workflow
        self.catalog_manifest = catalog.install_catalog(self.repo)


def install_platform_routes(app, store, runtime, principal):
    services = PlatformServices(store)
    app.state.platform = services
    router = APIRouter(prefix=PREFIX, route_class=PlatformRoute, tags=["平台真实后端"])

    def context(request):
        return services.identity.resolve(principal(request), request.headers.get("x-assignment-id"),
            request.headers.get("x-platform-device", "desktop"))

    def command(request, operation, body, permission, handler, *, before_replay=None):
        ctx = context(request)
        return services.commands.execute(ctx, operation, body,
            request.headers.get("idempotency-key"), permission, lambda c: handler(c, ctx),
            before_replay=(lambda c: before_replay(c, ctx)) if before_replay else None)

    @router.get("/session/status")
    def session_status(request: Request):
        user = principal(request)
        contexts = services.identity.contexts(user)
        with services.repo.read() as c:
            initialized = bool(services.repo.list(c, "org_companies", user.tenant_id, limit=1))
        return {"user": user.as_dict(), "initialized": initialized, "contexts": contexts,
                "can_bootstrap": user.role == "admin" and not initialized,
                "authentication": "hive_session", "business_mode": "backend"}

    @router.post("/org/bootstrap", status_code=201)
    def bootstrap(request: Request, body: dict = Body(...)):
        _body(body, {"company_name", "company_short", "company_code", "department_name", "employee_no", "region"},
              {"company_name"})
        return services.identity.bootstrap(principal(request), body)

    @router.get("/me")
    def me(request: Request):
        return services.identity.me(principal(request), request.headers.get("x-assignment-id"),
                                    request.headers.get("x-platform-device", "desktop"))

    @router.get("/runtime/capabilities")
    def capabilities(request: Request):
        ctx = context(request)
        eff = services.authorization.effective(ctx)
        readable = [d for d in catalog.definitions()
                    if services.authorization.decision(eff, d["key"] + ":read")["allowed"]]
        return {"business_mode": "backend", "catalog_version": catalog.CATALOG_VERSION,
                "catalog_digest": services.catalog_manifest["digest"],
                "entities": [{"key": d["key"], "path": d["path"], "record_storage": True,
                              "domain_complete": False} for d in readable],
                "gaps": [gap for gap in catalog.gaps() if gap["entity"] in {d["key"] for d in readable}],
                "ai_dispatch_available": services.workflow.ai_adapter is not None}

    @router.get("/org")
    def organization(request: Request):
        return services.org.snapshot(context(request))

    def org_create(path, operation, permission, method):
        def create(request: Request, body: dict = Body(...)):
            return command(request, operation, body, permission, lambda c, ctx: method(ctx, body, c=c))
        router.add_api_route(path, create, methods=["POST"], status_code=201, name=operation)

    org_create("/org/companies", "company.create", "iam.org:update", services.org.create_company)
    org_create("/org/departments", "department.create", "iam.org:update", services.org.create_department)
    org_create("/org/positions", "position.create", "iam.org:update", services.org.create_position)
    org_create("/org/assignments", "assignment.create", "iam.org:update", services.org.create_assignment)
    org_create("/iam/roles", "role.create", "iam.role:create", services.org.create_role)
    org_create("/iam/bindings", "binding.create", "iam.binding:create", services.org.create_binding)
    org_create("/iam/delegations", "delegation.create", None, services.org.create_delegation)

    @router.patch("/org/departments/{identifier}")
    def update_department(identifier: str, request: Request, body: dict = Body(...)):
        _version(request, body)
        return command(request, "department.update:" + identifier, body, "iam.org:update",
            lambda c, ctx: services.org.update_department(ctx, identifier, body, c=c))

    @router.post("/org/assignments/{identifier}/end")
    def end_assignment(identifier: str, request: Request, body: dict = Body(...)):
        return command(request, "assignment.end:" + identifier, body, "iam.org:update",
            lambda c, ctx: services.org.end_assignment(ctx, identifier, body, c=c))

    @router.get("/iam/roles")
    def roles(request: Request):
        ctx = context(request)
        services.authorization.require(ctx, "iam.role:read")
        return services.authorization.roles(ctx)

    @router.get("/iam/effective")
    def effective(request: Request):
        return services.org.effective_preview(context(request), request.query_params.get("user"),
            request.query_params.getlist("code"))

    @router.post("/iam/bindings/{identifier}/revoke")
    def revoke_binding(identifier: str, request: Request, body: dict = Body(...)):
        return command(request, "binding.revoke:" + identifier, body, "iam.binding:update",
            lambda c, ctx: services.org.revoke_binding(ctx, identifier, body, c=c))

    @router.post("/iam/delegations/{identifier}/revoke")
    def revoke_delegation(identifier: str, request: Request, body: dict = Body(default={})):
        return command(request, "delegation.revoke:" + identifier, body, None,
            lambda c, ctx: services.org.revoke_delegation(ctx, identifier, body, c=c))

    @router.get("/iam/field-rules")
    def field_rules(request: Request):
        return services.org.field_rules(context(request))

    @router.put("/iam/field-rules")
    def set_field_rules(request: Request, body: dict = Body(...)):
        _body(body, {"rules"}, {"rules"})
        return command(request, "field_rules.replace", body, "iam.role:update",
            lambda c, ctx: services.org.set_field_rules(ctx, body, c=c))

    @router.put("/iam/policies/{identifier}")
    def set_policy(identifier: str, request: Request, body: dict = Body(...)):
        return command(request, "policy.update:" + identifier, body, "iam.policy:update",
            lambda c, ctx: services.org.set_policy(ctx, identifier, body, c=c))

    @router.get("/workflow/definitions")
    def workflow_definitions(request: Request):
        return services.workflow.definitions(context(request))

    @router.put("/workflow/definitions/{key}")
    def save_definition(key: str, request: Request, body: dict = Body(...)):
        _body(body, {"key", "name", "entity", "nodes", "edges", "version", "data_version", "changelog", "status"},
              {"name", "nodes", "edges"})
        return command(request, "workflow.save:" + key, body, "lc.workflow:update",
            lambda c, ctx: services.workflow.save_definition(ctx, key, body,
                expected_version=body.get("data_version"), c=c))

    @router.post("/workflow/definitions/{key}/validate")
    def validate_definition(key: str, request: Request, body: dict = Body(...)):
        return services.workflow.validate(context(request), key, body)

    @router.post("/workflow/definitions/{key}/publish")
    def publish_definition(key: str, request: Request, body: dict = Body(default={})):
        _body(body, {"changelog", "data_version"})
        return command(request, "workflow.publish:" + key, body, "lc.workflow:publish",
            lambda c, ctx: services.workflow.publish(ctx, key, body.get("changelog", ""),
                expected_version=require_version(body["data_version"]) if "data_version" in body else None, c=c))

    @router.post("/workflow/definitions/{key}/rollback")
    def rollback_definition(key: str, request: Request, body: dict = Body(...)):
        _body(body, {"version"}, {"version"})
        return command(request, "workflow.rollback:" + key, body, "lc.workflow:publish",
            lambda c, ctx: services.workflow.rollback(ctx, key, require_version(body["version"]), c=c))

    @router.get("/workflow/tasks")
    def workflow_tasks(request: Request):
        return services.workflow.tasks(context(request), state=request.query_params.get("state", "open"),
                                       all_tasks=request.query_params.get("all") == "1")

    @router.post("/workflow/tasks/{identifier}/decision")
    def decide(identifier: str, request: Request, body: dict = Body(...)):
        _body(body, {"decision", "comment", "version", "record_version", "delegation_id"}, {"decision"})
        ctx = context(request)
        for key in ("version", "record_version"):
            if key in body:
                require_version(body[key])
        if "delegation_id" in body and (not isinstance(body["delegation_id"], str)
                                        or not 1 <= len(body["delegation_id"].strip()) <= 200):
            raise PlatformError(422, "INVALID_INPUT", "委托标识无效。")
        return services.workflow.decide(ctx, identifier, body["decision"], body.get("comment", ""),
            expected_version=body.get("version"), record_version=body.get("record_version"),
            delegation_id=body.get("delegation_id"), idempotency_key=request.headers.get("idempotency-key"))

    @router.post("/workflow/tasks/{identifier}/reassign")
    def reassign(identifier: str, request: Request, body: dict = Body(...)):
        _body(body, {"to", "reason", "version"}, {"to", "reason"})
        return command(request, "workflow.reassign:" + identifier, body, None,
            lambda c, ctx: services.workflow.reassign(ctx, identifier, body["to"], body["reason"],
                expected_version=body.get("version"), c=c),
            before_replay=lambda c, ctx: services.workflow.require_transfer_access(c, ctx, identifier))

    @router.get("/workflow/instances")
    def workflow_instances(request: Request):
        return services.workflow.instances(context(request), key=request.query_params.get("key"),
                                           state=request.query_params.get("state"))

    @router.get("/workflow/instances/{identifier}")
    def workflow_instance(identifier: str, request: Request):
        return services.workflow.instance(context(request), identifier)

    @router.post("/workflow/tick")
    def workflow_tick(request: Request, body: dict = Body(default={})):
        _body(body, set())
        return command(request, "workflow.tick", body, "core.job:update",
            lambda c, ctx: services.workflow.tick(ctx, c=c))

    @router.get("/inbox")
    def inbox(request: Request):
        return services.workflow.inbox(context(request))

    @router.get("/notifications")
    def notifications(request: Request):
        return services.notifications.list(context(request), unread_only=request.query_params.get("unread") == "1")

    @router.post("/notifications/{identifier}/read")
    def read_notification(identifier: str, request: Request, body: dict = Body(default={})):
        _body(body, set())
        ctx = context(request)
        receipt = services.commands.execute(ctx, "notification.read:" + identifier, body,
            request.headers.get("idempotency-key"), None, lambda c: services.notifications.mark_one(c, ctx, identifier))
        return services.notifications.get(ctx, receipt["id"])

    @router.post("/notifications/read-all")
    def read_all_notifications(request: Request, body: dict = Body(default={})):
        _body(body, set())
        return command(request, "notification.read-all", body, None, services.notifications.mark_all)

    @router.get("/inventory/stock")
    def inventory_stock(request: Request, item: str | None = None, warehouse: str | None = None,
                        lot: str | None = None):
        return services.records.purchasing.ledger.rows(context(request), item=item, warehouse=warehouse, lot=lot)

    @router.get("/inventory/moves")
    def inventory_moves(request: Request, item: str | None = None, warehouse: str | None = None,
                        lot: str | None = None, doc: str | None = None):
        return services.records.purchasing.ledger.rows(context(request), moves=True, item=item,
                                                       warehouse=warehouse, lot=lot, doc=doc)

    @router.get("/inventory/invariants")
    def inventory_invariants(request: Request):
        return services.records.purchasing.ledger.invariants(context(request))

    from .finance import install_finance_routes
    install_finance_routes(router, services, context)
    from .subledger import install_sales_posting
    install_sales_posting(router, services, context, command)
    from .aging import install_aging
    install_aging(router, services, context)
    from .sales_costs import install_costs
    install_costs(router, services, context, command)
    from .bank import install_bank_routes
    install_bank_routes(router, services, context, command)
    from .supplier_payments import install_supplier_payments
    install_supplier_payments(router, services, context)
    from .customer_refunds import install_refunds
    install_refunds(router, services, context)
    from .advance_routes import install_advances
    install_advances(router, services, context)
    from .return_credits import install_credits
    install_credits(router, services, context)
    from .outputs import export_csv, print_preview

    def record_routes(defn):
        entity, path = defn["key"], defn["path"]

        def rows(request: Request):
            return services.records.list(context(request), entity, _query(request),
                                         view=request.headers.get("x-platform-view") == "workspace")

        def export(request: Request):
            return export_csv(services.records, context(request), entity, _query(request),
                              request.query_params.get("download") == "1")

        def print_sheets(request: Request, body: dict):
            return print_preview(services.records, context(request), entity, body)

        def create(request: Request, body: dict = Body(...)):
            return services.records.create(context(request), entity, body,
                idempotency_key=request.headers.get("idempotency-key"))

        def get(identifier: str, request: Request):
            return services.records.get(context(request), entity, identifier,
                                        view=request.headers.get("x-platform-view") == "workspace")

        def update(identifier: str, request: Request, body: dict = Body(...)):
            _body(body, {"version", "values"}, {"values"})
            return services.records.update(context(request), entity, identifier, body["values"],
                expected_version=_version(request, body), idempotency_key=request.headers.get("idempotency-key"))

        def remove(identifier: str, request: Request):
            version = require_version(_integer(request.query_params.get("version")))
            return services.records.remove(context(request), entity, identifier, expected_version=version,
                idempotency_key=request.headers.get("idempotency-key"))

        def history(identifier: str, request: Request):
            return services.records.history(context(request), entity, identifier,
                limit=_integer(request.query_params.get("limit"), 100),
                offset=_integer(request.query_params.get("offset"), 0))

        def transition(identifier: str, action: str, request: Request, body: dict = Body(default={})):
            values = {key: value for key, value in body.items() if key != "version"}
            return services.records.transition(context(request), entity, identifier, action, values,
                expected_version=_version(request, body), idempotency_key=request.headers.get("idempotency-key"))

        for suffix, method, handler, status in (
            ("", "GET", rows, 200), ("", "POST", create, 201),
            ("/export", "GET", export, 200), ("/print-preview", "POST", print_sheets, 200),
            ("/{identifier}", "GET", get, 200), ("/{identifier}", "PATCH", update, 200),
            ("/{identifier}", "DELETE", remove, 200),
            ("/{identifier}/history", "GET", history, 200),
            ("/{identifier}/actions/{action}", "POST", transition, 200),
        ):
            router.add_api_route(path + suffix, handler, methods=[method], status_code=status,
                                 name=entity + ":" + handler.__name__)

    for definition in catalog.definitions():
        record_routes(definition)

    from .delivery_api import install_delivery_routes
    install_delivery_routes(router, services, runtime, principal)
    from .external import install_receiver_routes
    install_receiver_routes(router, services, context, command)

    @router.api_route("/{unimplemented_path:path}", methods=["GET", "POST", "PUT", "PATCH", "DELETE"], include_in_schema=False)
    def missing_route(unimplemented_path: str, request: Request):
        principal(request)
        raise PlatformError(404, "NOT_IMPLEMENTED_BY_BACKEND", "此接口尚未交付。")

    app.include_router(router)
    return services
