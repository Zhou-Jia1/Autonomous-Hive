"""Private work views and full-universe query routes."""

from fastapi import Depends, Header, HTTPException, Query

from hive.enterprise.work_view_models import (
    PersonalPriority,
    PrivateVersioned,
    QueryCreate,
    ViewCreate,
    ViewDefault,
    ViewEdit,
)
from hive.enterprise.work_views import WorkViewError, WorkViewService
from hive.store import AccessError, ConflictError, NotFoundError


def install_work_view_routes(app, store, runtime, principal):
    service = getattr(runtime, "enterprise_work_views", None) or WorkViewService(store, runtime)
    if current_work := getattr(app.state, "enterprise_work_items", None):
        service.work = current_work
    if runtime is not None:
        runtime.enterprise_work_views = service

    def invoke(method, *args):
        try:
            return method(*args)
        except WorkViewError as error:
            raise HTTPException(409, detail={"code": error.code, "message": str(error)}) from error
        except (AccessError, NotFoundError, ConflictError, ValueError) as error:
            code, name = (
                (403, "access_denied")
                if isinstance(error, AccessError)
                else (404, "not_found")
                if isinstance(error, NotFoundError)
                else (409, "conflict")
                if isinstance(error, ConflictError)
                else (400, "invalid_query")
            )
            raise HTTPException(code, detail={"code": name, "message": str(error)}) from error

    def scoped_principal(
        user=Depends(principal),
        expected: str | None = Header(None, alias="X-Work-Identity-Version"),
        expected_user: str | None = Header(None, alias="X-Work-User-Id"),
        expected_tenant: str | None = Header(None, alias="X-Work-Tenant-Id"),
    ):
        # An old frame may send after another tab obtained a new login cookie.
        # The expected header is a freshness fence and never supplies authority.
        with store._transaction() as c:
            current = invoke(service.work._admit, c, user)
        if (
            expected_user is not None
            and expected_user != current.user_id
            or expected_tenant is not None
            and expected_tenant != current.tenant_id
        ):
            raise HTTPException(
                409,
                detail={
                    "code": "identity_changed",
                    "message": "当前用户或团队已变化，请重新载入个人工作中心。",
                },
            )
        if expected is not None and (
            not expected.isascii()
            or not expected.isdecimal()
            or len(expected) > 12
            or str(int(expected)) != expected
            or int(expected) != current.identity_version
        ):
            raise HTTPException(
                409,
                detail={"code": "identity_changed", "message": "身份代际已变化，请重新载入个人工作中心。"},
            )
        return current

    @app.get("/api/enterprise/work-views")
    def settings(user=Depends(scoped_principal)):
        return invoke(service.settings, user)

    @app.get("/api/enterprise/work-view-options")
    def options(user=Depends(scoped_principal)):
        return invoke(service.options, user)

    @app.get("/api/enterprise/work-views/history")
    def history(user=Depends(scoped_principal)):
        return invoke(service.history, user)

    @app.post("/api/enterprise/work-views")
    def create(body: ViewCreate, user=Depends(scoped_principal)):
        return invoke(service.create, user, body)

    @app.post("/api/enterprise/work-views/default")
    def default(body: ViewDefault, user=Depends(scoped_principal)):
        return invoke(service.set_default, user, body)

    @app.post("/api/enterprise/work-views/reset")
    def reset(body: PrivateVersioned, user=Depends(scoped_principal)):
        return invoke(service.reset, user, body)

    @app.patch("/api/enterprise/work-views/{identifier}")
    def edit(identifier: str, body: ViewEdit, user=Depends(scoped_principal)):
        return invoke(service.edit, user, identifier, body)

    @app.delete("/api/enterprise/work-views/{identifier}")
    def delete(identifier: str, body: PrivateVersioned, user=Depends(scoped_principal)):
        return invoke(service.delete, user, identifier, body)

    @app.put("/api/enterprise/work-items/{identifier}/personal-priority")
    def priority(identifier: str, body: PersonalPriority, user=Depends(scoped_principal)):
        return invoke(service.priority, user, identifier, body)

    @app.post("/api/enterprise/work-item-queries")
    def query(body: QueryCreate, user=Depends(scoped_principal)):
        return invoke(service.query, user, body)

    @app.get("/api/enterprise/work-item-queries/{session_id}")
    def page(
        session_id: str, cursor: str = Query(min_length=1, max_length=256), user=Depends(scoped_principal)
    ):
        return invoke(service.page, user, session_id, cursor)

    @app.get("/api/enterprise/work-item-queries/{session_id}/validate")
    def validate(session_id: str, user=Depends(scoped_principal)):
        return invoke(service.validate, user, session_id)

    return service
