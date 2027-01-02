"""Real SQLite admission, organization, scope and field-control regressions."""

from dataclasses import replace
from pathlib import Path
import uuid

import pytest

from hive.auth import Auth
from hive.store import Principal, Store
from hive.platform_v1.authorization import AuthorizationService, condition
from hive.platform_v1.contracts import PlatformError
from hive.platform_v1.identity import IdentityService, today
from hive.platform_v1.org_service import OrgService
from hive.platform_v1.persistence import PlatformRepository


@pytest.fixture
def platform(tmp_path):
    store = Store(tmp_path / "data")
    auth = Auth(store)
    admin, _ = auth.register("admin@platform-identity.test", "identity password long", "实际管理员")
    member, _ = auth.register("member@platform-identity.test", "identity password long", "实际员工", invite_token=auth.invite(admin))
    other, _ = auth.register("other@platform-identity.test", "identity password long", "外部租户")
    repo = PlatformRepository(store)
    identity, authorization = IdentityService(repo), AuthorizationService(repo)
    bootstrap = identity.bootstrap(admin, {"company_name": "实际测试公司"})
    ctx = identity.resolve(admin)
    return repo, auth, identity, authorization, OrgService(repo), admin, member, other, ctx, bootstrap


def provision(platform, user, roles, *, company=None, dept=None, kind="primary", start="2020-01-01", end=None, code=None):
    repo, _, identity, _, _, _, _, _, ctx, base = platform
    company = company or base["company"]
    dept = dept or base["department"]
    with repo.transaction() as c:
        position = repo.insert(c, "org_positions", ctx.tenant_id, {"name": "实际岗位", "code": code or uuid.uuid4().hex,
            "company_id": company["id"], "dept_id": dept["id"], "roles": roles, "active": True, "reports_to": None})
        assignment = repo.insert(c, "org_assignments", ctx.tenant_id, {"user_id": user.user_id,
            "position_id": position["id"], "company_id": company["id"], "dept_id": dept["id"],
            "kind": kind, "start": start, "end": end, "status": "active"})
    return assignment, position


def record(ctx, *, entity="oa.event", owner="someone-else", company=None, dept=None, scope="department"):
    return {"id": uuid.uuid4().hex, "entity": entity, "tenant_id": ctx.tenant_id, "owner_id": owner,
            "company_id": company or ctx.company_id, "dept_id": dept or ctx.dept_id, "scope": scope}


def assert_code(code, function, *args, **kwargs):
    with pytest.raises(PlatformError) as error:
        function(*args, **kwargs)
    assert error.value.code == code
    return error.value


def test_bootstrap_uses_real_users_and_has_no_business_superuser(platform):
    repo, _, identity, authorization, _, admin, _, _, ctx, _ = platform
    me = identity.me(admin)
    assert set(r["id"] for r in me["roles"]) == {"platform_admin", "security_admin"}
    assert_code("FORBIDDEN", authorization.require, ctx, "fin.payment:execute")
    assert_code("FORBIDDEN", authorization.require, ctx, "hr.employee:update")
    assert_code("ALREADY_INITIALIZED", identity.bootstrap, admin, {"company_name": "重复公司"})
    with repo.read() as c:
        assert c.execute("SELECT count(*) FROM users").fetchone()[0] == 3
        assert len(repo.list(c, "org_profiles", ctx.tenant_id)) == 1
        assert c.execute("SELECT count(*) FROM platform_events WHERE tenant_id=?", (ctx.tenant_id,)).fetchone()[0] == 1
    reopened = IdentityService(PlatformRepository(Store(repo.store.data_dir)))
    assert reopened.resolve(admin).assignment_id == ctx.assignment_id


def test_current_principal_and_owned_assignment_required(platform):
    _, _, identity, _, _, admin, member, other, ctx, _ = platform
    assert identity.contexts(member) == []
    assert_code("ASSIGNMENT_REQUIRED", identity.resolve, member)
    assert_code("ASSIGNMENT_INVALID", identity.resolve, member, ctx.assignment_id)
    forged = Principal(member.user_id, member.tenant_id, "伪造管理员", "", "admin")
    assert_code("FORBIDDEN", identity.bootstrap, forged, {"company_name": "不能初始化"})
    assert_code("UNAUTHENTICATED", identity.resolve, Principal(other.user_id, admin.tenant_id, "", ""))


