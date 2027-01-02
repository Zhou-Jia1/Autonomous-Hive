"""Actual public SUP facts projected through a currently protected task."""

import hashlib
import json

import pytest
from test_enterprise_tool_scope_closure import (  # noqa: F401
    decimal_case,
    decimal_pg_url,
    operations,
    project_cost,
    sourcing,
)
from test_enterprise_tool_scope_closure import (
    lots as lots_fixture,
)
from test_enterprise_tool_scope_closure import (
    named_order as named_order_fixture,
)
from test_supplier_support import (
    establish_scope,
    key,
    new_purchase,
    register_supplier,
)
from test_supplier_support import (
    supplier_context as supplier_fixture,
)

from hive.enterprise.supplier_governance_contract import OPERATION_SOURCE
from hive.enterprise.tool_delegations import EnterpriseDelegationService
from hive.enterprise.tool_models import TOOL_NAMES
from hive.enterprise.tool_projections import EnterpriseToolProjection
from hive.enterprise.tool_read_access import require_task_read
from hive.store import AccessError

supplier_context = supplier_fixture
named_order = named_order_fixture
lots = lots_fixture


def bound(c, *, scopes=(), suppliers=None, purchases=(), sources=(), unit_root=(), supplier_operations=None):
    """User-controlled real delegation, not a handwritten access snapshot."""
    user = c.store.principal(c.user.user_id)
    definition = c.processes.create_definition(
        user,
        {
            "name": "投影候选仍须真实人工审核",
            "nodes": [
                {
                    "id": "review",
                    "type": "approval",
                    "approval": "all",
                    "assignee_ids": [user.user_id],
                    "next": "end",
                },
                {"id": "end", "type": "end"},
            ],
        },
    )
    grant = c.store.create(
        "grants", {"name": "明确范围的只读工具", "tools": list(TOOL_NAMES), "revoked": False}, user
    )
    task = c.store.create(
        "tasks",
        {
            "title": "只读明确绑定的供应商业务",
            "goal": "不推断其它范围",
            "mode": "hybrid",
            "status": "paused",
            "grant_id": grant["id"],
            "goal_version": 1,
            "policy_version": 1,
            "step": 0,
            "lease_epoch": 1,
        },
        user,
    )
    service = EnterpriseDelegationService(c.store)
    delegation = service.create(
        user,
        {
            "root_task_id": task["id"],
            "tool_names": list(TOOL_NAMES),
            "supplier_operations": supplier_operations or list(OPERATION_SOURCE),
            "resource_bindings": {
                "supplier_ids": suppliers if suppliers is not None else [c.supplier["id"]],
                "purchase_ids": list(purchases),
                "source_ids": list(sources),
                "scope_keys": list(scopes),
                "unit_ids": [c.unit["id"]],
                "unit_root_operations": list(unit_root),
            },
            "source_scope": "team",
            "review_definition_id": definition["id"],
            "reason": "本人选择实际供应商、原需求和范围",
            "idempotency_key": key(),
        },
    )
    with c.store._read_snapshot() as connection:
        snapshot = require_task_read(c.store, connection, user, task["id"])
    return user, snapshot, service, delegation


def state_sha(store):
    with store._read_snapshot() as connection:
        rows = {
            table: [dict(row) for row in connection.execute(f"SELECT * FROM {table} ORDER BY id")]
            for table in ("documents", "events")
        }
    return hashlib.sha256(json.dumps(rows, sort_keys=True, default=str).encode()).hexdigest()


