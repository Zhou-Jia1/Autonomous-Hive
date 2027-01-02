"""Authenticated internal station routes; no external delivery channel."""
from fastapi import Depends, Query

from hive.enterprise.work_item_models import NotificationRead, Source, WorkSchedule
from hive.enterprise.work_items import WorkItemService


def install_work_item_routes(app, store, runtime, principal):
    service = WorkItemService(store, runtime)

    @app.get("/api/enterprise/work-items")
    def items(after_id: str = "", limit: int = Query(30, ge=1, le=100), state: str = "open",
              source: Source | None = None, user=Depends(principal)):
        return service.list(user, after_id=after_id, limit=limit, state=state, source=source or "")

    @app.get("/api/enterprise/work-items/{identifier}")
    def item(identifier: str, user=Depends(principal)):
        return service.get(user, identifier)

    @app.post("/api/enterprise/work-items/{identifier}/schedule")
    def schedule(identifier: str, body: WorkSchedule, user=Depends(principal)):
        return service.schedule(user, identifier, body)

    @app.get("/api/enterprise/work-notifications")
    def notifications(after_id: str = "", limit: int = Query(30, ge=1, le=100), user=Depends(principal)):
        return service.notifications(user, after_id=after_id, limit=limit)

    @app.post("/api/enterprise/work-notifications/{identifier}/read")
    def read(identifier: str, body: NotificationRead, user=Depends(principal)):
        return service.mark_read(user, identifier, body)

    return service