def test_future_and_expired_assignment_are_unselectable(platform):
    _, _, identity, _, _, _, member, _, _, _ = platform
    expired, _ = provision(platform, member, ["employee"], end="2001-01-01")
    future, _ = provision(platform, member, ["employee"], start="2099-01-01")
    assert identity.contexts(member) == []
    for assignment in (expired, future):
        assert_code("ASSIGNMENT_INVALID", identity.resolve, member, assignment["id"])


def test_stale_assignment_and_suspended_account_rechecked_same_transaction(platform):
    repo, auth, identity, authorization, _, admin, member, _, admin_ctx, _ = platform
    with repo.transaction() as c:
        dept = repo.get(c, "org_departments", admin_ctx.tenant_id, admin_ctx.dept_id)
        repo.replace(c, "org_departments", admin_ctx.tenant_id, dept["id"],
                     {**dept, "systems": [*dept["systems"], "oa"]}, expected_version=dept["data_version"])
    assignment, _ = provision(platform, member, ["employee"], kind="concurrent")
    ctx = identity.resolve(member)
    with repo.transaction() as c:
        authorization.require(ctx, "oa.event:create", c=c)
        repo.replace(c, "org_assignments", ctx.tenant_id, assignment["id"], {**assignment, "status": "ended"}, expected_version=assignment["data_version"])
        assert_code("ASSIGNMENT_INVALID", authorization.require, ctx, "oa.event:create", c=c)
    provision(platform, member, ["employee"])
    ctx = identity.resolve(member)
    auth.set_member_status(admin, member.user_id, {"enabled": False, "version": 0, "reason": "停用测试"})
    assert_code("UNAUTHENTICATED", authorization.require, ctx, "oa.event:create")


def test_platform_header_fields_cannot_change_assignment_context(platform):
    _, _, identity, authorization, _, _, member, _, _, _ = platform
    provision(platform, member, ["employee"])
    ctx = identity.resolve(member)
    assert_code("ASSIGNMENT_INVALID", authorization.require, replace(ctx, company_id="forged-company"), "oa.event:create")


def test_role_inheritance_scope_and_company_walls(platform):
    repo, _, identity, authorization, _, _, member, _, admin_ctx, base = platform
    with repo.transaction() as c:
        dept = repo.get(c, "org_departments", admin_ctx.tenant_id, base["department"]["id"])
        repo.replace(c, "org_departments", admin_ctx.tenant_id, dept["id"], {**dept, "systems": ["oa", "crm", "erp", "mdm"]}, expected_version=dept["data_version"])
    provision(platform, member, ["sales_manager"])
    ctx = identity.resolve(member)
    eff = authorization.effective(ctx)
    assert {r["role"]["id"] for r in eff["roles"]} == {"sales_manager", "sales_rep"}
    own_dept = record(ctx, entity="crm.opportunity")
    assert authorization.visible(ctx, own_dept)
    assert not authorization.visible(ctx, {**own_dept, "company_id": "other-company"})
    assert not authorization.visible(ctx, {**own_dept, "tenant_id": "other-tenant", "owner_id": ctx.user_id})
    assert not authorization.visible(ctx, {**own_dept, "company_id": "other-company",
                                          "owner_id": ctx.user_id, "participants": [ctx.user_id]})
    assert not authorization.visible(ctx, {**own_dept, "owner_id": ctx.user_id, "dept_id": "other-dept"})
    assert authorization.visible(ctx, {**own_dept, "owner_id": ctx.user_id})
    assert not authorization.visible(ctx, {**own_dept, "dept_id": "other-dept"})
    assert authorization.visible(ctx, {**own_dept, "scope": "company", "dept_id": "other-dept"})
    assert not authorization.visible(ctx, {**own_dept, "scope": "company", "dept_id": "other-dept"}, "update")