@pytest.fixture
def scopes(supplier_context):
    c = supplier_context
    register_supplier(c)
    _, c.policy_a = establish_scope(c, required=("manual_quality",))
    _, c.policy_b = establish_scope(c, required=("manual_quality",))
    c.purchase_a, c.purchase_b = new_purchase(c), new_purchase(c)
    c.mappings = []
    c.admissions = []
    c.qualifications = []
    for policy, purchase, grade in [(c.policy_a, c.purchase_a, "A"), (c.policy_b, c.purchase_b, "B")]:
        c.mappings.append(
            c.gov_applied(
                {"operation": "origin_mapping", "purchase_id": purchase["id"], "policy_id": policy["id"]}
            )
        )
        q = c.gov_applied(
            {
                "operation": "qualification",
                "supplier_id": c.supplier["id"],
                "policy_ids": [policy["id"]],
                "qualification_type": "manual_quality",
                "rule_version": "actual-rule",
                "certificate_reference": "CERT-" + grade,
                "declared_issuer": "本人核对的声明颁发方",
                "information_date": c.today,
                "valid_from": c.today,
                "valid_until": c.until,
                "reviewer_user_ids": [c.user.user_id],
            }
        )
        c.qualifications.append(q)
        c.admissions.append(
            c.gov_applied(
                {
                    "operation": "admission",
                    "supplier_id": c.supplier["id"],
                    "policy_id": policy["id"],
                    "decision": "admitted",
                    "grade": grade,
                    "rule_version": "actual-review",
                    "qualification_ids": [q.result["result"]["id"]],
                    "review_basis": "实际原件逐证核验",
                    "review_due": c.until,
                    "valid_from": c.today,
                    "valid_until": c.until,
                    "reviewer_user_ids": [c.user.user_id],
                }
            )
        )
    c.capability = c.gov_applied(
        {
            "operation": "capability",
            "supplier_id": c.supplier["id"],
            "policy_ids": [c.policy_a["id"]],
            "capacity": "7.5",
            "capacity_unit": "台/月",
            "period_start": c.today,
            "period_end": c.until,
            "delivery_regions": [c.policy_a["region"]],
            "information_date": c.today,
            "declared_by": "内部人工声明",
            "valid_from": c.today,
            "valid_until": c.until,
            "reviewer_user_ids": [c.user.user_id],
        }
    )
    return c


def test_scope_A_summary_options_and_eligibility_never_disclose_B(scopes):
    c = scopes
    user, snapshot, _, _ = bound(
        c, scopes=[c.policy_a["scope_key"]], purchases=[c.purchase_a["id"], c.purchase_b["id"]]
    )
    projection = EnterpriseToolProjection(c.store, c.governance)
    before = state_sha(c.store)
    summary = projection.summary(user, c.supplier["id"], snapshot)
    assert [row["grade"] for row in summary["admissions"]] == ["A"]
    assert summary["qualifications"][0]["certificate_reference"] == "CERT-A"
    assert summary["capabilities"][0]["capacity"] == "7.5"
    assert summary["capabilities"][0]["capacity_unit"] == "台/月"
    options = projection.options(user, {"supplier_id": c.supplier["id"]}, snapshot)
    assert [row["id"] for row in options["policies"]] == [c.policy_a["id"]]
    assert [row["id"] for row in options["origin_mappings"]] == [c.mappings[0].result["result"]["id"]]
    assert options["buyers"] == []
    allowed = projection.eligibility(
        user,
        {"supplier_id": c.supplier["id"], "purchase_id": c.purchase_a["id"], "operation": "order_create"},
        snapshot,
    )
    assert allowed["eligible"] and allowed["scopes"][0]["grade"] == "A"
    denied = projection.eligibility(
        user,
        {"supplier_id": c.supplier["id"], "purchase_id": c.purchase_b["id"], "operation": "order_create"},
        snapshot,
    )
    assert (
        denied["status"] == "authority_unavailable"
        and denied["scopes"] == []
        and denied["origin_mappings"] == []
    )
    text = json.dumps({"summary": summary, "options": options, "denied": denied}, ensure_ascii=False)
    assert c.policy_b["id"] not in text and c.policy_b["scope_key"] not in text
    assert c.admissions[1].result["result"]["id"] not in text
    assert state_sha(c.store) == before


