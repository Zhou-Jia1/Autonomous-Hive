"""Read projections with live record ACLs. No event envelope, payload or actor is returned."""
from fastapi import Query, Request

from .contracts import PlatformError
from .delivery import EventDelivery


def install_delivery_routes(router, services, runtime, principal):
    delivery = EventDelivery(services.repo)
    if runtime is not None:
        runtime.outbox = delivery

    def context(request):
        return services.identity.resolve(principal(request), request.headers.get("x-assignment-id"),
                                         request.headers.get("x-platform-device", "desktop"))

    @router.get("/activity/{entity}/{record_id}")
    def activity(request: Request, entity: str, record_id: str, limit: int = Query(50, ge=1, le=200),
                 offset: int = Query(0, ge=0)):
        ctx = context(request)
        with services.repo.read() as c:
            services.records.get_in_transaction(c, ctx, entity, record_id)
            rows = c.execute("""SELECT topic,created_at FROM platform_activity
                WHERE tenant_id=? AND entity=? AND record_id=?
                ORDER BY created_at DESC,event_id DESC LIMIT ? OFFSET ?""",
                (ctx.tenant_id, entity, record_id, limit + 1, offset)).fetchall()
            return {"items": [dict(row) for row in rows[:limit]], "has_more": len(rows) > limit}

    @router.get("/delivery")
    def status(request: Request, limit: int = Query(50, ge=1, le=200)):
        ctx = context(request)
        with services.repo.read() as c:
            services.authorization.require(ctx, "core.job:read", c=c)
            scope = (ctx.tenant_id, ctx.company_id, ctx.dept_id)
            query = """ FROM platform_outbox o JOIN platform_events e
                    ON e.tenant_id=o.tenant_id AND e.event_id=o.event_id
                    WHERE e.tenant_id=? AND e.company_id=? AND e.dept_id=?"""
            counts = c.execute("SELECT o.state,count(*) AS n" + query + " GROUP BY o.state", scope)
            states = {row["state"]: row["n"] for row in counts}
            dead = c.execute("SELECT o.event_id,o.attempts,o.last_error_code,o.updated_at" + query +
                             " AND o.state='dead' ORDER BY o.updated_at,o.event_id LIMIT ?", (*scope, limit))
            return {"states": states, "dead": [dict(row) for row in dead]}

    @router.post("/delivery/{event_id}/redrive")
    def redrive(request: Request, event_id: str, body: dict):
        ctx = context(request)
        if set(body) != {"updated_at"} or not isinstance(body["updated_at"], str):
            raise PlatformError(422, "INVALID_INPUT", "请提供当前失败回执时间")
        return services.commands.execute(ctx, "delivery.redrive:" + event_id, body,
            request.headers.get("idempotency-key"), "core.job:update",
            lambda c: delivery.redrive(c, ctx, event_id, body["updated_at"]))