def test_company_and_department_scoped_bindings_do_not_become_tenant_authority(platform):
    repo, _, identity, authorization, org, _, member, _, admin_ctx, _ = platform
    provision(platform, member, ["employee"])
    org.create_binding(admin_ctx, {"user_id": member.user_id, "role_id": "auditor", "company_id": admin_ctx.company_id,
                                  "dept_id": admin_ctx.dept_id, "reason": "本公司审计"})
    ctx = identity.resolve(member)
    # employee intentionally has tenant-wide read access to shared material
    # masters. Use a permission supplied only by the scoped auditor binding.
    rec = record(ctx, entity="core.dictionary")
    assert authorization.visible(ctx, rec)
    assert not authorization.visible(ctx, {**rec, "company_id": "outside-company"})


def test_mobile_export_and_closed_period_policies(platform):
    repo, _, identity, authorization, _, _, member, _, ctx, _ = platform
    with repo.transaction() as c:
        dept = repo.get(c, "org_departments", ctx.tenant_id, ctx.dept_id)
        repo.replace(c, "org_departments", ctx.tenant_id, ctx.dept_id, {**dept, "systems": ["fin"]}, expected_version=dept["data_version"])
    provision(platform, member, ["gl_accountant"])
    ctx = identity.resolve(member)
    assert_code("POLICY_DENIED", authorization.require, replace(ctx, device="mobile"), "fin.voucher:export")
    rec = record(ctx, entity="fin.voucher", owner=member.user_id)
    assert_code("POLICY_DENIED", authorization.require, ctx, "fin.voucher:post", {**rec, "period_status": "closed"})


def test_custom_inherited_role_and_field_rules_are_independently_enforced(platform):
    repo, _, identity, authorization, org, _, member, _, admin_ctx, _ = platform
    custom = org.create_role(admin_ctx, {"id": "directory_reader", "name": "目录角色", "scope": "self",
        "perms": ["oa.event:read,create"], "systems": ["oa"], "inherits": ["employee"]})
    provision(platform, member, [custom["id"]])
    with repo.transaction() as c:
        dept = repo.get(c, "org_departments", admin_ctx.tenant_id, admin_ctx.dept_id)
        repo.replace(c, "org_departments", admin_ctx.tenant_id, dept["id"], {**dept, "systems": dept["systems"] + ["oa"]}, expected_version=dept["data_version"])
    ctx = identity.resolve(member)
    entity = {"key": "oa.event", "fields": [{"key": "phone", "sensitive": "pii", "type": "phone"}, {"key": "salary", "sensitive": "payroll", "type": "money"}],
              "lines": {"fields": [{"key": "secret", "sensitive": "credential"}]}}
    rec = record(ctx, owner=member.user_id)
    projected = authorization.project(ctx, entity, {**rec, "phone": "00000005678", "salary": "100", "lines": [{"secret": "bad"}]})
    assert projected["phone"] == "000****5678" and "salary" not in projected and "secret" not in projected["lines"][0]
    assert_code("FIELD_FORBIDDEN", authorization.writable, ctx, entity, {"salary": "999"})
    org.set_field_rules(admin_ctx, {"rules": [{"entity": "oa.event", "field": "phone", "role_id": "employee", "access": "none"}]})
    assert "phone" not in authorization.project(ctx, entity, {**rec, "phone": "00000005678"})
    assert org.field_rules(admin_ctx)[0]["access"] == "none"


def test_sod_self_grant_and_privileged_assignment_cannot_be_bypassed(platform):
    _, _, _, _, org, admin, member, _, ctx, base = platform
    assert_code("SELF_GRANT", org.create_binding, ctx, {"user_id": admin.user_id, "role_id": "auditor", "reason": "自授权"})
    provision(platform, member, ["cashier"])
    assert_code("SOD_CONFLICT", org.create_binding, ctx, {"user_id": member.user_id, "role_id": "ap_accountant", "reason": "测试职责分离"})
    assert_code("SELF_GRANT", org.create_assignment, ctx, {"user_id": admin.user_id, "position_id": base["position"]["id"],
        "kind": "concurrent", "start": "2098-01-01", "end": "2099-01-01", "reason": "不能自授"})


