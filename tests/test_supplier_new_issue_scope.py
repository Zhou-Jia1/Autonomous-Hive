"""A real current writer's unassigned promise is not a legacy mapping target."""

from datetime import timedelta
from types import SimpleNamespace

import pytest
from test_procurement_lot_smoke import (  # noqa: F401
    decimal_case,
    decimal_pg_url,
    operations,
    project_cost,
    sourcing,
)
from test_procurement_lot_smoke import lots as current_lots_fixture
from test_supplier_support import attach_governance, establish_scope, key

from hive.enterprise.organisation import OrganisationService, UnitCreate
from hive.enterprise.procurement_allocation_effects import ORDER_ISSUES
from hive.enterprise.supplier_governance_contract import ORDER_BASIS_FIELD, ORDER_BASIS_LOCK
from hive.enterprise.supplier_obligations import ScopeMappingRequired

current_lots = current_lots_fixture


def test_real_current_null_basis_remains_unassigned_after_later_approved_mapping(current_lots):
    c = current_lots
    issued = c.setup()
    order = c.store.get(ORDER_ISSUES, issued.issued["order"]["id"], c.user)
    original_basis = order[ORDER_BASIS_FIELD]
    assert original_basis["scopes"] == []
    assert all(row["mapping_id"] is None for row in original_basis["origin_mappings"])
    source = c.records.get(c.user, order["source_id"])
    assert source["domain_locks"][ORDER_BASIS_LOCK]["required"] is True
    g = attach_governance(
        SimpleNamespace(
            store=c.store,
            user=c.user,
            records=c.records,
            materials=c.materials,
            processes=c.processes,
            today=c.today.isoformat(),
            until=(c.today + timedelta(days=365)).isoformat(),
            supplier=issued.supplier,
        )
    )
    g.unit = OrganisationService(c.store).create_unit(
        c.user, UnitCreate(name="新发行后明确批准的组织范围", type="company", code=key())
    )
    _, policy = establish_scope(g)
    for purchase in issued.originals:
        g.gov_applied(
            {"operation": "origin_mapping", "purchase_id": purchase["id"], "policy_id": policy["id"]}
        )
    with c.store._read_snapshot() as connection:
        actor = g.governance.base.admit(connection, c.user)
        assert g.governance.state.authorize_issue_basis(connection, actor, order) == original_basis
        for purchase in issued.originals:
            assert g.governance.state.historical_mapping(connection, actor, purchase["id"], order) is None
    exited = g.gov_applied(
        {
            "operation": "exit",
            "supplier_id": g.supplier["id"],
            "policy_ids": [policy["id"]],
            "exit_date": g.today,
            "handling_owner_id": c.user.user_id,
            "handling_due": g.until,
            "reviewer_user_ids": [c.user.user_id],
        }
    ).result["result"]
    assert exited["obligations_at_exit"]["authority_complete"] is False
    assert exited["obligations_at_exit"]["locally_closed"] is False
    assert exited["obligations_at_exit"]["items"] == []
    with pytest.raises(ScopeMappingRequired):
        g.gov_applied(
            {
                "operation": "exit_close",
                "exit_id": exited["id"],
                "reviewer_user_ids": [c.user.user_id],
                "closure_basis": "后续映射不能伪改新发行当时未指定的责任",
            }
        )
    assert c.store.get(ORDER_ISSUES, order["id"], c.user)[ORDER_BASIS_FIELD] == original_basis
