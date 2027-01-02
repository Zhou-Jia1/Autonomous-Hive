"""Actual concurrent actors, hidden collisions, original references and recovery."""

import json
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest
from test_supplier_support import (  # noqa: F401
    decimal_case,
    decimal_pg_url,
    key,
    register_supplier,
)
from test_supplier_support import (
    supplier_context as supplier_fixture,
)

from hive.auth import Auth
from hive.enterprise.permissions import AccessPolicy
from hive.enterprise.supplier_governance_contract import (
    APPLY_ACTION,
    CREATE_ACTION,
    ENTITIES,
    ENTITY_LINKS,
    IDENTITY_CANDIDATES,
    IDENTITY_HEADS,
)
from hive.store import AccessError

supplier_context = supplier_fixture


def member(c):
    auth = Auth(c.store)
    return auth.register(
        key() + "@supplier-authority.test",
        "actual isolated password",
        "实际独立经办",
        invite_token=auth.invite(c.user),
    )[0]


def registration(c, supplier, actor, identity):
    created, body = c.gov_source(
        {
            "operation": "registration",
            "supplier_id": supplier["id"],
            "jurisdiction": "declared-local",
            "identity_value": identity,
            "legal_name": supplier["values"]["company_name"],
            "submitted_date": c.today,
            "responsible_user_id": actor.user_id,
        },
        scope=supplier["scope"],
        actor=actor,
    )
    material = c.gov_file(created["record"], actor=actor)
    source = c.gov_approve(created["record"], reviewers=[actor], actor=actor)
    return (
        source,
        {"version": source["version"], "material_id": material["id"], "idempotency_key": key()},
        body,
    )


def test_hidden_private_identity_collision_returns_no_other_supplier_identity_or_title(supplier_context):
    c = supplier_context
    private = c.new_supplier(scope="private", name="不可见主档绝密名称-72911")
    first = register_supplier(c, private, identity="SHARED-PRIVATE-IDENTITY")
    other = member(c)
    second = c.new_supplier(scope="private", actor=other, name="本人可见新资料")
    source, body, _ = registration(c, second, other, "SHARED-PRIVATE-IDENTITY")
    duplicate = c.governance.apply(other, source["id"], body)
    assert duplicate["result"]["status"] == "needs_responsible_review"
    observed = json.dumps(
        {"result": duplicate, "options": c.governance.options(other, second["id"])}, ensure_ascii=False
    )
    assert private["id"] not in observed and private["values"]["company_name"] not in observed
    assert first.result["result"]["id"] not in observed
    candidate = duplicate["result"]["candidate_id"]
    with pytest.raises(AccessError):
        c.governance.create(
            other,
            {
                "scope": "private",
                "reason": "实际无对方私有原件权限不得裁决",
                "idempotency_key": key(),
                "data": {
                    "operation": "identity_resolution",
                    "candidate_id": candidate,
                    "decision": "link_existing",
                    "reviewer_user_ids": [other.user_id],
                    "review_basis": "本人声明不形成对隐藏资料权限",
                },
            },
        )


def test_two_actual_members_compete_for_same_manual_identity_with_one_entity_and_private_candidate(
    supplier_context,
):
    c = supplier_context
    other = member(c)
    first = c.new_supplier(scope="private", name="独立经办甲原件")
    second = c.new_supplier(scope="private", name="独立经办乙原件", actor=other)
    sources = [
        registration(c, row, actor, "ONE-ACTUAL-MANUAL-IDENTITY")
        for row, actor in ((first, c.user), (second, other))
    ]
    barrier = Barrier(2)

    def apply(index):
        barrier.wait(timeout=10)
        source, body, _ = sources[index]
        return c.governance.apply((c.user, other)[index], source["id"], body)

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(apply, (0, 1)))
    assert sorted(r["result"]["status"] for r in results) == ["linked", "needs_responsible_review"]
    with c.store._read_snapshot() as con:
        assert len(c.governance.base.rows(con, c.user, ENTITIES)) == 1
        assert len(c.governance.base.rows(con, c.user, IDENTITY_HEADS)) == 1
        assert len(c.governance.base.rows(con, c.user, ENTITY_LINKS)) == 1
        assert len(c.governance.base.rows(con, c.user, IDENTITY_CANDIDATES)) == 1


def test_current_record_field_revocation_closes_source_history_material_and_both_command_recoveries(
    supplier_context,
):
    c = supplier_context
    registered = register_supplier(c)
    AccessPolicy(c.store).save(c.user, "supplier", {"version": 0, "fields": {"company_name": {"read": []}}})
    operations = [
        lambda: c.governance.summary(c.user, c.supplier["id"]),
        lambda: c.governance.source(c.user, registered.source["id"]),
        lambda: c.governance.create(c.user, registered.create_body),
        lambda: c.governance.apply(c.user, registered.source["id"], registered.apply_body),
        lambda: c.governance.command_status(
            c.user, None, CREATE_ACTION, registered.create_body["idempotency_key"]
        ),
        lambda: c.governance.command_status(
            c.user, registered.source["id"], APPLY_ACTION, registered.apply_body["idempotency_key"]
        ),
        lambda: c.records.get(c.user, registered.source["id"]),
        lambda: c.records.history(c.user, registered.source["id"]),
        lambda: c.materials.verify(c.user, registered.material["id"]),
    ]
    for operation in operations:
        with pytest.raises(AccessError):
            operation()


def test_last_registration_fact_failure_rolls_back_source_lock_entity_link_and_command(
    supplier_context, monkeypatch
):
    c = supplier_context
    source, body, _ = registration(c, c.supplier, c.user, "ACTUAL-ROLLBACK-IDENTITY")
    with c.store._read_snapshot() as con:
        before_docs = [dict(r) for r in con.execute("SELECT * FROM documents ORDER BY kind,id")]
        before_events = [dict(r) for r in con.execute("SELECT * FROM events ORDER BY id")]
    original = c.store._create

    def fail(cnx, kind, *args, **kwargs):
        result = original(cnx, kind, *args, **kwargs)
        if kind == ENTITY_LINKS:
            raise RuntimeError("negative-only simulated final entity-link insert response failure")
        return result

    monkeypatch.setattr(c.store, "_create", fail)
    with pytest.raises(RuntimeError, match="entity-link"):
        c.governance.apply(c.user, source["id"], body)
    monkeypatch.setattr(c.store, "_create", original)
    with c.store._read_snapshot() as con:
        assert [dict(r) for r in con.execute("SELECT * FROM documents ORDER BY kind,id")] == before_docs
        assert [dict(r) for r in con.execute("SELECT * FROM events ORDER BY id")] == before_events
    assert c.governance.apply(c.user, source["id"], body)["result"]["status"] == "linked"
