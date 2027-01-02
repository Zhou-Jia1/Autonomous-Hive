"""Authenticated narrow workforce privacy routes; no external attestation."""

from fastapi import Depends, Header, HTTPException, Query, Response

from hive.enterprise import workforce_models as m
from hive.enterprise.workforce_privacy import CommandAbandonedError, WorkforcePrivacyService
from hive.store import AccessError, ConflictError, NotFoundError


def install_workforce_routes(app, store, runtime, principal):
    service = getattr(runtime, "enterprise_workforce_privacy", None) if runtime is not None else None
    if service is None or service.store is not store:
        service = WorkforcePrivacyService(store, runtime)
    app.state.enterprise_workforce_privacy = service

    def call(method, *args):
        try:
            return method(*args)
        except (AccessError, ConflictError, NotFoundError, ValueError) as error:
            status, code = (
                (409, "workforce_command_abandoned")
                if isinstance(error, CommandAbandonedError)
                else (403, "workforce_access_denied")
                if isinstance(error, AccessError)
                else (409, "workforce_conflict")
                if isinstance(error, ConflictError)
                else (404, "workforce_unavailable")
                if isinstance(error, NotFoundError)
                else (400, "workforce_invalid_request")
            )
            raise HTTPException(status, detail={"code": code, "message": str(error)}) from error

    def scoped_principal(
        user=Depends(principal),
        expected_tenant: str | None = Header(None, alias="X-Work-Tenant-Id"),
        expected_user: str | None = Header(None, alias="X-Work-User-Id"),
        expected_epoch: str | None = Header(None, alias="X-Work-Identity-Version"),
    ):
        with store._read_snapshot() as c:
            current = call(service._admit, c, user)
        mismatch = (
            expected_tenant is not None
            and expected_tenant != current.tenant_id
            or expected_user is not None
            and expected_user != current.user_id
        )
        if expected_epoch is not None:
            mismatch = (
                mismatch
                or not expected_epoch.isascii()
                or not expected_epoch.isdecimal()
                or len(expected_epoch) > 12
            )
            if not mismatch:
                mismatch = (
                    str(int(expected_epoch)) != expected_epoch
                    or int(expected_epoch) != current.identity_version
                )
        if mismatch:
            raise HTTPException(
                409,
                detail={
                    "code": "identity_changed",
                    "message": "当前用户、团队或身份代际已变化，请重新进入人员工作台。",
                },
            )
        return current

    @app.get("/api/enterprise/workforce/bootstrap")
    def bootstrap(user=Depends(scoped_principal)):
        return call(service.bootstrap, user)

    @app.get("/api/enterprise/workforce/inbox")
    def inbox(
        section: str, after_id: str = "", limit: int = Query(30, ge=1, le=50), user=Depends(scoped_principal)
    ):
        return call(service.inbox, user, section, after_id, limit)

    @app.get("/api/enterprise/workforce/commands/{key}")
    def command(key: str, user=Depends(scoped_principal)):
        return call(service.command_status, user, key)

    @app.post("/api/enterprise/workforce/commands/{key}/abandon")
    def abandon(key: str, user=Depends(scoped_principal)):
        return call(service.abandon_command, user, key)

    @app.post("/api/enterprise/workforce/evidence-records")
    def evidence(body: m.EvidenceRecordCreate, user=Depends(scoped_principal)):
        return call(service.create_evidence_record, user, body)

    @app.post("/api/enterprise/workforce/employees")
    def employee(body: m.EmployeeCreate, user=Depends(scoped_principal)):
        return call(service.register_employee, user, body)

    @app.get("/api/enterprise/workforce/employees/{identifier}")
    def get_employee(identifier: str, user=Depends(scoped_principal)):
        return call(service.employee, user, identifier)

    @app.patch("/api/enterprise/workforce/employees/{identifier}")
    def edit_employee(identifier: str, body: m.EmployeeCreate, user=Depends(scoped_principal)):
        return call(service.edit_employee, user, identifier, body)

    @app.post("/api/enterprise/workforce/employees/{identifier}/bindings")
    def propose(identifier: str, body: m.BindingPropose, user=Depends(scoped_principal)):
        return call(service.propose_binding, user, identifier, body)

    @app.post("/api/enterprise/workforce/bindings/{identifier}/confirm")
    def confirm(identifier: str, body: m.BindingConfirm, user=Depends(scoped_principal)):
        return call(service.confirm_binding, user, identifier, body)

    @app.post("/api/enterprise/workforce/evidence-grants")
    def grant(body: m.EvidenceGrantCreate, user=Depends(scoped_principal)):
        return call(service.create_grant, user, body)

    @app.post("/api/enterprise/workforce/evidence-grants/{identifier}/revoke")
    def revoke(identifier: str, body: m.GrantRevoke, user=Depends(scoped_principal)):
        return call(service.revoke_grant, user, identifier, body)

    @app.get("/api/enterprise/workforce/evidence-grants/{identifier}/download")
    def download(
        identifier: str,
        purpose: str = Query(default="workforce.evidence.verify", max_length=100),
        user=Depends(scoped_principal),
    ):
        payload, digest = call(service.download, user, identifier, purpose)
        return Response(
            payload,
            media_type="application/octet-stream",
            headers={
                "Content-Disposition": 'attachment; filename="evidence.bin"',
                "X-Content-SHA256": digest,
                "Cache-Control": "no-store",
            },
        )

    @app.post("/api/enterprise/workforce/evidence-grants/{identifier}/verify")
    def verify(identifier: str, body: m.VerificationCreate, user=Depends(scoped_principal)):
        return call(service.verify, user, identifier, body)

    @app.get("/api/enterprise/workforce/evidence-grants/{identifier}/receipts")
    def receipts(identifier: str, user=Depends(scoped_principal)):
        return call(service.receipts, user, identifier)

    @app.post("/api/enterprise/workforce/summaries")
    def publish(body: m.SummaryCreate, user=Depends(scoped_principal)):
        return call(service.publish_summary, user, body)

    @app.get("/api/enterprise/workforce/summaries/{identifier}")
    def summary(identifier: str, user=Depends(scoped_principal)):
        return call(service.summary, user, identifier)

    @app.post("/api/enterprise/workforce/summaries/{identifier}/revoke")
    def revoke_summary(identifier: str, body: m.GrantRevoke, user=Depends(scoped_principal)):
        return call(service.revoke_summary, user, identifier, body)

    @app.post("/api/enterprise/workforce/summaries/{identifier}/submit")
    def submit(identifier: str, body: m.SummarySubmit, user=Depends(scoped_principal)):
        return call(service.submit, user, identifier, body)

    @app.post("/api/enterprise/workforce/summaries/{identifier}/actions")
    def action(identifier: str, body: m.SummaryAction, user=Depends(scoped_principal)):
        return call(service.act, user, identifier, body)

    @app.post("/api/enterprise/workforce/availability-grants/{identifier}/revoke")
    def revoke_busy(identifier: str, body: m.AvailabilityGrantRevoke, user=Depends(scoped_principal)):
        return call(service.revoke_availability, user, identifier, body)

    @app.get("/api/enterprise/workforce/availability")
    def availability(
        employee_id: str,
        start_at: str,
        end_at: str,
        purpose: str = "planning.busy",
        user=Depends(scoped_principal),
    ):
        return call(service.availability, user, employee_id, start_at, end_at, purpose)

    return service
