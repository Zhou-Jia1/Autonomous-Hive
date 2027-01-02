"""Transactional organization and IAM administration with current-user checks."""

from __future__ import annotations

from contextlib import nullcontext
from datetime import date
import re

from hive.store import Principal
from .authorization import AuthorizationService, ACCESS_RANK, ROLES, SCOPES, matches, sod_conflicts, condition
from .contracts import PlatformError
from .identity import IdentityService, active_period, now, today


def _error(message, code="VALIDATION_FAILED", status=422):
    raise PlatformError(status, code, message)


def _text(body, key, *, required=True, maximum=200):
    value = body.get(key)
    if value is None and not required: return None
    if not isinstance(value, str) or not value.strip() or len(value) > maximum:
        _error(f"{key} 须为 1–{maximum} 字的文本")
    return value.strip()


def _dates(start, end, *, maximum_days=None):
    try:
        a = date.fromisoformat(start)
        b = date.fromisoformat(end) if end else None
    except (TypeError, ValueError):
        _error("请输入有效的 YYYY-MM-DD 日期")
    if b and b < a: _error("结束日期早于开始日期")
    if maximum_days is not None and (b is None or (b - a).days > maximum_days): _error(f"期限不能超过 {maximum_days} 天")


class OrgService:
    def __init__(self, repo, identity=None, authorization=None):
        self.repo = repo
        self.identity = identity or IdentityService(repo)
        self.authorization = authorization or AuthorizationService(repo)

    def _audit(self, c, ctx, topic, row, detail=None):
        self.repo.append_event(c, ctx.tenant_id, ctx.user_id, topic, row["id"], detail or row,
                               company_id=row.get("company_id") or ctx.company_id,
                               dept_id=row.get("dept_id") or ctx.dept_id,
                               source_version=row.get("data_version"))
        self.repo.insert(c, "org_history", ctx.tenant_id,
                         {"at": now(), "actor": ctx.user_id, "change": topic, "detail": detail or row}, owner_id=ctx.user_id)

    def _user(self, c, tenant_id, user_id):
        if not isinstance(user_id, str) or not user_id: _error("人员不存在")
        principal, profile = self.identity.profile(c, Principal(user_id, tenant_id, "", ""))
        return principal, profile

    def _scope(self, c, ctx, company_id, dept_id=None):
        company = self.repo.get(c, "org_companies", ctx.tenant_id, company_id, missing_ok=True)
        dept = self.repo.get(c, "org_departments", ctx.tenant_id, dept_id, missing_ok=True) if dept_id else None
        if not company or not company.get("active", True): _error("公司不存在或已停用")
        if dept_id and (not dept or dept.get("company_id") != company_id or not dept.get("active", True)): _error("部门不属于该公司或已停用")
        return company, dept

    def _authorize_resource(self, c, ctx, permission, entity, company_id, dept_id=None):
        self.authorization.require(ctx, permission, {"entity": entity, "tenant_id": ctx.tenant_id,
            "company_id": company_id, "dept_id": dept_id, "owner_id": None, "scope": "department"}, c=c)

    def create_company(self, ctx, body, *, c=None):
        with nullcontext(c) if c is not None else self.repo.transaction() as conn:
            self.authorization.require(ctx, "iam.org:update", c=conn)
            allowed = {"name", "short", "code", "kind", "parent_id", "currency", "region", "tax_id", "reason"}
            if set(body) - allowed:
                _error("包含未知公司字段")
            name, code = _text(body, "name"), _text(body, "code", maximum=40)
            kind = body.get("kind", "subsidiary")
            if kind not in {"group", "subsidiary", "branch"}:
                _error("公司类型无效")
            parent_id = body.get("parent_id", ctx.company_id)
            if parent_id:
                self._scope(conn, ctx, parent_id)
                self._authorize_resource(conn, ctx, "iam.org:update", "iam.org", parent_id)
            else:
                eff = self.authorization.effective(ctx, c=conn)
                if not any(row["role"].get("scope") == "tenant" for row in eff["roles"]):
                    _error("新建独立公司须有租户级组织权限", "FORBIDDEN", 403)
            currency = body.get("currency", "CNY")
            if not isinstance(currency, str) or not re.fullmatch(r"[A-Z]{3}", currency):
                _error("本位币须为三位大写币种编码")
            self.repo.lock(conn, ctx.tenant_id, "organization:company-code:" + code.casefold())
            if any(row.get("code", "").casefold() == code.casefold()
                   for row in self.repo.scan(conn, "org_companies", ctx.tenant_id)):
                _error("公司编码已存在", "DUPLICATE_CODE", 409)
            result = self.repo.insert(conn, "org_companies", ctx.tenant_id,
                {"name": name, "short": body.get("short") or name, "code": code, "kind": kind,
                 "parent_id": parent_id, "currency": currency, "region": body.get("region", ""),
                 "tax_id": body.get("tax_id", ""), "active": True}, owner_id=ctx.user_id)
            self._audit(conn, ctx, "company_created", result)
            return result

    def create_position(self, ctx, body, *, c=None):
        with nullcontext(c) if c is not None else self.repo.transaction() as conn:
            self.authorization.require(ctx, "iam.org:update", c=conn)
            allowed = {"name", "code", "company_id", "dept_id", "grade", "reports_to", "roles", "reason"}
            if set(body) - allowed:
                _error("包含未知岗位字段")
            name, code = _text(body, "name"), _text(body, "code", maximum=40)
            _, dept = self._scope(conn, ctx, body.get("company_id"), body.get("dept_id"))
            if dept is None:
                _error("岗位必须属于有效部门")
            self._authorize_resource(conn, ctx, "iam.org:update", "iam.org", body["company_id"], dept["id"])
            roles = body.get("roles", [])
            catalogue = {row["id"]: row for row in self.authorization.catalogue(ctx.tenant_id, c=conn)}
            if not isinstance(roles, list) or any(not isinstance(role, str) or role not in catalogue for role in roles):
                _error("岗位包含未知角色")
            if roles:
                self.authorization.require(ctx, "iam.binding:create", c=conn)
            if any(catalogue[role].get("privileged") for role in roles):
                eff = self.authorization.effective(ctx, c=conn)
                if not any(row["role"]["id"] == "security_admin" for row in eff["roles"]):
                    _error("高权限岗位须由安全管理员配置", "PRIVILEGED_ROLE", 403)
            conflicts = sod_conflicts([pattern for role in roles for pattern in catalogue[role].get("perms", [])])
            if any(row["severity"] == "block" for row in conflicts):
                _error("岗位角色存在职责分离冲突", "SOD_CONFLICT", 409)
            reports_to = body.get("reports_to")
            if reports_to:
                manager = self.repo.get(conn, "org_positions", ctx.tenant_id, reports_to, missing_ok=True)
                if not manager or not manager.get("active", True) or manager["company_id"] != body["company_id"]:
                    _error("上级岗位须为同公司有效岗位")
            self.repo.lock(conn, ctx.tenant_id, "organization:position-code:" + body["company_id"] + ":" + code.casefold())
            if any(row.get("code", "").casefold() == code.casefold() and row.get("company_id") == body["company_id"]
                   for row in self.repo.scan(conn, "org_positions", ctx.tenant_id)):
                _error("当前公司岗位编码已存在", "DUPLICATE_CODE", 409)
            result = self.repo.insert(conn, "org_positions", ctx.tenant_id,
                {"name": name, "code": code, "company_id": body["company_id"], "dept_id": dept["id"],
                 "grade": body.get("grade", ""), "reports_to": reports_to,
                 "roles": list(dict.fromkeys(roles)), "active": True}, owner_id=ctx.user_id)
            self._audit(conn, ctx, "position_created", result)
            return result

    def snapshot(self, ctx, *, c=None):
        with nullcontext(c) if c is not None else self.repo.read() as conn:
            eff = self.authorization.effective(ctx, c=conn)
            can_org = self.authorization.decision(eff, "iam.org:read")["allowed"]
            can_bindings = self.authorization.decision(eff, "iam.binding:read")["allowed"]
            data = {key: self.repo.list(conn, collection, ctx.tenant_id) for key, collection in {
                "companies": "org_companies", "departments": "org_departments", "positions": "org_positions",
                "assignments": "org_assignments", "teams": "org_teams", "bindings": "iam_bindings", "delegations": "iam_delegations"}.items()}
            tenant = conn.execute("SELECT id,name FROM tenants WHERE id=?", (ctx.tenant_id,)).fetchone()
            data["tenant"] = dict(tenant) if tenant else None
            users = []
            profiles = {p["id"]: p for p in self.repo.list(conn, "org_profiles", ctx.tenant_id)}
            for row in conn.execute("SELECT id,tenant_id,name,email FROM users WHERE tenant_id=? ORDER BY name,id", (ctx.tenant_id,)):
                user = {**dict(row), **profiles.get(row["id"], {})}
                # Directory visibility does not reveal contact details or HR-sensitive fields.
                minimal = {key: user.get(key, "") for key in ("id", "tenant_id", "name", "title", "color", "employee_no", "status")}
                if row["id"] == ctx.user_id:
                    minimal.update({"email": row["email"], "phone": user.get("phone", "")})
                elif can_org:
                    minimal["email"] = self.authorization.mask(row["email"], {"type": "email"})
                    minimal["phone"] = self.authorization.mask(user.get("phone", ""), {"type": "phone"})
                users.append(minimal)
            data["users"] = users
            if not can_org:
                data["companies"] = [x for x in data["companies"] if x["id"] == ctx.company_id]
                data["departments"] = [x for x in data["departments"] if x["company_id"] == ctx.company_id]
                data["positions"] = [x for x in data["positions"] if x["company_id"] == ctx.company_id]
                data["assignments"] = [x for x in data["assignments"] if x["user_id"] == ctx.user_id]
                data["teams"] = [x for x in data["teams"] if any(m.get("user_id") == ctx.user_id for m in x.get("members", []))]
            if not can_bindings:
                data["bindings"] = [x for x in data["bindings"] if x["user_id"] == ctx.user_id]
                data["delegations"] = [x for x in data["delegations"] if ctx.user_id in {x["from_user_id"], x["to_user_id"]}]
            data["history"] = list(reversed(self.repo.list(conn, "org_history", ctx.tenant_id)[-100:])) if can_org else []
            return data

    def create_department(self, ctx, body, *, c=None):
        with nullcontext(c) if c is not None else self.repo.transaction() as conn:
            self.authorization.require(ctx, "iam.org:create", c=conn)
            name, code = _text(body, "name"), _text(body, "code", maximum=64)
            self._scope(conn, ctx, body.get("company_id"), body.get("parent_id"))
            self._authorize_resource(conn, ctx, "iam.org:create", "iam.org", body.get("company_id"), body.get("parent_id"))
            if any(d.get("code") == code for d in self.repo.list(conn, "org_departments", ctx.tenant_id)): _error("部门编码已存在", "DUPLICATE", 409)
            systems = body.get("systems", ["oa", "office", "mobile", "device"])
            if not isinstance(systems, list) or any(x not in {"core", "iam", "mdm", "lowcode", "oa", "hr", "crm", "shop", "erp", "mes", "sched", "fin", "pm", "svc", "office", "mobile", "device", "ext"} for x in systems): _error("系统访问清单无效")
            result = self.repo.insert(conn, "org_departments", ctx.tenant_id, {"name": name, "code": code,
                "company_id": body["company_id"], "parent_id": body.get("parent_id"), "head_user_id": None,
                "kind": "subdepartment" if body.get("parent_id") else "department", "systems": systems, "active": True}, owner_id=ctx.user_id)
            self._audit(conn, ctx, "department_created", result)
            return result

    def update_department(self, ctx, department_id, body, *, c=None):
        with nullcontext(c) if c is not None else self.repo.transaction() as conn:
            self.authorization.require(ctx, "iam.org:update", c=conn)
            old = self.repo.get(conn, "org_departments", ctx.tenant_id, department_id, lock=True)
            self._authorize_resource(conn, ctx, "iam.org:update", "iam.org", old.get("company_id"), old["id"])
            if set(body) - {"name", "systems", "head_user_id", "version", "data_version", "active"}: _error("包含不可修改的部门字段")
            changed = dict(old)
            if "name" in body: changed["name"] = _text(body, "name")
            if "head_user_id" in body:
                if body["head_user_id"]: self._user(conn, ctx.tenant_id, body["head_user_id"])
                changed["head_user_id"] = body["head_user_id"]
            if "systems" in body:
                if not isinstance(body["systems"], list) or any(not isinstance(x, str) for x in body["systems"]): _error("系统列表无效")
                changed["systems"] = body["systems"]
            if "active" in body:
                if not isinstance(body["active"], bool): _error("active 必须为布尔值")
                changed["active"] = body["active"]
            expected = body.get("data_version", body.get("version"))
            if not isinstance(expected, int): _error("修改部门须提供版本")
            result = self.repo.replace(conn, "org_departments", ctx.tenant_id, department_id, changed, expected_version=expected)
            self._audit(conn, ctx, "department_updated", result)
            return result

    def _all_patterns(self, c, ctx, user_id, *, added_roles=(), start=None, end=None):
        catalogue = {r["id"]: r for r in self.authorization.catalogue(ctx.tenant_id, c=c)}
        role_ids = set(added_roles)
        start, end = start or today(), end or "9999-12-31"
        def overlaps(row, start_key, end_key):
            return not row.get("revoked_at") and row.get("status") != "ended" and row.get(start_key, "9999") <= end and (row.get(end_key) or "9999-12-31") >= start
        for assignment in self.repo.list(c, "org_assignments", ctx.tenant_id):
            if assignment.get("user_id") == user_id and overlaps(assignment, "start", "end"):
                position = self.repo.get(c, "org_positions", ctx.tenant_id, assignment["position_id"], missing_ok=True)
                if position: role_ids.update(position.get("roles", []))
        for binding in self.repo.list(c, "iam_bindings", ctx.tenant_id):
            if binding.get("user_id") == user_id and overlaps(binding, "valid_from", "valid_to"): role_ids.add(binding["role_id"])
        patterns, seen = [], set()
        def expand(role_id):
            if role_id in seen or role_id not in catalogue: return
            seen.add(role_id)
            role = catalogue[role_id]
            patterns.extend(role.get("perms", []))
            for inherited in role.get("inherits", []): expand(inherited)
        for role_id in role_ids: expand(role_id)
        return patterns

    def _sod(self, c, ctx, user_id, roles, start, end):
        conflicts = sod_conflicts(self._all_patterns(c, ctx, user_id, added_roles=roles, start=start, end=end))
        blocked = [r for r in conflicts if r["severity"] == "block"]
        if blocked: raise PlatformError(409, "SOD_CONFLICT", "授权或任职违反职责分离规则", details={"conflicts": blocked})
        return [r for r in conflicts if r["severity"] == "warn"]

    def create_assignment(self, ctx, body, *, c=None):
        with nullcontext(c) if c is not None else self.repo.transaction() as conn:
            self.authorization.require(ctx, "iam.org:update", c=conn)
            _text(body, "reason", maximum=2000)
            self._user(conn, ctx.tenant_id, body.get("user_id"))
            position = self.repo.get(conn, "org_positions", ctx.tenant_id, body.get("position_id"), missing_ok=True)
            if not position or not position.get("active", True): _error("岗位不存在或已停用")
            self._scope(conn, ctx, position["company_id"], position["dept_id"])
            self._authorize_resource(conn, ctx, "iam.org:update", "iam.org", position["company_id"], position["dept_id"])
            kind = body.get("kind")
            if kind not in {"primary", "concurrent", "temporary", "acting"}: _error("任职类型无效")
            start, end = body.get("start"), body.get("end")
            _dates(start, end)
            if kind in {"temporary", "acting"} and not end: _error("借调和代理须指定结束日期")
            privileged = any(r.get("privileged") and r["id"] in position.get("roles", []) for r in self.authorization.catalogue(ctx.tenant_id, c=conn))
            if privileged:
                self.authorization.require(ctx, "iam.binding:create", c=conn)
                if body["user_id"] == ctx.user_id:
                    _error("不能给自己授予高权限岗位", "SELF_GRANT", 403)
            existing = self.repo.list(conn, "org_assignments", ctx.tenant_id)
            for a in existing:
                if a.get("user_id") == body["user_id"] and a.get("status") != "ended" and a.get("start", "9999") <= (end or "9999") and (a.get("end") or "9999") >= start:
                    if a.get("position_id") == position["id"] or (kind == "primary" and a.get("kind") == "primary"): _error("存在有效期重叠的任职", "ASSIGNMENT_OVERLAP", 409)
            # Organization administrators cannot bypass role-grant controls via positions.
            warnings = self._sod(conn, ctx, body["user_id"], position.get("roles", []), start, end)
            result = self.repo.insert(conn, "org_assignments", ctx.tenant_id, {"user_id": body["user_id"], "position_id": position["id"],
                "company_id": position["company_id"], "dept_id": position["dept_id"], "kind": kind, "start": start, "end": end,
                "status": "scheduled" if start > today() else "active", "reason": body["reason"]}, owner_id=ctx.user_id)
            self._audit(conn, ctx, "assignment_created", result)
            return {"assignment": result, "warnings": warnings}

    def end_assignment(self, ctx, assignment_id, body, *, c=None):
        with nullcontext(c) if c is not None else self.repo.transaction() as conn:
            self.authorization.require(ctx, "iam.org:update", c=conn)
            _text(body, "reason", maximum=2000)
            old = self.repo.get(conn, "org_assignments", ctx.tenant_id, assignment_id, lock=True)
            self._authorize_resource(conn, ctx, "iam.org:update", "iam.org", old.get("company_id"), old.get("dept_id"))
            if old.get("kind") == "primary": _error("主岗变更请走调动或离职流程", "PRIMARY_ASSIGNMENT", 409)
            result = self.repo.replace(conn, "org_assignments", ctx.tenant_id, assignment_id,
                {**old, "status": "ended", "end": today()}, expected_version=old["data_version"])
            self._audit(conn, ctx, "assignment_ended", result, {"id": assignment_id, "reason": body["reason"]})
            return result

    def create_role(self, ctx, body, *, c=None):
        with nullcontext(c) if c is not None else self.repo.transaction() as conn:
            self.authorization.require(ctx, "iam.role:create", c=conn)
            role_id, name = _text(body, "id"), _text(body, "name")
            if not re.fullmatch(r"[a-z][a-z0-9_]{2,40}", role_id): _error("角色标识需为小写字母开头，3–41 字")
            catalogue = self.authorization.catalogue(ctx.tenant_id, c=conn)
            if any(r["id"] == role_id for r in catalogue): _error("角色已存在", "DUPLICATE", 409)
            if body.get("scope") not in SCOPES: _error("数据范围无效")
            if not isinstance(body.get("perms"), list) or any(not isinstance(p, str) or not re.fullmatch(r"[a-zA-Z0-9_.*]+:[a-zA-Z0-9_*,]+", p) for p in body["perms"]): _error("权限列表无效")
            if not isinstance(body.get("systems"), list) or any(not isinstance(s, str) for s in body["systems"]): _error("系统列表无效")
            inherited = body.get("inherits", [])
            if not isinstance(inherited, list) or any(x not in {r["id"] for r in catalogue} for x in inherited): _error("继承角色不存在")
            fields = body.get("fields", {})
            if not isinstance(fields, dict) or any(v not in ACCESS_RANK for v in fields.values()): _error("字段访问设置无效")
            result = self.repo.insert(conn, "iam_roles", ctx.tenant_id, {"name": name, "description": body.get("description", ""),
                "perms": body["perms"], "scope": body["scope"], "systems": body["systems"], "inherits": inherited,
                "fields": fields, "scopes": body.get("scopes", {}), "builtin": False, "delegable": body.get("delegable", True),
                "privileged": any(p.startswith("iam.") or p.startswith("core.") or p.startswith("*:") for p in body["perms"]) or any(r.get("privileged") for r in catalogue if r["id"] in inherited)}, document_id=role_id, owner_id=ctx.user_id)
            self._audit(conn, ctx, "role_created", result)
            return result

    def create_binding(self, ctx, body, *, c=None):
        with nullcontext(c) if c is not None else self.repo.transaction() as conn:
            self.authorization.require(ctx, "iam.binding:create", c=conn)
            _text(body, "reason", maximum=2000)
            self._user(conn, ctx.tenant_id, body.get("user_id"))
            if body["user_id"] == ctx.user_id: _error("不能给自己授权（职责分离）", "SELF_GRANT", 403)
            role = next((r for r in self.authorization.catalogue(ctx.tenant_id, c=conn) if r["id"] == body.get("role_id")), None)
            if not role: _error("角色不存在")
            if role.get("privileged"):
                eff = self.authorization.effective(ctx, c=conn)
                if not any(r["role"]["id"] == "security_admin" for r in eff["roles"]): _error("高权限角色须安全管理员授权", "PRIVILEGED_ROLE", 403)
            if body.get("company_id"): self._scope(conn, ctx, body["company_id"], body.get("dept_id"))
            elif body.get("dept_id"): _error("部门授权须同时指定公司")
            self._authorize_resource(conn, ctx, "iam.binding:create", "iam.binding", body.get("company_id"), body.get("dept_id"))
            start, end = body.get("valid_from") or today(), body.get("valid_to")
            _dates(start, end)
            self._sod(conn, ctx, body["user_id"], [role["id"]], start, end)
            result = self.repo.insert(conn, "iam_bindings", ctx.tenant_id, {"user_id": body["user_id"], "role_id": role["id"],
                "company_id": body.get("company_id"), "dept_id": body.get("dept_id"), "source": "direct", "source_id": None,
                "valid_from": start, "valid_to": end, "revoked_at": None, "granted_by": ctx.user_id, "reason": body["reason"]}, owner_id=ctx.user_id)
            self._audit(conn, ctx, "role_granted", result)
            return result

    def revoke_binding(self, ctx, binding_id, body, *, c=None):
        with nullcontext(c) if c is not None else self.repo.transaction() as conn:
            self.authorization.require(ctx, "iam.binding:update", c=conn)
            _text(body, "reason", maximum=2000)
            old = self.repo.get(conn, "iam_bindings", ctx.tenant_id, binding_id, lock=True)
            self._authorize_resource(conn, ctx, "iam.binding:update", "iam.binding", old.get("company_id"), old.get("dept_id"))
            result = self.repo.replace(conn, "iam_bindings", ctx.tenant_id, binding_id,
                {**old, "revoked_at": now(), "revoked_by": ctx.user_id}, expected_version=old["data_version"])
            self._audit(conn, ctx, "role_revoked", result, {"id": binding_id, "reason": body["reason"]})
            return result

    def create_delegation(self, ctx, body, *, c=None):
        with nullcontext(c) if c is not None else self.repo.transaction() as conn:
            eff = self.authorization.effective(ctx, c=conn)
            _text(body, "reason", maximum=2000)
            self._user(conn, ctx.tenant_id, body.get("to_user_id"))
            if body["to_user_id"] == ctx.user_id: _error("不能委托给自己")
            _dates(body.get("start"), body.get("end"), maximum_days=90)
            permissions = body.get("permissions")
            if not isinstance(permissions, list) or not permissions or len(permissions) > 100 or any(not isinstance(p, str) for p in permissions): _error("请选择委托权限")
            if any(not self.authorization._delegable(eff, p) or not self.authorization.decision(eff, p)["allowed"] for p in permissions): _error("权限未持有、不可委托或来自他人委托", "CANNOT_DELEGATE", 403)
            target_contexts = self.identity.contexts(Principal(body["to_user_id"], ctx.tenant_id, "", ""), c=conn)
            if not any(x["company_id"] == ctx.company_id for x in target_contexts): _error("受托人须在委托公司有有效任职")
            conflicts = sod_conflicts(self._all_patterns(conn, ctx, body["to_user_id"], start=body["start"], end=body["end"]) + permissions)
            if any(r["severity"] == "block" for r in conflicts): raise PlatformError(409, "SOD_CONFLICT", "委托违反职责分离规则", details={"conflicts": conflicts})
            result = self.repo.insert(conn, "iam_delegations", ctx.tenant_id, {"from_user_id": ctx.user_id, "to_user_id": body["to_user_id"],
                "from_assignment_id": ctx.assignment_id, "permissions": list(dict.fromkeys(permissions)), "company_id": ctx.company_id,
                "start": body["start"], "end": body["end"], "reason": body["reason"], "created_at": now(), "revoked_at": None}, owner_id=ctx.user_id)
            self._audit(conn, ctx, "delegation_created", result)
            return result

    def revoke_delegation(self, ctx, delegation_id, body=None, *, c=None):
        with nullcontext(c) if c is not None else self.repo.transaction() as conn:
            self.authorization.effective(ctx, c=conn)
            old = self.repo.get(conn, "iam_delegations", ctx.tenant_id, delegation_id, lock=True)
            if old["from_user_id"] != ctx.user_id: self.authorization.require(ctx, "iam.delegation:update", c=conn)
            result = self.repo.replace(conn, "iam_delegations", ctx.tenant_id, delegation_id,
                {**old, "revoked_at": now(), "revoked_by": ctx.user_id}, expected_version=old["data_version"])
            self._audit(conn, ctx, "delegation_revoked", result)
            return result

    def field_rules(self, ctx, *, c=None):
        with nullcontext(c) if c is not None else self.repo.read() as conn:
            self.authorization.require(ctx, "iam.role:read", c=conn)
            stored = self.repo.get(conn, "iam_field_ruleset", ctx.tenant_id, "active", missing_ok=True)
            return stored["rules"] if stored else self.repo.list(conn, "iam_field_rules", ctx.tenant_id)

    def set_field_rules(self, ctx, body, *, c=None):
        with nullcontext(c) if c is not None else self.repo.transaction() as conn:
            self.authorization.require(ctx, "iam.role:update", c=conn)
            rules = body.get("rules")
            if not isinstance(rules, list) or len(rules) > 1000: _error("字段规则列表无效")
            catalogue = {r["id"] for r in self.authorization.catalogue(ctx.tenant_id, c=conn)}
            normalized = []
            for rule in rules:
                if not isinstance(rule, dict) or rule.get("access") not in ACCESS_RANK or rule.get("role_id") not in catalogue: _error("字段规则角色或访问级别无效")
                for key in ("entity", "field"): _text(rule, key)
                normalized.append(rule)
            # Repository intentionally has no physical delete: one versioned ruleset is authoritative.
            old = self.repo.get(conn, "iam_field_ruleset", ctx.tenant_id, "active", missing_ok=True)
            payload = {"rules": normalized}
            result = self.repo.replace(conn, "iam_field_ruleset", ctx.tenant_id, "active", payload, expected_version=old["data_version"]) if old else self.repo.insert(conn, "iam_field_ruleset", ctx.tenant_id, payload, document_id="active", owner_id=ctx.user_id)
            self._audit(conn, ctx, "field_rules_updated", result)
            return normalized

    def set_policy(self, ctx, policy_id, body, *, c=None):
        with nullcontext(c) if c is not None else self.repo.transaction() as conn:
            self.authorization.require(ctx, "iam.policy:update", c=conn)
            current = next((p for p in self.authorization.effective(ctx, c=conn)["policies"] if p["id"] == policy_id), None)
            if not current: _error("策略不存在", "NOT_FOUND", 404)
            if set(body) - {"enabled", "when", "message", "version", "data_version"}: _error("包含不可修改的策略字段")
            if "enabled" in body and not isinstance(body["enabled"], bool): _error("enabled 必须为布尔值")
            if "when" in body:
                _text(body, "when", maximum=2000)
                try: condition(body["when"], {"subject": {}, "resource": {}, "env": {}})
                except TypeError: pass  # Valid comparison with fields unavailable in this validation environment.
                except (ValueError, SyntaxError): _error("策略表达式无效")
            old = self.repo.get(conn, "iam_policies", ctx.tenant_id, policy_id, missing_ok=True)
            result = {**current, **{key: body[key] for key in ("enabled", "when", "message") if key in body}, "version": current.get("version", 0) + 1}
            result = self.repo.replace(conn, "iam_policies", ctx.tenant_id, policy_id, result, expected_version=old["data_version"]) if old else self.repo.insert(conn, "iam_policies", ctx.tenant_id, result, document_id=policy_id, owner_id=ctx.user_id)
            self._audit(conn, ctx, "policy_updated", result)
            return result

    def effective_preview(self, ctx, user_id=None, codes=None, *, c=None):
        with nullcontext(c) if c is not None else self.repo.read() as conn:
            if user_id and user_id != ctx.user_id:
                self.authorization.require(ctx, "iam.binding:read", c=conn)
                target = self.identity.resolve(Principal(user_id, ctx.tenant_id, "", ""), c=conn)
            else: target = ctx
            eff = self.authorization.effective(target, c=conn)
            return {"roles": eff["roles"], "grants": eff["grants"], "systems": eff["systems"], "expired": eff["expired"],
                    "decisions": [self.authorization.decision(eff, code) for code in codes or []]}