def test_empty_scopes_are_unknown_and_unit_alone_is_not_all_policy_authority(scopes):
    c = scopes
    user, snapshot, _, _ = bound(c, purchases=[c.purchase_a["id"], c.purchase_b["id"]])
    p = EnterpriseToolProjection(c.store, c.governance)
    summary = p.summary(user, c.supplier["id"], snapshot)
    assert not summary["obligations"]["authority_complete"]
    assert not summary["obligations"]["locally_closed"]
    assert summary["obligations"]["local_financial_balances"] == []
    assert p.options(user, {}, snapshot)["policies"] == []
    user, root_snapshot, _, _ = bound(c, unit_root=["scope_policy"], supplier_operations=["scope_policy"])
    policies = p.options(user, {}, root_snapshot)["policies"]
    assert {row["id"] for row in policies} == {c.policy_a["id"], c.policy_b["id"]}
    assert all(not row["actions"]["create_revision_proposal"] for row in policies)
    assert not p.summary(user, c.supplier["id"], root_snapshot)["obligations"]["authority_complete"]


def test_source_projection_checks_full_scope_and_never_returns_request_envelope(scopes):
    c = scopes
    source_a, source_b = [row.source["id"] for row in c.admissions]
    user, snapshot, _, _ = bound(
        c,
        scopes=[c.policy_a["scope_key"]],
        purchases=[c.purchase_a["id"], c.purchase_b["id"]],
        sources=[source_a, source_b],
    )
    p = EnterpriseToolProjection(c.store, c.governance)
    actual = p.source(user, source_a, snapshot)
    assert actual["operation"] == "admission" and actual["data"]["grade"] == "A"
    assert not {"supplier_data", "idempotency_key", "request_digest", "execution_origin"} & actual.keys()
    assert "idempotency_key" not in json.dumps(actual)
    with pytest.raises(AccessError):
        p.source(user, source_b, snapshot)


def test_real_identity_collision_requires_both_participants_before_candidate_id(supplier_context):
    c = supplier_context
    identity = "ACTUAL-DUPLICATE-" + key()
    register_supplier(c, identity=identity)
    other = c.new_supplier(name="实际二级碰撞供应商")
    duplicate = register_supplier(c, supplier=other, identity=identity)
    candidate_id = duplicate.result["result"]["candidate_id"]
    user, snapshot, _, _ = bound(c, suppliers=[other["id"]])
    p = EnterpriseToolProjection(c.store, c.governance)
    concealed = p.summary(user, other["id"], snapshot)
    assert concealed["identity_candidates"] == []
    assert candidate_id not in json.dumps(concealed)
    user, both, _, _ = bound(c, suppliers=[c.supplier["id"], other["id"]])
    actual = p.options(user, {"supplier_id": other["id"]}, both)["selected_supplier"]
    candidate = actual["identity_candidates"][0]
    assert candidate["id"] == candidate_id and candidate["existing_supplier_id"] == c.supplier["id"]
    assert candidate["existing_supplier_name"] == c.supplier["title"]
    assert actual["registrations"][0]["candidate_id"] == candidate_id
    assert "identity_digest" not in json.dumps(actual) and not candidate["external_verified"]


def test_actual_order_and_performance_candidates_require_complete_frozen_scope(named_order):
    from test_enterprise_tool_scope_closure import performance_data

    c, g, issue = named_order
    g.gov_applied(performance_data(g, issue))
    _, policy_a = establish_scope(g)
    purchases = sorted(g.governance.state.issue_origins(issue))
    user, a, _, _ = bound(g, scopes=[policy_a["scope_key"]], purchases=purchases)
    p = EnterpriseToolProjection(c.store, g.governance)
    before = state_sha(c.store)
    hidden = p.options(user, {"supplier_id": issue["supplier_id"]}, a)
    assert hidden["orders"] == [] and hidden["selected_supplier"]["performances"] == []
    assert issue["id"] not in json.dumps(hidden)
    user, b, _, _ = bound(g, scopes=[g.policy["scope_key"]], purchases=purchases)
    before = state_sha(c.store)
    shown = p.options(user, {"supplier_id": issue["supplier_id"]}, b)
    order = shown["orders"][0]
    assert order["issue_id"] == issue["id"] and order["source_id"] == issue["source_id"]
    if issue["kind"] == "enterprise_procurement_lot_order_issues":
        assert order["lines"][0]["id"] == issue["lines"][0]["id"]
        assert order["lines"][0]["purchase_id"] in purchases
    else:
        assert order["lines"][0]["id"] is None
    assert order["scope_attribution"] == "frozen_named"
    performance = shown["selected_supplier"]["performances"][0]
    assert performance["issue_id"] == issue["id"] and performance["metrics"]["unit"]
    assert performance["subjective_assessment"]["score"] == "90"
    assert "fact_refs" not in json.dumps(shown) and "request_digest" not in json.dumps(shown)
    assert state_sha(c.store) == before


