"""Server-owned organization contexts backed by current Hive identities."""

from __future__ import annotations

from contextlib import nullcontext
from dataclasses import asdict
from datetime import datetime, timezone
import uuid

from hive.identity import active_principal, membership_guard
from hive.store import AccessError, Principal

from .contracts import PlatformContext, PlatformError


def now():
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def today():
    # The organization contract uses tenant-local calendar dates (Asia/Shanghai).
    from zoneinfo import ZoneInfo
    return datetime.now(ZoneInfo("Asia/Shanghai")).date().isoformat()


def active_period(value, start="start", end="end"):
    day = today()
    return (not value.get("revoked_at") and value.get("status") != "ended"
            and str(value.get(start, "9999"))[:10] <= day
            and (not value.get(end) or str(value[end])[:10] >= day))


class IdentityService:
    def __init__(self, repo):
        self.repo = repo

    def _principal(self, c, principal):
        try:
            return active_principal(self.repo.store, c, principal)
        except AccessError as error:
            raise PlatformError(401, "UNAUTHENTICATED", str(error)) from error

    def profile(self, c, principal):
        current = self._principal(c, principal)
        profile = self.repo.get(c, "org_profiles", current.tenant_id, current.user_id, missing_ok=True)
        if profile and profile.get("status", "active") != "active":
            raise PlatformError(403, "USER_INACTIVE", "当前人员状态不允许访问平台")
        return current, profile

    def _assignments(self, c, principal):
        current, _ = self.profile(c, principal)
        result = []
        for assignment in self.repo.list(c, "org_assignments", current.tenant_id):
            if assignment.get("user_id") != current.user_id or not active_period(assignment):
                continue
            position = self.repo.get(c, "org_positions", current.tenant_id, assignment.get("position_id"), missing_ok=True)
            company = self.repo.get(c, "org_companies", current.tenant_id, assignment.get("company_id"), missing_ok=True)
            dept = self.repo.get(c, "org_departments", current.tenant_id, assignment.get("dept_id"), missing_ok=True)
            if not all(x and x.get("active", True) for x in (position, company, dept)):
                continue
            if (position.get("company_id") != company["id"] or position.get("dept_id") != dept["id"]
                    or dept.get("company_id") != company["id"]):
                continue
            result.append((assignment, company, dept, position))
        return current, sorted(result, key=lambda row: (row[0].get("kind") != "primary", row[0]["id"]))

    def contexts(self, principal, *, c=None):
        with nullcontext(c) if c is not None else self.repo.read() as conn:
            _, assignments = self._assignments(conn, principal)
            return [{"assignment_id": a["id"], "kind": a["kind"], "company_id": co["id"],
                     "dept_id": d["id"], "position_id": p["id"], "until": a.get("end"),
                     "label": f"{co.get('short') or co['name']} · {d['name']} · {p['name']}"}
                    for a, co, d, p in assignments]

    def resolve(self, principal, assignment_id=None, device="desktop", *, c=None):
        if device not in {"desktop", "tablet", "mobile"}:
            raise PlatformError(422, "VALIDATION_FAILED", "设备类型无效")
        with nullcontext(c) if c is not None else self.repo.read() as conn:
            current, assignments = self._assignments(conn, principal)
            chosen = next((row for row in assignments if row[0]["id"] == assignment_id), None) if assignment_id else next(iter(assignments), None)
            if chosen is None:
                raise PlatformError(403, "ASSIGNMENT_INVALID" if assignment_id else "ASSIGNMENT_REQUIRED",
                                    "该任职无效、已到期或不属于当前账户" if assignment_id else "当前账户尚无有效任职，请先完成组织初始化或由管理员配置任职")
            a, company, dept, position = chosen
            return PlatformContext(user_id=current.user_id, tenant_id=current.tenant_id,
                                   company_id=company["id"], dept_id=dept["id"], position_id=position["id"],
                                   assignment_id=a["id"], assignment_kind=a["kind"], device=device)

    def validate_context(self, context, *, c=None):
        principal = Principal(context.user_id, context.tenant_id, "", "")
        fresh = self.resolve(principal, context.assignment_id, context.device, c=c)
        if any(getattr(context, key) != getattr(fresh, key) for key in
               ("company_id", "dept_id", "position_id", "assignment_kind")):
            raise PlatformError(403, "ASSIGNMENT_INVALID", "任职已变化，请重新选择工作上下文")
        return fresh

    def me(self, principal, assignment_id=None, device="desktop", *, c=None):
        from .authorization import AuthorizationService
        with nullcontext(c) if c is not None else self.repo.read() as conn:
            context = self.resolve(principal, assignment_id, device, c=conn)
            current, profile = self.profile(conn, principal)
            eff = AuthorizationService(self.repo).effective(context, c=conn)
            tenant = conn.execute("SELECT id,name FROM tenants WHERE id=?", (current.tenant_id,)).fetchone()
            return {"user": {"id": current.user_id, "name": current.name, "email": current.email,
                             **{key: (profile or {}).get(key, "") for key in ("title", "color", "employee_no")}},
                    "context": {**asdict(context), "now": now(), "via": "user", "company": eff["company"],
                                "dept": eff["dept"], "position": eff["position"],
                                "assignment_label": {"primary": "主岗", "concurrent": "兼岗", "temporary": "借调", "acting": "代理"}[context.assignment_kind]},
                    "contexts": self.contexts(current, c=conn),
                    "roles": [{"id": r["role"]["id"], "name": r["role"]["name"], "source": r["source"]} for r in eff["roles"]],
                    "systems": eff["systems"], "grants": [g["pattern"] for g in eff["grants"]],
                    "delegated_in": eff["delegations"], "expired_bindings": eff["expired"],
                    "tenant": dict(tenant) if tenant else None}

    def bootstrap(self, principal, body, *, c=None):
        """Initialize the actual administrator's tenant, never import demonstration users."""
        with nullcontext(c) if c is not None else self.repo.transaction() as conn:
            membership_guard(self.repo.store, conn, principal.tenant_id, exclusive=True)
            current = self._principal(conn, principal)
            if current.role != "admin":
                raise PlatformError(403, "FORBIDDEN", "仅当前租户管理员可初始化组织")
            if self.repo.list(conn, "org_companies", current.tenant_id, limit=1):
                raise PlatformError(409, "ALREADY_INITIALIZED", "当前租户组织已初始化")
            company_name = str(body.get("company_name", "")).strip()
            if not company_name or len(company_name) > 200:
                raise PlatformError(422, "VALIDATION_FAILED", "请填写真实公司名称（1–200 字）")
            uid, tid = current.user_id, current.tenant_id
            company = self.repo.insert(conn, "org_companies", tid, {"name": company_name, "short": body.get("company_short") or company_name,
                "code": body.get("company_code") or "HQ", "kind": "group", "parent_id": None,
                "currency": "CNY", "region": body.get("region", ""), "tax_id": "", "active": True}, owner_id=uid)
            dept = self.repo.insert(conn, "org_departments", tid, {"name": body.get("department_name") or "平台管理部",
                "code": "PLATFORM", "company_id": company["id"], "parent_id": None, "head_user_id": uid,
                "kind": "department", "systems": ["core", "iam", "lowcode", "mdm", "ext"], "active": True}, owner_id=uid)
            position = self.repo.insert(conn, "org_positions", tid, {"name": "平台与安全管理员", "code": "PLATFORM_ADMIN",
                "company_id": company["id"], "dept_id": dept["id"], "grade": "", "reports_to": None,
                "roles": ["platform_admin", "security_admin"], "active": True}, owner_id=uid)
            self.repo.insert(conn, "org_profiles", tid, {"name": current.name, "email": current.email,
                "employee_no": str(body.get("employee_no") or ""), "status": "active", "title": position["name"],
                "color": "#3E63DD", "phone": "", "sso_subject": None, "joined_at": today()}, document_id=uid, owner_id=uid)
            assignment = self.repo.insert(conn, "org_assignments", tid, {"user_id": uid, "position_id": position["id"],
                "company_id": company["id"], "dept_id": dept["id"], "kind": "primary", "start": today(),
                "end": None, "status": "active", "reason": "真实租户首次组织初始化"}, owner_id=uid)
            self.repo.append_event(conn, tid, uid, "platform.organization.bootstrapped", company["id"],
                {"company_id": company["id"], "department_id": dept["id"], "position_id": position["id"],
                 "assignment_id": assignment["id"], "roles": position["roles"]}, company_id=company["id"], dept_id=dept["id"])
            return {"company": company, "department": dept, "position": position, "assignment": assignment}
