"""Derived proof use must follow the actual owner's current dynamic source ACL."""

import pytest
from test_enterprise_workforce_privacy import decimal_case as decimal_fixture
from test_enterprise_workforce_privacy import decimal_pg_url as postgres_fixture
from test_enterprise_workforce_privacy import prepare, started
from test_enterprise_workforce_privacy import workforce_case as workforce_fixture

from hive.enterprise.organisation import (
    AssignmentCreate,
    AssignmentPatch,
    OrganisationService,
    PositionCreate,
)
from hive.enterprise.permissions import AccessPolicy
from hive.store import AccessError, ConflictError, NotFoundError

decimal_case = decimal_fixture
decimal_pg_url = postgres_fixture
workforce_case = workforce_fixture


def test_current_owner_position_revocation_closes_derived_proof_use_but_keeps_receipt_history(workforce_case):
    c = workforce_case
    organisation = OrganisationService(c.store)
    position = organisation.create_position(
        c.hr, PositionCreate(name="真实证明保管授权岗", unit_id=c.unit["id"])
    )
    assignment = organisation.create_assignment(
        c.hr, AssignmentCreate(user_id=c.employee.user_id, position_id=position["id"])
    )
    policies = AccessPolicy(c.store)
    source_rule = [{"type": "position", "id": position["id"]}]
    policy = policies.save(
        c.hr,
        "private_evidence",
        {"version": 0, "actions": {"read": source_rule}, "fields": {"private_reason": {"read": source_rule}}},
    )
    assert c.records.get(c.employee, c.proof["id"])["values"]["private_reason"]
    _person, _binding, grant, receipt, summary = prepare(c)
    payload, digest = c.service.download(c.checker, grant["grant_id"])
    assert payload == c.blob and digest == c.material["sha256"]
    historical = c.service.receipts(c.employee, grant["grant_id"])
    assert historical["items"] == [receipt]
    assert c.service.summary(c.employee, summary["summary_id"])["current_verification"] == "usable"

    # The only authority mutation is the real organisation service. No source,
    # policy, grant, receipt or approval row is manufactured or rewritten here.
    changed = organisation.update_assignment(
        c.hr, assignment["id"], AssignmentPatch(version=assignment["version"], active=False)
    )
    assert changed["active"] is False and changed["version"] == assignment["version"] + 1
    assert policies.list(c.hr)[0]["version"] == policy["version"]
    assert c.store.get("enterprise_records", c.proof["id"], c.employee)["version"] == c.proof["version"]
    with pytest.raises((AccessError, NotFoundError)):
        c.records.get(c.employee, c.proof["id"])
    with c.store._read_snapshot() as connection:
        source = c.store._get(connection, "enterprise_records", c.proof["id"], c.employee)
        with pytest.raises(AccessError):
            policies.require(connection, c.employee, source, "read", full=True)

    downloaded = False
    try:
        c.service.download(c.checker, grant["grant_id"])
        downloaded = True
    except (AccessError, ConflictError, NotFoundError):
        pass
    current = c.service.summary(c.employee, summary["summary_id"])
    submitted = False
    try:
        started(c, summary)
        submitted = True
    except (AccessError, ConflictError, NotFoundError):
        pass
    # Historical manual statements are retained separately from today's right
    # to download or derive a new approval from their original private source.
    assert c.service.receipts(c.employee, grant["grant_id"]) == historical
    assert {
        "download_denied": not downloaded,
        "current_verification": current["current_verification"],
        "submit_action": current["actions"]["submit"],
        "new_submit_denied": not submitted,
    } == {
        "download_denied": True,
        "current_verification": "unknown",
        "submit_action": False,
        "new_submit_denied": True,
    }