def test_joint_allocated_order_is_never_split_into_an_authorized_partial_candidate(lots):
    from test_enterprise_tool_scope_closure import performance_data
    from test_supplier_procurement_gate import allocated_draft, governance, ready_allocated

    c = lots
    draft = allocated_draft(c)
    g = governance(c, draft.supplier, draft.originals)
    _, a = establish_scope(g)
    g.gov_applied(
        {
            "operation": "origin_mapping",
            "purchase_id": draft.originals[0]["id"],
            "policy_id": a["id"],
            "previous_mapping_id": g.mappings[0]["id"],
        }
    )
    g.gov_applied(
        {
            "operation": "admission",
            "supplier_id": g.supplier["id"],
            "policy_id": a["id"],
            "decision": "admitted",
            "grade": "A",
            "rule_version": "actual-joint-scope",
            "qualification_ids": [],
            "valid_from": g.today,
            "valid_until": g.until,
            "review_due": g.until,
            "review_basis": "真实联合范围的独立人工准入",
            "reviewer_user_ids": [g.user.user_id],
        }
    )
    order = ready_allocated(c, draft)
    issue = c.orders.issue_order(c.user, order.source["id"], order.issue)["order"]
    assert len(issue["supplier_governance_basis"]["scopes"]) == 2
    g.gov_applied(performance_data(g, issue))
    purchases = [row["id"] for row in draft.originals]
    p = EnterpriseToolProjection(c.store, g.governance)
    user, one, _, _ = bound(g, scopes=[a["scope_key"]], purchases=purchases)
    partial = p.options(user, {"supplier_id": issue["supplier_id"]}, one)
    assert partial["orders"] == [] and partial["selected_supplier"]["performances"] == []
    assert not partial["selected_supplier"]["obligations"]["authority_complete"]
    assert not partial["selected_supplier"]["obligations"]["locally_closed"]
    user, both, _, _ = bound(g, scopes=[a["scope_key"], g.policy["scope_key"]], purchases=purchases)
    complete = p.options(user, {"supplier_id": issue["supplier_id"]}, both)
    assert len(complete["orders"]) == 1 and len(complete["orders"][0]["lines"]) == 2
    assert [row["quantity"] for row in complete["orders"][0]["lines"]] == [
        row["quantity"] for row in issue["lines"]
    ]
    assert len(complete["selected_supplier"]["performances"]) == 1
    assert all(row["type"] == "open_order" for row in complete["selected_supplier"]["obligations"]["items"])


@pytest.mark.parametrize("order_kind", ["legacy", "allocated"])
def test_frozen_ungoverned_is_explicit_and_unattributed_metrics_stay_null(lots, order_kind):
    from test_enterprise_tool_scope_closure import performance_data
    from test_supplier_procurement_gate import allocated_draft, governance, ready_allocated

    c = lots
    if order_kind == "legacy":
        old = c.sourcing_setup(accepted=6, rejected=1)
        order = c.ready(old)
        issue = c.issue(old, order)[0]["order"]
        supplier = order.quotes[0].supplier
        purchases = [old.purchase]
    else:
        draft = allocated_draft(c)
        order = ready_allocated(c, draft)
        issue = c.orders.issue_order(c.user, order.source["id"], order.issue)["order"]
        supplier = draft.supplier
        purchases = draft.originals
    assert issue["supplier_governance_basis"]["scopes"] == []
    g = governance(c, supplier, purchases)
    g.gov_applied(performance_data(g, issue))
    user, snapshot, _, _ = bound(g, purchases=[row["id"] for row in purchases])
    value = EnterpriseToolProjection(c.store, g.governance).options(
        user, {"supplier_id": supplier["id"]}, snapshot
    )
    assert value["orders"][0]["scope_attribution"] == "frozen_ungoverned"
    assert value["orders"][0]["scope_keys"] == []
    assert value["selected_supplier"]["admissions"] == []
    assert not value["selected_supplier"]["obligations"]["authority_complete"]
    if order_kind == "legacy":
        metrics = value["selected_supplier"]["performances"][0]["metrics"]
        assert metrics["coverage"]["status"] == "insufficient_unattributed"
        assert metrics["on_time_order_ratio"] is None and metrics["rejection_inspection_ratio"] is None
        assert "unattributed_posting_ids" not in metrics["coverage"]


