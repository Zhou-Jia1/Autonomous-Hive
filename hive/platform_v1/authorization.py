"""Independent server authorization, scope evaluation and field projection."""

from __future__ import annotations

import ast
from contextlib import nullcontext
from dataclasses import asdict
from decimal import Decimal, InvalidOperation
from functools import cached_property, lru_cache
import json
from pathlib import Path
import re

from hive.store import Principal
from .contracts import PlatformError
from .identity import IdentityService, active_period, now, today

_CATALOGUE = json.loads(Path(__file__).with_name("authorization_catalogue.json").read_text(encoding="utf-8"))
ROLES, POLICIES, SOD_RULES = _CATALOGUE["roles"], _CATALOGUE["policies"], _CATALOGUE["sod"]
SCOPES = {"self": "本人", "department": "本部门", "department_tree": "本部门及下级", "company": "本公司及下属", "tenant": "全集团", "custom": "自定义"}
ACCESS_RANK = {"none": 0, "mask": 1, "read": 2, "write": 3}
SENSITIVE_DEFAULT = {"pii": "mask", "financial": "read", "payroll": "none", "confidential": "none", "credential": "none"}


def matches(pattern, code):
    if not isinstance(pattern, str) or not isinstance(code, str):
        return False
    pe, _, pa = pattern.partition(":")
    ce, _, ca = code.partition(":")
    entity_ok = (pe == "*" and ce not in {"menu", "ai"}) or pe == ce or (pe.endswith(".*") and ce.startswith(pe[:-1]))
    return bool(entity_ok and ((pa or "*") == "*" or ca in pa.split(",")))


def tree(rows, root):
    reached = {root}
    for _ in range(len(rows)):
        extra = {r["id"] for r in rows if r.get("parent_id") in reached}
        if extra <= reached:
            break
        reached |= extra
    return reached


@lru_cache(maxsize=128)
def _numeric_fields(entity):
    from . import catalog
    from .validation import NUMERIC_TYPES
    try:
        return tuple(f["key"] for f in catalog.definition(entity)["fields"] if f["type"] in NUMERIC_TYPES)
    except PlatformError:
        return ()


def _resource(record):
    # SQL documents serialize exact amounts as strings. Keep textual codes
    # textual, even when they look numeric, and never use binary floats.
    values = dict(record or {})
    for k in _numeric_fields(values.get("entity")):
        if values.get(k) is not None:
            value = Decimal(str(values[k]))
            if not value.is_finite():
                raise ValueError("non-finite policy value")
            values[k] = value
    return values


def condition(expression, scope):
    """Evaluate a small, bounded expression grammar; unsupported conditions deny."""
    source = expression.replace("&&", " and ").replace("||", " or ")
    source = source.replace("!==", "!=").replace("===", "==")
    source = re.sub(r"!(?!=)", " not ", source)
    source = re.sub(r"\btrue\b", "True", source)
    source = re.sub(r"\bfalse\b", "False", source)
    source = re.sub(r"\bnull\b", "None", source)
    if len(source) > 2000:
        raise ValueError("condition too long")
    root = ast.parse(source.strip(), mode="eval")
    if len(list(ast.walk(root))) > 120:
        raise ValueError("condition too complex")

    def visit(node):
        if isinstance(node, ast.Expression): return visit(node.body)
        if isinstance(node, ast.Constant):
            if isinstance(node.value, float):
                return Decimal(ast.get_source_segment(source.strip(), node))
            return node.value
        if isinstance(node, ast.Name) and node.id in scope: return scope[node.id]
        if isinstance(node, ast.Attribute):
            value = visit(node.value)
            return value.get(node.attr) if isinstance(value, dict) else None
        if isinstance(node, (ast.List, ast.Tuple)): return [visit(x) for x in node.elts]
        if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.Not): return not visit(node.operand)
        if isinstance(node, ast.BoolOp):
            values = [bool(visit(x)) for x in node.values]
            return all(values) if isinstance(node.op, ast.And) else any(values)
        if isinstance(node, ast.Compare):
            left = visit(node.left)
            for op, comparator in zip(node.ops, node.comparators):
                right = visit(comparator)
                if isinstance(op, ast.Eq): passed = left == right
                elif isinstance(op, ast.NotEq): passed = left != right
                elif isinstance(op, ast.Gt): passed = left > right
                elif isinstance(op, ast.GtE): passed = left >= right
                elif isinstance(op, ast.Lt): passed = left < right
                elif isinstance(op, ast.LtE): passed = left <= right
                elif isinstance(op, ast.In): passed = left in right
                elif isinstance(op, ast.NotIn): passed = left not in right
                else: raise ValueError("unsupported comparison")
                if not passed: return False
                left = right
            return True
        raise ValueError("unsupported condition")
    return bool(visit(root))


