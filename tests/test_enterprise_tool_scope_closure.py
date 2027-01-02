"""Real L/M frozen issuance scope, never stamped/approved facts as setup."""

import pytest
from test_procurement_lot_smoke import lots as lots_fixture
from test_procurement_sourcing import decimal_case, decimal_pg_url, project_cost  # noqa: F401
from test_procurement_sourcing import operations as operations_fixture
from test_procurement_sourcing import sourcing as sourcing_fixture
from test_supplier_procurement_gate import allocated_draft, governance, ready_allocated
from test_supplier_support import establish_scope, key

from hive.enterprise.tool_adapters import EnterpriseToolAdapters
from hive.enterprise.tool_delegations import EnterpriseDelegationService
from hive.enterprise.tool_intents import resources_from_refs
from hive.enterprise.tool_invocation import EnterpriseInvocationService, input_digest
from hive.store import AccessError, ConflictError

lots = lots_fixture
operations = operations_fixture


@pytest.fixture(params=["legacy", "allocated"])
def named_order(lots, request):
    c = lots
    if request.param == "legacy":
        # Retain actual L setup before lots adds its M convenience helper.
        old = c.sourcing_setup()
        quote = c.quote(old)
        g = governance(c, quote.supplier, [old.purchase])
        order = c.ready(old, quotes=[quote])
        issued, _ = c.issue(old, order)
        issue = issued["order"]
    else:
        setup = allocated_draft(c)
        g = governance(c, setup.supplier, setup.originals)
        order = ready_allocated(c, setup)
        issue = c.orders.issue_order(c.user, order.source["id"], order.issue)["order"]
    assert issue["supplier_governance_basis"]["scopes"]
    return c, g, issue


@pytest.fixture
def sourcing(operations):
    # Preserve the authentic L setup before lots.setup shadows that helper.
    c = sourcing_fixture.__wrapped__(operations)
    c.sourcing_setup = c.setup
    return c


def test_named_frozen_scope_is_in_actual_resource_closure(named_order):
    c, g, issue = named_order
    with c.store._read_snapshot() as connection:
        resources = resources_from_refs(
            g.governance.base, connection, c.user, [], [(issue["kind"], issue["id"])]
        )
    assert g.policy["scope_key"] in resources["scope_keys"]
    assert issue["supplier_id"] in resources["supplier_ids"]
    assert set(g.governance.state.issue_origins(issue)) <= set(resources["purchase_ids"])