def test_private_contact_requires_its_actual_source_binding(supplier_context):
    c = supplier_context
    register_supplier(c)
    private = c.gov_applied(
        {
            "operation": "contact_change",
            "supplier_id": c.supplier["id"],
            "purpose": "internal_contact",
            "name": "独立私有联系责任人",
            "channel_type": "internal_contact",
            "channel": "仅本人授权的私有联系说明",
            "visibility": "private",
            "valid_from": c.today,
            "valid_until": c.until,
            "reviewer_user_ids": [c.user.user_id],
        },
        scope="private",
    )
    p = EnterpriseToolProjection(c.store, c.governance)
    user, snapshot, _, _ = bound(c)
    hidden = p.summary(user, c.supplier["id"], snapshot)
    assert hidden["contacts"] == [] and "仅本人授权的私有联系说明" not in json.dumps(
        hidden, ensure_ascii=False
    )
    user, explicit, _, _ = bound(c, sources=[private.source["id"]])
    current = p.summary(user, c.supplier["id"], explicit)
    assert current["contacts"][0]["channel"] == "仅本人授权的私有联系说明"
    assert p.source(user, private.source["id"], explicit)["data"]["visibility"] == "private"


def test_old_full_snapshot_is_rejected_after_actual_user_narrowing(scopes):
    c = scopes
    user, snapshot, service, delegation = bound(
        c,
        scopes=[c.policy_a["scope_key"], c.policy_b["scope_key"]],
        purchases=[c.purchase_a["id"], c.purchase_b["id"]],
    )
    p = EnterpriseToolProjection(c.store, c.governance)
    assert len(p.summary(user, c.supplier["id"], snapshot)["admissions"]) == 2
    service.narrow(
        user,
        delegation["id"],
        {
            "version": delegation["version"],
            "tool_names": delegation["tool_names"],
            "supplier_operations": delegation["supplier_operations"],
            "resource_bindings": {**delegation["resource_bindings"], "scope_keys": [c.policy_a["scope_key"]]},
            "allow_descendants": False,
            "expires_at": None,
            "reason": "本人撤回范围B，只保留A",
        },
    )
    with pytest.raises(AccessError):
        p.summary(user, c.supplier["id"], snapshot)
    with c.store._read_snapshot() as connection:
        current = require_task_read(c.store, connection, user, snapshot["root_task_id"])
    assert [row["grade"] for row in p.summary(user, c.supplier["id"], current)["admissions"]] == ["A"]


def test_real_exit_and_formal_closure_are_scoped_and_each_basis_is_authorized(scopes):
    c = scopes
    exit_result = c.gov_applied(
        {
            "operation": "exit",
            "supplier_id": c.supplier["id"],
            "policy_ids": [c.policy_a["id"]],
            "exit_date": c.today,
            "handling_owner_id": c.user.user_id,
            "handling_due": c.until,
            "reviewer_user_ids": [c.user.user_id],
        }
    )
    close = c.gov_applied(
        {
            "operation": "exit_close",
            "exit_id": exit_result.result["result"]["id"],
            "closure_basis": "本人按实际本范围未结清单核对，不证明外部银行结清",
            "reviewer_user_ids": [c.user.user_id],
        }
    )
    user, snapshot, _, _ = bound(
        c, scopes=[c.policy_a["scope_key"]], purchases=[c.purchase_a["id"], c.purchase_b["id"]]
    )
    before = state_sha(c.store)
    value = EnterpriseToolProjection(c.store, c.governance).summary(user, c.supplier["id"], snapshot)
    actual = value["exits"][0]
    assert actual["status"] == "exited_closed_local"
    assert (
        actual["current_obligations"]["authority_complete"]
        and actual["current_obligations"]["locally_closed"]
    )
    assert actual["scope_keys"] == [c.policy_a["scope_key"]]
    assert actual["closures"][0]["id"] == close.result["result"]["id"]
    assert actual["closures"][0]["closure_basis"] == "本人按实际本范围未结清单核对，不证明外部银行结清"
    assert c.policy_b["id"] not in json.dumps(value)
    assert state_sha(c.store) == before