def sod_conflicts(patterns):
    return [r for r in SOD_RULES if any(matches(p, r["a"]) for p in patterns)
            and any(matches(p, r["b"]) for p in patterns)]


class ReadPermissions:
    """One identity and organization snapshot, owned by one read transaction.

    Only the matching *rules* are indexed. Policy conditions, ownership, shares
    and participants are still evaluated against each actual resource. No
    credentials, decisions or connections are cached on the service.
    """
    def __init__(self, auth, ctx, c):
        self.auth, self.ctx, self.c = auth, ctx, c
        self.eff = auth.effective(ctx, c=c)
        self._matches = {}

    def rules(self, permission):
        if permission not in self._matches:
            self._matches[permission] = self.auth._rules(self.eff, permission)
        return self._matches[permission]

    @cached_property
    def companies(self):
        return tree(self.auth.repo.list(self.c, "org_companies", self.ctx.tenant_id), self.ctx.company_id)

    @cached_property
    def departments(self):
        return tree(self.auth.repo.list(self.c, "org_departments", self.ctx.tenant_id), self.ctx.dept_id)

    @cached_property
    def projects(self):
        return {team["project_code"] for team in self.auth.repo.list(self.c, "org_teams", self.ctx.tenant_id)
                if team.get("project_code") and (team.get("valid_to") or "9999") >= today()
                and any(m.get("user_id") == self.ctx.user_id for m in team.get("members", []))}

    def require(self, permission):
        self.auth._check(self.eff, permission)

    def visible(self, record, action="read"):
        return (not record.get("deleted_at")
                and self.auth._visible(self.eff, record, action, c=self.c, index=self))

    def project(self, entity, record):
        return self.auth._project(self.eff, entity, record)