def test_delegation_cannot_redelegate_and_source_revocation_takes_effect(platform):
    repo, auth, identity, authorization, org, admin, member, _, admin_ctx, _ = platform
    third, _ = auth.register("third@platform-identity.test", "identity password long", "第三员工", invite_token=auth.invite(admin))
    provision(platform, member, ["employee"])
    provision(platform, third, ["employee"])
    binding = org.create_binding(admin_ctx, {"user_id": member.user_id, "role_id": "admin_officer", "company_id": admin_ctx.company_id, "reason": "行政授权"})
    with repo.transaction() as c:
        dept = repo.get(c, "org_departments", admin_ctx.tenant_id, admin_ctx.dept_id)
        repo.replace(c, "org_departments", admin_ctx.tenant_id, dept["id"], {**dept, "systems": dept["systems"] + ["oa"]}, expected_version=dept["data_version"])
    sender, target = identity.resolve(member), identity.resolve(third)
    delegation = org.create_delegation(sender, {"to_user_id": third.user_id, "permissions": ["oa.notice:approve"], "start": today(), "end": today(), "reason": "实际短期委托"})
    decision = authorization.require(target, "oa.notice:approve")
    assert decision["on_behalf_of"] == member.user_id
    assert_code("CANNOT_DELEGATE", org.create_delegation, target, {"to_user_id": admin.user_id, "permissions": ["oa.notice:approve"], "start": today(), "end": today(), "reason": "不可再委托"})
    org.revoke_binding(admin_ctx, binding["id"], {"reason": "即时撤权"})
    assert_code("FORBIDDEN", authorization.require, target, "oa.notice:approve")
    assert delegation["from_assignment_id"] == sender.assignment_id


def test_department_mutations_validate_tenant_and_cas_and_emit_atomic_history(platform):
    repo, _, _, _, org, _, _, _, ctx, _ = platform
    created = org.create_department(ctx, {"name": "真实部门", "code": "OPS", "company_id": ctx.company_id})
    assert_code("VERSION_CONFLICT", org.update_department, ctx, created["id"], {"name": "过期更新", "version": 99})
    updated = org.update_department(ctx, created["id"], {"name": "部门更新", "version": created["data_version"]})
    assert updated["name"] == "部门更新"
    assert_code("VALIDATION_FAILED", org.create_department, ctx, {"name": "越权部门", "code": "BAD", "company_id": "foreign-company"})
    with repo.read() as c:
        assert len(repo.list(c, "org_history", ctx.tenant_id)) == 2
        events = c.execute("SELECT count(*) FROM platform_events WHERE tenant_id=?", (ctx.tenant_id,)).fetchone()[0]
        assert events == 3


def test_policy_expression_has_no_arbitrary_execution_and_invalid_policy_fails_closed(platform):
    assert condition("env.device == 'mobile' && subject.assignment_kind != 'primary'", {"env": {"device": "mobile"}, "subject": {"assignment_kind": "acting"}})
    with pytest.raises(ValueError): condition("__import__('os').system('echo no')", {})
    repo, _, _, authorization, _, _, _, _, ctx, _ = platform
    with repo.transaction() as c:
        repo.insert(c, "iam_policies", ctx.tenant_id, {"enabled": True, "applies": ["iam.role:read"], "when": "unknown()", "effect": "deny", "message": "表达式无效时拒绝"}, document_id="invalid-policy")
    assert_code("POLICY_DENIED", authorization.require, ctx, "iam.role:read")


def test_org_snapshot_never_exposes_other_users_raw_contacts_or_auth_secrets(platform):
    _, _, identity, _, org, _, member, _, _, _ = platform
    provision(platform, member, ["employee"])
    snapshot = org.snapshot(identity.resolve(member))
    other_users = [u for u in snapshot["users"] if u["id"] != member.user_id]
    assert all("email" not in u and "phone" not in u for u in other_users)
    assert snapshot["history"] == []
    assert all(set(u).isdisjoint({"password_hash", "salt", "sso_subject"}) for u in snapshot["users"])