def test_unmapped_purchase_never_discloses_unbound_global_scope_restriction(scopes):
    c = scopes
    c.gov_applied(
        {
            "operation": "scope_policy",
            "organization_unit_id": c.unit["id"],
            "category_id": c.policy_b["category_id"],
            "region": c.policy_b["region"],
            "policy_version": "actual-global-B",
            "enabled": True,
            "enforcement": "all_new_commitments",
            "required_qualification_types": ["manual_quality"],
            "allowed_grades": ["A", "B"],
            "valid_from": c.today,
            "valid_until": c.until,
            "reviewer_user_ids": [c.user.user_id],
            "previous_policy_id": c.policy_b["id"],
        }
    )
    purchase = new_purchase(c)
    user, snapshot, _, _ = bound(c, scopes=[c.policy_a["scope_key"]], purchases=[purchase["id"]])
    before = state_sha(c.store)
    value = EnterpriseToolProjection(c.store, c.governance).eligibility(
        user,
        {"supplier_id": c.supplier["id"], "purchase_id": purchase["id"], "operation": "order_create"},
        snapshot,
    )
    assert value["status"] == "authority_unavailable" and value["scopes"] == []
    assert value["origin_mappings"] == [] and value["issue_basis"] is None
    assert [row["code"] for row in value["reasons"]] == ["authority_unavailable"]
    assert c.policy_b["id"] not in json.dumps(value)
    assert state_sha(c.store) == before


def test_actual_conditional_source_includes_exact_nested_limits(scopes):
    c = scopes
    limit = {"operation": "order_create", "currency": "CNY", "maximum_amount": "33.33"}
    created, _ = c.gov_source(
        {
            "operation": "admission",
            "supplier_id": c.supplier["id"],
            "policy_id": c.policy_a["id"],
            "decision": "conditional",
            "grade": "A",
            "rule_version": "actual-condition",
            "qualification_ids": [c.qualifications[0].result["result"]["id"]],
            "review_basis": "实际逐操作金额条件，不冒充已准入",
            "review_due": c.until,
            "valid_from": c.today,
            "valid_until": c.until,
            "reviewer_user_ids": [c.user.user_id],
            "previous_admission_id": c.admissions[0].result["result"]["id"],
            "limits": [limit],
        }
    )
    user, snapshot, _, _ = bound(c, scopes=[c.policy_a["scope_key"]], sources=[created["record"]["id"]])
    before = state_sha(c.store)
    value = EnterpriseToolProjection(c.store, c.governance).source(user, created["record"]["id"], snapshot)
    assert value["data"]["limits"] == [limit]
    assert not value["actions"]["supplier_governance_apply"]
    assert state_sha(c.store) == before


def test_source_view_covers_all_fifteen_actual_operation_DTO_fields():
    from pydantic import TypeAdapter

    from hive.enterprise.supplier_governance_models import Operation
    from hive.enterprise.tool_projections import FIELDS

    schema = TypeAdapter(Operation).json_schema()
    assert len(schema["discriminator"]["mapping"]) == 15
    for operation, reference in schema["discriminator"]["mapping"].items():
        fields = set(schema["$defs"][reference.split("/")[-1]]["properties"])
        # Source returns operation at the top; identity_value is intentionally
        # absent from summary but explicit authorized source may include it.
        assert (
            fields - set(FIELDS[operation]) - {"operation", "identity_value", "reviewer_user_ids"} == set()
        ), operation
