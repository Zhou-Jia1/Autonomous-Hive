"""Real source discovery, current-owner isolation and stable maintenance work."""

from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from types import SimpleNamespace

from test_supplier_support import (  # noqa: F401
    attach_governance,
    decimal_case,
    decimal_pg_url,
    establish_scope,
    key,
    register_supplier,
)
from test_supplier_support import supplier_context as supplier_fixture
from test_supplier_workspace import expired_capacity

from hive.auth import Auth
from hive.enterprise.apps import APP_BY_KEY
from hive.enterprise.lifecycle import LifecycleService
from hive.enterprise.organisation import OrganisationService, UnitCreate
from hive.enterprise.permissions import AccessPolicy
from hive.enterprise.records import RecordService
from hive.enterprise.supplier_governance_contract import ADMISSIONS, CAPABILITIES, CASES, OPERATION_SOURCE
from hive.enterprise.supplier_governance_maintenance import SupplierGovernanceWorker

supplier_context = supplier_fixture


def member(c):
    auth = Auth(c.store)
    return auth.register(
        key() + "@actual-worker.test",
        "actual isolated worker owner password",
        "真实维护责任人",
        invite_token=auth.invite(c.user),
    )[0]


def owned_capacity(c, owner=None):
    original = c.supplier
    if owner is not None:
        c.supplier = c.new_supplier(actor=owner)
    _, policy = establish_scope(c)
    register_supplier(c)
    capacity = expired_capacity(c, policy, actor=owner)
    c.supplier = original
    return capacity


def test_worker_discovers_real_source_deduplicates_and_rechecks_policy_after_hint(supplier_context):
    c = supplier_context
    cap = owned_capacity(c)
    original = c.store.get(CAPABILITIES, cap.result["result"]["id"], c.user)
    worker = SupplierGovernanceWorker(c.store, c.materials)
    first = worker.tick()
    assert first["scanned"] == first["sources_checked"] == first["new_case_count"] == 1
    assert first["errors"] == 0 and first["business_admissions_changed"] is False
    rows = c.store.list(CASES, c.user)
    assert len(rows) == 1 and rows[0]["actor_id"] == c.user.user_id
    assert worker.tick()["scanned"] == 0
    assert worker.tick(force=True)["new_case_count"] == 0
    assert c.store.get(CAPABILITIES, cap.result["result"]["id"], c.user) == original
    assert c.store.list(ADMISSIONS, c.user) == []
    AccessPolicy(c.store).save(
        c.user, OPERATION_SOURCE["capability"], {"version": 0, "fields": {"supplier_data": {"read": []}}}
    )
    blocked = worker.tick(force=True)
    assert blocked["errors"] == 1 and blocked["sources_checked"] == 0
    assert c.store.list(CASES, c.user) == rows


def test_disabled_owner_page_advances_and_real_handover_resumes_without_impersonation(supplier_context):
    c = supplier_context
    other = member(c)
    stopped = owned_capacity(c, other)
    healthy = owned_capacity(c)
    Auth(c.store).set_member_status(
        c.user, other.user_id, {"version": 0, "enabled": False, "reason": "真实停用原来源维护责任人"}
    )
    worker = SupplierGovernanceWorker(c.store, c.materials)
    first = worker.tick(limit=1, force=True)
    second = worker.tick(limit=1, force=True)
    assert first["errors"] == 1 and first["new_case_count"] == 0
    assert second["errors"] == 0 and second["new_case_count"] == 1
    assert [row["source_id"] for row in c.store.list(CASES, c.user)] == [healthy.source["id"]]
    current = c.records.get(c.user, stopped.source["id"])
    LifecycleService(c.store).handover(
        c.user,
        {
            "source_user_id": other.user_id,
            "target_user_id": c.user.user_id,
            "records": [{"record_id": current["id"], "version": current["version"]}],
            "reason": "真实团队来源责任交接后接续原事项",
            "idempotency_key": key(),
        },
    )
    worker.tick(limit=1, force=True)  # End of this page cycle; no head blocks the next one.
    resumed = worker.tick(limit=1, force=True)
    assert resumed["new_case_count"] == 1 and resumed["errors"] == 0
    recovered = next(row for row in c.store.list(CASES, c.user) if row["source_id"] == stopped.source["id"])
    assert recovered["actor_id"] == recovered["initial_responsible_user_id"] == c.user.user_id
    assert c.store.get(CAPABILITIES, stopped.result["result"]["id"], c.user)["actor_id"] == other.user_id


def test_bad_original_for_one_current_owner_does_not_block_other_owner(supplier_context):
    c = supplier_context
    other = member(c)
    corrupt = owned_capacity(c, other)
    healthy = owned_capacity(c)
    c.materials._path(c.materials.verify(c.user, corrupt.material["id"])).write_bytes(
        b"negative only: deliberate corruption of this actual synthetic original"
    )
    result = SupplierGovernanceWorker(c.store, c.materials).tick(force=True)
    assert result["errors"] == 1 and result["new_case_count"] == 1
    rows = c.store.list(CASES, c.user)
    assert len(rows) == 1 and rows[0]["source_id"] == healthy.source["id"]
    assert rows[0]["actor_id"] == c.user.user_id


def test_discovery_uses_each_actual_tenant_owner_without_shared_admin_authority(supplier_context):
    c = supplier_context
    first = owned_capacity(c)
    second_user = Auth(c.store).register(
        key() + "@other-worker-tenant.test", "actual second tenant password", "另团队责任人"
    )[0]
    d = attach_governance(
        SimpleNamespace(
            store=c.store, user=second_user, records=RecordService(c.store), today=c.today, until=c.until
        )
    )
    d.records.install(d.user, APP_BY_KEY["procurement"])
    d.unit = OrganisationService(d.store).create_unit(
        d.user, UnitCreate(name="另一真实团队组织", type="company", code=key())
    )
    supplier = d.records.create(
        d.user,
        {
            "object_key": "supplier",
            "title": "另一团队人工原件供应商",
            "scope": "team",
            "values": {
                "supplier_code": key(),
                "company_name": "另一真实团队供应商",
                "qualification": "人工资料未联网",
            },
            "idempotency_key": key(),
        },
    )
    d.gov_file(supplier)
    d.supplier = d.gov_approve(supplier)
    _, policy = establish_scope(d)
    register_supplier(d)
    second = expired_capacity(d, policy)
    result = SupplierGovernanceWorker(c.store, c.materials).tick(force=True)
    assert result["processed"] == 2 and result["new_case_count"] == 2 and result["errors"] == 0
    a, b = c.store.list(CASES, c.user), c.store.list(CASES, d.user)
    assert len(a) == len(b) == 1
    assert a[0]["source_id"] == first.source["id"] and a[0]["actor_id"] == c.user.user_id
    assert b[0]["source_id"] == second.source["id"] and b[0]["actor_id"] == d.user.user_id
    assert a[0]["tenant_id"] != b[0]["tenant_id"]


def test_two_actual_worker_instances_keep_one_condition_key(supplier_context):
    c = supplier_context
    owned_capacity(c)
    barrier = Barrier(2)
    workers = [SupplierGovernanceWorker(c.store, c.materials) for _ in range(2)]

    def run(index):
        barrier.wait(timeout=20)
        return workers[index].tick(force=True)

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(run, (0, 1)))
    assert sum(result["new_case_count"] for result in results) == 1
    assert all(result["errors"] == 0 for result in results)
    assert len(c.store.list(CASES, c.user)) == 1