def scoped_create(g, issue, scope_keys, data):
    store = g.store
    user = store.principal(g.user.user_id)
    tool = "enterprise.supplier.source.create"
    definition = g.processes.create_definition(
        user,
        {
            "name": "范围明确的实际人工审批",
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
    grant = store.create("grants", {"name": "范围明确工具授权", "tools": [tool], "revoked": False}, user)
    task = store.create(
        "tasks",
        {
            "title": "仅范围A的私有任务",
            "goal": "只处理已绑定范围",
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
    delegate = EnterpriseDelegationService(store).create(
        user,
        {
            "root_task_id": task["id"],
            "tool_names": [tool],
            "supplier_operations": ["performance"],
            "resource_bindings": {
                "supplier_ids": [issue["supplier_id"]],
                "purchase_ids": sorted(g.governance.state.issue_origins(issue)),
                "scope_keys": scope_keys,
            },
            "source_scope": "team",
            "review_definition_id": definition["id"],
            "reason": "本人只授权选择的实际范围",
            "idempotency_key": key(),
        },
    )
    store.update("tasks", task["id"], user, {"status": "running"})
    args = {
        "intent_id": "performance-in-actual-scope",
        "request": {"reason": "实际历史订单的评价提案", "data": data},
    }
    decision = store.create(
        "decisions",
        {
            "status": "recorded",
            "goal_version": 1,
            "policy_version": 1,
            "step": 0,
            "decision": {"action": "tool", "tool": tool, "arguments": args},
        },
        user,
        task_id=task["id"],
    )
    op = store.create(
        "operations",
        {
            "name": tool,
            "arguments": args,
            "operation_key": key(),
            "input_digest": input_digest(tool, args),
            "decision_id": decision["id"],
            "status": "started",
            "step": 0,
            "grant_version": grant["version"],
            "grant_id": grant["id"],
            "lease_epoch": 1,
            "task_goal_version": 1,
            "policy_version": 1,
            "owner_identity_version": user.identity_version,
        },
        user,
        task_id=task["id"],
    )
    invocation = EnterpriseInvocationService(store).mint(user, task["id"], op["id"], delegate["id"])
    return EnterpriseToolAdapters(
        store, supplier=g.governance, record_materials=g.materials, processes=g.processes
    ).execute(invocation, args)


def performance_data(g, issue):
    allocated = issue["kind"] == "enterprise_procurement_lot_order_issues"
    return {
        "operation": "performance",
        "supplier_id": issue["supplier_id"],
        "order_kind": "allocated" if allocated else "legacy",
        "issue_id": issue["id"],
        "order_line_id": issue["lines"][0]["id"] if allocated else None,
        "evaluation_date": g.today,
        "dimension": "actual_frozen_order",
        "score": "90",
        "opinion": "仅实际原发行范围，不改准入或资金",
        "reviewer_user_ids": [g.user.user_id],
    }


def test_bridge_performance_cannot_write_scope_B_when_only_actual_scope_A_bound(named_order):
    c, g, issue = named_order
    _, policy_a = establish_scope(g)
    assert policy_a["scope_key"] != g.policy["scope_key"]
    before = len(c.store.list("enterprise_records", c.user))
    with pytest.raises(AccessError):
        scoped_create(g, issue, [policy_a["scope_key"]], performance_data(g, issue))
    assert len(c.store.list("enterprise_records", c.user)) == before


def test_named_scope_B_explicitly_bound_allows_real_performance_proposal(named_order):
    _c, g, issue = named_order
    receipt = scoped_create(g, issue, [g.policy["scope_key"]], performance_data(g, issue))
    assert receipt["status"] == "committed" and receipt["protected"]


@pytest.mark.parametrize("order_kind", ["legacy", "allocated"])
def test_new_frozen_unassigned_issue_stays_unassigned_after_later_mapping(lots, order_kind):
    c = lots
    if order_kind == "legacy":
        old = c.sourcing_setup()
        order = c.ready(old)
        issued, _ = c.issue(old, order)
        issue = issued["order"]
        supplier = order.quotes[0].supplier
        purchases = [old.purchase]
    else:
        setup = allocated_draft(c)
        order = ready_allocated(c, setup)
        issue = c.orders.issue_order(c.user, order.source["id"], order.issue)["order"]
        supplier = setup.supplier
        purchases = setup.originals
    assert issue["supplier_governance_basis"]["scopes"] == []
    assert all(row["mapping_id"] is None for row in issue["supplier_governance_basis"]["origin_mappings"])
    g = governance(c, supplier, purchases)
    with c.store._read_snapshot() as connection:
        resources = resources_from_refs(
            g.governance.base, connection, c.user, [], [(issue["kind"], issue["id"])]
        )
    assert resources["scope_keys"] == []
    assert g.policy["scope_key"] not in resources["scope_keys"]
    assert set(g.governance.state.issue_origins(issue)) <= set(resources["purchase_ids"])


def test_true_N5_legacy_needs_first_formal_mapping_then_keeps_it_after_remap(sourcing, tmp_path, monkeypatch):
    from supplier_legacy_writer import bind_legacy_sourcing
    from test_supplier_support import attach_governance

    c = sourcing
    bind_legacy_sourcing(c, monkeypatch, tmp_path)
    old = c.sourcing_setup()
    order = c.ready(old)
    issued, _ = c.issue(old, order)
    issue = issued["order"]
    assert "supplier_governance_basis" not in issue
    g = attach_governance(c)
    with c.store._read_snapshot() as connection, pytest.raises(ConflictError):
        resources_from_refs(g.governance.base, connection, c.user, [], [(issue["kind"], issue["id"])])
    # The ordinary actual historical service remains readable; only unknown
    # bridge attribution is refused, not old business facts or fulfillment.
    assert c.sourcing.summary(c.user, old.purchase["id"])["orders"]
    g = governance(c, order.quotes[0].supplier, [old.purchase])
    original_scope = g.policy["scope_key"]
    _, later = establish_scope(g)
    g.gov_applied(
        {
            "operation": "origin_mapping",
            "purchase_id": old.purchase["id"],
            "policy_id": later["id"],
            "previous_mapping_id": g.mappings[0]["id"],
        }
    )
    with c.store._read_snapshot() as connection:
        resources = resources_from_refs(
            g.governance.base, connection, c.user, [], [(issue["kind"], issue["id"])]
        )
    assert resources["scope_keys"] == [original_scope]
    assert later["scope_key"] not in resources["scope_keys"]
    assert len(c.legacy_writer_audits) == 2


@pytest.mark.parametrize("damage", ["missing", "null", "wrong_digest"])
def test_real_current_issue_missing_or_corrupt_frozen_basis_never_becomes_empty_scope(named_order, damage):
    import json

    c, g, issue = named_order
    # Negative integrity mutation only, after a genuine authorized writer.
    with c.store._transaction() as connection:
        raw = c.store._get(connection, issue["kind"], issue["id"], c.user)
        values = {
            k: v
            for k, v in raw.items()
            if k
            not in {
                "id",
                "kind",
                "tenant_id",
                "owner_id",
                "scope",
                "task_id",
                "version",
                "created_at",
                "updated_at",
            }
        }
        if damage == "missing":
            values.pop("supplier_governance_basis")
        elif damage == "null":
            values["supplier_governance_basis"] = None
        else:
            values["supplier_governance_basis"]["scopes"][0]["policy_id"] = "not-the-actual-policy"
        connection.execute(
            "UPDATE documents SET data=? WHERE kind=? AND id=?",
            (json.dumps(values), issue["kind"], issue["id"]),
        )
    with c.store._read_snapshot() as connection, pytest.raises(ConflictError):
        resources_from_refs(g.governance.base, connection, c.user, [], [(issue["kind"], issue["id"])])