class AuthorizationService:
    def __init__(self, repo):
        self.repo = repo
        self.identity = IdentityService(repo)

    def catalogue(self, tenant_id, *, c):
        return ROLES + self.repo.list(c, "iam_roles", tenant_id)

    def effective(self, ctx, *, c=None, with_delegations=True):
        with nullcontext(c) if c is not None else self.repo.read() as conn:
            self.identity.validate_context(ctx, c=conn)
            tenant_id = ctx.tenant_id
            catalogue = {r["id"]: r for r in self.catalogue(tenant_id, c=conn)}
            position = self.repo.get(conn, "org_positions", tenant_id, ctx.position_id)
            dept = self.repo.get(conn, "org_departments", tenant_id, ctx.dept_id)
            company = self.repo.get(conn, "org_companies", tenant_id, ctx.company_id)
            assignment = self.repo.get(conn, "org_assignments", tenant_id, ctx.assignment_id)
            roles, grants, expired, tenant_wide = [], [], [], set()

            def expand(role_id, source, seen=None):
                seen = set() if seen is None else seen
                if role_id in seen or role_id not in catalogue: return
                seen.add(role_id)
                role = catalogue[role_id]
                roles.append({"role": role, "source": {**source, "role_id": role_id}})
                for parent in role.get("inherits", []):
                    expand(parent, {**source, "kind": "inherited", "label": f"继承自 {role['name']}", "ref": source.get("ref")}, seen)

            for role_id in position.get("roles", []):
                expand(role_id, {"kind": "position", "label": f"岗位：{position['name']}", "ref": assignment["id"], "until": assignment.get("end")})
            for binding in self.repo.list(conn, "iam_bindings", tenant_id):
                if binding.get("user_id") != ctx.user_id: continue
                if binding.get("company_id") and binding["company_id"] != ctx.company_id: continue
                if binding.get("dept_id") and binding["dept_id"] != ctx.dept_id: continue
                if not active_period(binding, "valid_from", "valid_to"):
                    if not binding.get("revoked_at") and (binding.get("valid_to") or "9999") < today(): expired.append(binding)
                    continue
                before = len(roles)
                expand(binding["role_id"], {"kind": "direct", "label": f"直接授权：{binding.get('reason', '')}", "ref": binding["id"], "until": binding.get("valid_to"), "company_id": binding.get("company_id"), "dept_id": binding.get("dept_id")})
                if not binding.get("company_id") and not binding.get("dept_id"):
                    tenant_wide.update(r["role"]["id"] for r in roles[before:])
            for row in roles:
                grants.extend({"pattern": p, "source": row["source"]} for p in row["role"].get("perms", []))
            systems = sorted({s for r in roles for s in r["role"].get("systems", [])
                              if s in dept.get("systems", []) or r["role"]["id"] in tenant_wide})
            delegations = []
            if with_delegations:
                for delegation in self.repo.list(conn, "iam_delegations", tenant_id):
                    if delegation.get("to_user_id") != ctx.user_id or not active_period(delegation): continue
                    if delegation.get("company_id") != ctx.company_id: continue
                    try:
                        source_principal = Principal(delegation["from_user_id"], tenant_id, "", "")
                        source_context = self.identity.resolve(source_principal, delegation.get("from_assignment_id"), c=conn)
                        if source_context.company_id != ctx.company_id: continue
                        source_eff = self.effective(source_context, c=conn, with_delegations=False)
                    except PlatformError:
                        continue
                    held = [p for p in delegation.get("permissions", []) if self._delegable(source_eff, p)]
                    if not held: continue
                    delegations.append(delegation)
                    for permission in held:
                        grants.append({"pattern": permission, "source": {"kind": "delegation", "label": delegation["reason"],
                            "until": delegation["end"], "ref": delegation["id"], "on_behalf_of": delegation["from_user_id"]}})
                        system = permission.split(":")[0].split(".")[0]
                        if system in dept.get("systems", []) and system not in systems: systems.append(system)
            ruleset = self.repo.get(conn, "iam_field_ruleset", tenant_id, "active", missing_ok=True)
            rules = ruleset["rules"] if ruleset else self.repo.list(conn, "iam_field_rules", tenant_id)
            overridden = {p["id"]: p for p in self.repo.list(conn, "iam_policies", tenant_id)}
            policies = [{**p, **overridden.pop(p["id"], {})} for p in POLICIES] + list(overridden.values())
            return {"ctx": ctx, "company": company, "dept": dept, "position": position,
                    "roles": roles, "grants": grants, "systems": sorted(systems), "expired": expired,
                    "delegations": delegations, "field_rules": rules, "policies": policies}

    @staticmethod
    def _delegable(eff, permission):
        # Delegation input must be a concrete action; wildcard expansion could amplify authority.
        return "*" not in permission and "," not in permission and any(
            row["role"].get("delegable", True) and any(matches(p, permission) for p in row["role"].get("perms", []))
            for row in eff["roles"])

    @staticmethod
    def _rules(eff, permission):
        hits = [g for g in eff["grants"] if matches(g["pattern"], permission)]
        policies = [p for p in eff["policies"] if p.get("enabled")
                    and any(matches(pattern, permission) for pattern in p.get("applies", []))]
        return hits, policies

    def decision(self, eff, permission, record=None, *, via="user", index=None):
        entity, _, action = permission.partition(":")
        system = entity.split(".")[0]
        if system == "lc": system = "lowcode"
        if entity == "menu": system = action
        hits, policies = index.rules(permission) if index else self._rules(eff, permission)
        reason, policy_id = "已授权", None
        allowed = bool(hits)
        if ("." in entity or entity == "menu") and system not in eff["systems"]:
            allowed, reason = False, "当前部门未开通该系统"
        elif not hits:
            reason = f"缺少权限 {permission}"
        if allowed and policies:
            subject = {**asdict(eff["ctx"]), "dept_code": eff["dept"].get("code", ""),
                       "roles": [r["role"]["id"] for r in eff["roles"]]}
            for policy in policies:
                try:
                    applied = condition(policy["when"], {"subject": subject, "resource": _resource(record),
                        "env": {"device": eff["ctx"].device, "via": via, "now": now()}})
                except (ValueError, TypeError, KeyError, SyntaxError, InvalidOperation):
                    applied = True
                if not applied: continue
                if policy["effect"] == "deny" or not any(matches(g["pattern"], policy.get("require", "")) for g in eff["grants"]):
                    allowed, reason, policy_id = False, policy["message"], policy["id"]
                    break
        direct = any(h["source"]["kind"] != "delegation" for h in hits)
        return {"allowed": allowed, "code": permission, "reason": reason, "sources": [h["source"] for h in hits],
                "policy": policy_id, "on_behalf_of": None if direct else next((h["source"].get("on_behalf_of") for h in hits), None)}

    def _check(self, eff, permission, record=None, via="user"):
        decision = self.decision(eff, permission, record, via=via)
        if not decision["allowed"]:
            raise PlatformError(403, "POLICY_DENIED" if decision["policy"] else "FORBIDDEN", decision["reason"],
                                details={"permission": permission, "policy": decision["policy"]})
        return decision

    def require(self, ctx, permission, record=None, *, c=None, via="user"):
        with nullcontext(c) if c is not None else self.repo.read() as conn:
            eff = self.effective(ctx, c=conn)
            decision = self._check(eff, permission, record, via)
            if record is not None and not self._visible(eff, record, permission.split(":")[-1], c=conn):
                raise PlatformError(404, "NOT_FOUND", "记录不存在")
            return decision

    def _visible(self, eff, record, action, *, c, index=None):
        ctx = eff["ctx"]
        if record.get("tenant_id") != ctx.tenant_id: return False
        permission = f"{record.get('entity', '')}:{action}"
        if not self.decision(eff, permission, record, index=index)["allowed"]: return False
        # A person can have several assignments. Ownership belongs to the
        # assignment's organization; broader visibility needs an actual grant.
        if (record.get("owner_id") == ctx.user_id and record.get("company_id") == ctx.company_id
                and record.get("dept_id") == ctx.dept_id):
            return True
        read_only = action in {"read", "export", "print"}
        if record.get("scope") != "private":
            company_ids = index.companies if index else tree(self.repo.list(c, "org_companies", ctx.tenant_id), ctx.company_id)
            dept_ids = index.departments if index else tree(self.repo.list(c, "org_departments", ctx.tenant_id), ctx.dept_id)
            for row in eff["roles"]:
                role = row["role"]
                if not any(matches(p, permission) for p in role.get("perms", [])): continue
                scope = role.get("scope", "self")
                for pattern, override in role.get("scopes", {}).items():
                    if matches(f"{pattern}:*", permission): scope = override
                # A binding's explicit organization boundary also limits a tenant-scoped role.
                source = row["source"]
                if source.get("company_id") and record.get("company_id") != source["company_id"]: continue
                if source.get("dept_id") and record.get("dept_id") != source["dept_id"]: continue
                if scope == "tenant": return True
                if scope == "company" and record.get("company_id") in company_ids: return True
                if scope == "department_tree" and record.get("company_id") == ctx.company_id and record.get("dept_id") in dept_ids: return True
                if scope == "department" and record.get("company_id") == ctx.company_id and record.get("dept_id") == ctx.dept_id: return True
                if read_only and record.get("scope") == "company" and record.get("company_id") in company_ids: return True
                if read_only and record.get("scope") == "tenant": return True
            if any(g["source"]["kind"] == "delegation" and matches(g["pattern"], permission) for g in eff["grants"]) and record.get("company_id") == ctx.company_id: return True
        # Company-wide project codes and role names can repeat across companies.
        # A group or tenant entitlement was already evaluated above.
        if record.get("company_id") != ctx.company_id:
            return False
        for share in record.get("shares", []):
            if share.get("revoked_at") or (share.get("expires_at") or "9999") < today(): continue
            target = share.get("to", {})
            targets = {"user": [ctx.user_id], "department": [ctx.dept_id], "company": [ctx.company_id], "role": [r["role"]["id"] for r in eff["roles"]]}
            if target.get("id") in targets.get(target.get("type"), []) and (read_only or share.get("access") == "edit"): return True
        if read_only and ctx.user_id in record.get("participants", []): return True
        if read_only and index:
            return record.get("project_code") in index.projects or record.get("code") in index.projects
        if read_only:
            for team in self.repo.list(c, "org_teams", ctx.tenant_id):
                if team.get("valid_to") and team["valid_to"] < today(): continue
                if any(m.get("user_id") == ctx.user_id for m in team.get("members", [])) and team.get("project_code") and team["project_code"] in {record.get("project_code"), record.get("code")}: return True
        return False

    def visible(self, ctx, record, action="read", *, c=None):
        with nullcontext(c) if c is not None else self.repo.read() as conn:
            return self._visible(self.effective(ctx, c=conn), record, action, c=conn)

    def field_access(self, ctx, entity, field, *, c=None, eff=None):
        effective = eff or self.effective(ctx, c=c)
        key = entity.get("key", entity.get("entity", ""))
        roles = {row["role"]["id"] for row in effective["roles"]}
        rules = [r["access"] for r in effective["field_rules"] if r.get("entity") == key and r.get("field") == field["key"] and r.get("role_id") in roles]
        if rules: return max(rules, key=lambda x: ACCESS_RANK[x])
        sensitive = field.get("sensitive")
        if not sensitive: return "write"
        accesses = [SENSITIVE_DEFAULT.get(sensitive, "none")] + [r["role"].get("fields", {}).get(sensitive, "none") for r in effective["roles"]]
        return max(accesses, key=lambda x: ACCESS_RANK[x])

    @staticmethod
    def mask(value, field):
        if value is None or value == "": return value
        value = str(value)
        if field.get("type") == "phone": return f"{value[:3]}****{value[-4:]}" if len(value) > 7 else "****"
        if field.get("type") == "email": return value[:1] + "***@" + value.partition("@")[2]
        if field.get("type") in {"money", "number", "int", "qty", "rate"}: return "***"
        return value[:2] + "******" + value[-2:] if len(value) > 4 else "****"

    def project(self, ctx, entity, record, *, c=None):
        return self._project(self.effective(ctx, c=c), entity, record)

    def _project(self, eff, entity, record):
        ctx = eff["ctx"]
        result, access_map = dict(record), {}
        for field in entity.get("fields", []):
            access = self.field_access(ctx, entity, field, eff=eff)
            access_map[field["key"]] = access
            if access == "none": result.pop(field["key"], None)
            elif access == "mask" and field["key"] in result: result[field["key"]] = self.mask(result[field["key"]], field)
        lines = entity.get("lines") or {}
        if lines and isinstance(record.get("lines"), list):
            result["lines"] = []
            for line in record["lines"]:
                copy = dict(line)
                for field in lines.get("fields", []):
                    access = self.field_access(ctx, entity, field, eff=eff)
                    if access == "none": copy.pop(field["key"], None)
                    elif access == "mask" and field["key"] in copy: copy[field["key"]] = self.mask(copy[field["key"]], field)
                result["lines"].append(copy)
        if entity.get("key") == "fin.receipt":
            result.pop("released_amount", None)  # Only the scoped /refunds endpoint projects this balance.
        if entity.get("key") == "fin.ar_invoice" and any(
                access_map.get(k) not in {"read", "write"} for k in ("total", "open_amount", "paid_amount")):
            result.pop("credited_amount", None)
        if entity.get("key") == "fin.period" and "close_checks" in record:
            # A period reader may not have access to everything that contributed
            # to its totals. This applies to history and command replays as well.
            from .finance_ledger import visible_checks
            checks = (visible_checks(self, eff, record, record["close_checks"])
                      if access_map.get("close_checks") in {"read", "write"} else None)
            if checks is None:
                result.pop("close_checks", None)
                access_map["close_checks"] = "none"
            else:
                result["close_checks"] = checks
        result["_access"] = access_map
        return result

    def writable(self, ctx, entity, values, record=None, *, c=None):
        eff = self.effective(ctx, c=c)
        denied = []
        for field in entity.get("fields", []):
            if field["key"] in values and self.field_access(ctx, entity, field, eff=eff) != "write": denied.append(field["key"])
        for field in (entity.get("lines") or {}).get("fields", []):
            if any(field["key"] in line for line in values.get("lines", [])) and self.field_access(ctx, entity, field, eff=eff) != "write": denied.append("lines." + field["key"])
        if denied:
            raise PlatformError(403, "FIELD_FORBIDDEN", "部分字段无写入权限", fields=[{"field": field, "message": "无写入权限"} for field in denied])
        return True

    def roles(self, ctx, *, c=None):
        with nullcontext(c) if c is not None else self.repo.read() as conn:
            eff = self.effective(ctx, c=conn)
            return {"roles": self.catalogue(ctx.tenant_id, c=conn), "policies": eff["policies"], "sod": SOD_RULES, "scopes": SCOPES}
