from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest
from pydantic import ValidationError

from hive.auth import Auth, SecretVault
from hive.enterprise.apps import APP_BY_KEY
from hive.enterprise.processes import ProcessService
from hive.enterprise.procurement import COMMANDS, POSTINGS, RESERVATIONS, ProcurementService, Reserve, number
from hive.enterprise.records import HISTORY, RECORDS, RecordService
from hive.runtime import Runtime
from hive.store import AccessError, ConflictError, NotFoundError, Store


@pytest.fixture
def procurement(tmp_path):
    store = Store(tmp_path)
    auth = Auth(store)
    owner, _ = auth.register("buyer@procurement.test", "a long enough password", "管理员")
    member, _ = auth.register("requester@procurement.test", "a long enough password", "申请人",
                              invite_token=auth.invite(owner))
    outsider, _ = auth.register("outside@procurement.test", "a long enough password", "其他企业")
    records = RecordService(store)
    for key in ("procurement", "finance"):
        records.install(owner, APP_BY_KEY[key])
    processes = ProcessService(store, Runtime(store, SecretVault(tmp_path), tmp_path))
    definition = processes.create_definition(owner, {"name": "测试业务批准", "nodes": [{"id": "end", "type": "end"}]})
    return store, owner, member, outsider, records, processes, definition, ProcurementService(store)


def approved(case, record, actor=None):
    store, owner, _, _, _, processes, definition, _ = case
    actor = actor or owner
    process = processes.start(actor, {
        "record_id": record["id"], "definition_id": definition["id"], "idempotency_key": record["id"],
    })
    assert process["status"] == "completed"
    return store.get(RECORDS, record["id"], actor)


def budget(case, amount="100", currency="CNY", scope="team", approve=True):
    _, owner, _, _, records, *_ = case
    record = records.create(owner, {
        "object_key": "budget_plan", "title": "设备预算", "scope": scope,
        "values": {"department": "采购部门", "period": "2026", "planned_amount": amount, "purpose": "设备更新",
                   **({"currency": currency} if currency is not None else {})},
    })
    return approved(case, record) if approve else record


def purchase(case, amount="60", quantity=10, currency="CNY", scope="team", actor=None, approve=False):
    _, owner, _, _, records, *_ = case
    actor = actor or owner
    record = records.create(actor, {
        "object_key": "purchase_request", "title": "设备采购", "scope": scope,
        "values": {"items": "测试设备", "reason": "生产使用", "quantity": quantity, "unit": "台", "budget": amount,
                   **({"currency": currency} if currency is not None else {})},
    })
    return approved(case, record, actor) if approve else record


def receipt(case, request, accepted=1, rejected=0, *, actor=None, scope=None, approve=True):
    _, owner, _, _, records, *_ = case
    actor = actor or owner
    record = records.create(actor, {
        "object_key": "purchase_receipt", "title": "设备验收", "scope": scope or request["scope"],
        "values": {"request_id": request["id"], "accepted_quantity": accepted, "rejected_quantity": rejected,
                   "received_date": "2026-11-10", "evidence": "已核对实物与到货清单"},
    })
    return approved(case, record, actor) if approve else record


def reserve(service, user, request, plan, key="reserve-1"):
    return service.reserve(user, request["id"], {
        "version": request["version"], "budget_record_id": plan["id"], "idempotency_key": key,
    })


def post(service, user, record, key="post-1"):
    return service.post_receipt(user, record["id"], {"version": record["version"], "idempotency_key": key})


def test_reserve_release_are_idempotent_exact_and_audited(procurement):
    store, owner, _, _, _, _, _, service = procurement
    plan = budget(procurement, "0.3")
    one = purchase(procurement, "0.1")
    two = purchase(procurement, "0.2")
    result = reserve(service, owner, one, plan)
    assert result["purchase"]["domain_locks"]["budget_reservation"] == result["reservation"]["id"]
    assert result["purchase"]["version"] == one["version"] + 1
    replay = reserve(service, owner, one, plan)
    assert replay["replayed"] is True
    assert replay["purchase"]["version"] == result["purchase"]["version"]
    reserve(service, owner, two, plan, "reserve-2")
    summary = service.summary(owner, plan["id"])
    assert summary["balance_visibility"] == "full"
    assert summary["reserved_amount"] == "0.3"
    assert summary["available_amount"] == "0"
    release_request = {"version": result["purchase"]["version"], "idempotency_key": "release-1", "reason": "需求调整"}
    released = service.release(owner, one["id"], release_request)
    assert released["reservation"]["status"] == "released"
    assert "budget_reservation" not in released["purchase"]["domain_locks"]
    assert service.release(owner, one["id"], release_request)["replayed"] is True
    assert service.summary(owner, plan["id"])["available_amount"] == "0.1"
    assert len(store.list(RESERVATIONS, owner)) == 2
    assert len(store.list(COMMANDS, owner)) == 3
    history = [r for r in store.list(HISTORY, owner) if r["record_id"] == one["id"]]
    assert [r["action"] for r in history] == ["created", "budget_reserved", "budget_released"]
    # The old reserve response cannot be used to silently occupy budget again.
    assert reserve(service, owner, one, plan)["reservation"]["status"] == "released"
    assert service.summary(owner, plan["id"])["reserved_amount"] == "0.2"


def test_budget_requires_approval_and_purchase_version_fencing(procurement):
    store, owner, _, _, records, processes, _, service = procurement
    plan = budget(procurement, approve=False)
    request = purchase(procurement)
    with pytest.raises(ConflictError, match="审批"):
        reserve(service, owner, request, plan)
    plan = approved(procurement, plan)
    changed = records.edit(owner, request["id"], {"version": request["version"], "title": "修改后的采购"})
    with pytest.raises(ConflictError, match="版本"):
        reserve(service, owner, request, plan)
    definition = processes.create_definition(owner, {
        "name": "等待审批", "nodes": [{"id": "review", "type": "approval"}],
    })
    processes.start(owner, {"record_id": request["id"], "definition_id": definition["id"], "idempotency_key": "hold"})
    changed = store.get(RECORDS, changed["id"], owner)
    with pytest.raises(ConflictError, match="状态"):
        reserve(service, owner, changed, plan)
    assert store.list(RESERVATIONS, owner) == []


def test_approved_purchase_cannot_release_its_reservation(procurement):
    _, owner, _, _, _, _, _, service = procurement
    plan = budget(procurement)
    request = purchase(procurement, approve=True)
    result = reserve(service, owner, request, plan)
    with pytest.raises(ConflictError, match="草稿或驳回"):
        service.release(owner, request["id"], {
            "version": result["purchase"]["version"], "idempotency_key": "release", "reason": "不能无条件释放",
        })
    assert service.summary(owner, plan["id"])["reserved_amount"] == "60"


def test_reservation_lock_prevents_edit_and_archive_but_allows_flow_submission(procurement):
    _, owner, _, _, records, _, _, service = procurement
    result = reserve(service, owner, purchase(procurement), budget(procurement))
    request = result["purchase"]
    with pytest.raises(ConflictError):
        records.edit(owner, request["id"], {"version": request["version"], "title": "不能修改"})
    with pytest.raises(ConflictError):
        records.archive(owner, request["id"], request["version"])
    assert approved(procurement, request)["status"] == "approved"


def test_budget_domain_lock_is_maintained_until_last_reservation_is_released(procurement):
    store, owner, member, _, records, _, _, service = procurement
    plan = budget(procurement, "200")
    first = reserve(service, member, purchase(procurement, "50", actor=member, scope="private"), plan, "first")
    second = reserve(service, owner, purchase(procurement, "20"), plan, "second")
    saved = store.get(RECORDS, plan["id"], owner)
    assert len(saved["domain_locks"]["budget_reservations"]) == 2
    assert saved["version"] == plan["version"] + 2
    with pytest.raises(ConflictError):
        records.archive(owner, plan["id"], saved["version"])
    service.release(member, first["purchase"]["id"], {
        "version": first["purchase"]["version"], "idempotency_key": "release-first", "reason": "调整",
    })
    saved = store.get(RECORDS, plan["id"], owner)
    assert list(saved["domain_locks"]["budget_reservations"]) == [second["reservation"]["id"]]
    service.release(owner, second["purchase"]["id"], {
        "version": second["purchase"]["version"], "idempotency_key": "release-second", "reason": "调整",
    })
    saved = records.get(owner, plan["id"])
    assert not saved["domain_locks"]
    assert records.archive(owner, plan["id"], saved["version"])["status"] == "archived"
    changes = store.system_query(HISTORY, owner.tenant_id, filters={"record_id": plan["id"]})
    assert sum(item["action"] == "budget_reserved" for item in changes) == 2
    assert sum(item["action"] == "budget_released" for item in changes) == 2


def test_private_budget_references_and_cross_tenant_or_member_writes_are_rejected(procurement):
    _, owner, member, outsider, _, _, _, service = procurement
    plan = budget(procurement)
    request = purchase(procurement)
    with pytest.raises(AccessError):
        reserve(service, member, request, plan)
    with pytest.raises(NotFoundError):
        reserve(service, outsider, request, plan)
    private_plan = budget(procurement, scope="private")
    with pytest.raises(AccessError, match="私有"):
        reserve(service, owner, request, private_plan)
    own_private = purchase(procurement, scope="private")
    assert reserve(service, owner, own_private, private_plan)["reservation"]["status"] == "active"
    with pytest.raises(AccessError):
        service.summary(member, own_private["id"])


def test_budget_aggregates_private_reservations_without_leaking_details(procurement):
    _, owner, member, _, _, _, _, service = procurement
    plan = budget(procurement)
    private_request = purchase(procurement, "30", actor=member, scope="private")
    reserve(service, member, private_request, plan)
    summary = service.summary(owner, plan["id"])
    assert summary["reserved_amount"] == "30"
    assert summary["available_amount"] == "70"
    assert summary["reservation_count"] == 1
    assert summary["reservations"] == []
    assert private_request["id"] not in str(summary)
    assert len(service.summary(member, plan["id"])["reservations"]) == 1


def test_ordinary_budget_reader_cannot_infer_hidden_private_amount_or_count(procurement):
    _, owner, member, _, _, _, _, service = procurement
    plan = budget(procurement)
    before = service.summary(member, plan["id"])
    hidden_request = purchase(procurement, "30", scope="private")
    hidden = reserve(service, owner, hidden_request, plan, "hidden-reserve")
    after = service.summary(member, plan["id"])
    for summary in (before, after):
        assert summary["balance_visibility"] == "visible_reservations"
        assert summary["reserved_amount"] is None
        assert summary["available_amount"] is None
        assert summary["visible_reserved_amount"] == "0"
        assert summary["reservation_count"] == summary["visible_reservation_count"] == 0
        assert summary["reservations"] == []
        assert hidden_request["id"] not in str(summary)
    own = reserve(service, member, purchase(procurement, "20", actor=member), plan, "own-reserve")
    public_nested = own["summary"]["budget_summary"]
    assert public_nested["reserved_amount"] is None
    assert public_nested["available_amount"] is None
    assert public_nested["visible_reserved_amount"] == "20"
    assert public_nested["reservation_count"] == 1
    # Reservation validation still sees hidden usage: 30 + 20 + 60 cannot fit 100.
    with pytest.raises(ConflictError, match="剩余额度不足"):
        reserve(service, member, purchase(procurement, "60", actor=member), plan, "cannot-overreserve")
    full = service.summary(owner, plan["id"])
    assert full["balance_visibility"] == "full"
    assert full["reserved_amount"] == "50"
    assert full["available_amount"] == "50"
    assert full["reservation_count"] == 2
    service.release(owner, hidden_request["id"], {
        "version": hidden["purchase"]["version"], "idempotency_key": "release-hidden", "reason": "调整",
    })
    released = service.summary(member, plan["id"])
    assert released["visible_reserved_amount"] == public_nested["visible_reserved_amount"]
    assert released["reservation_count"] == public_nested["reservation_count"]
    assert released["reserved_amount"] is released["available_amount"] is None


def test_budget_balance_visibility_uses_current_role_and_record_owner(procurement):
    store, owner, member, _, records, _, _, service = procurement
    plan = records.create(member, {
        "object_key": "budget_plan", "title": "成员负责的预算", "scope": "team",
        "values": {"department": "业务部门", "period": "2026", "planned_amount": "100",
                   "currency": "CNY", "purpose": "设备更新"},
    })
    plan = approved(procurement, plan, member)
    assert service.summary(member, plan["id"])["balance_visibility"] == "full"
    assert service.summary(owner, plan["id"])["balance_visibility"] == "full"
    with store._transaction() as connection:
        connection.execute("UPDATE users SET role=? WHERE id=?", ("member", owner.user_id))
    # The caller's old Principal still says admin, but the current database role wins.
    limited = service.summary(owner, plan["id"])
    assert limited["balance_visibility"] == "visible_reservations"
    assert limited["reserved_amount"] is limited["available_amount"] is None


def test_idempotency_is_shared_across_actors_but_never_bypasses_permissions(procurement):
    store, owner, member, _, _, _, _, service = procurement
    plan = budget(procurement)
    request = purchase(procurement, actor=member)
    result = reserve(service, member, request, plan, "shared-key")
    replay = reserve(service, owner, request, plan, "shared-key")
    assert replay["replayed"] is True
    assert replay["reservation"]["id"] == result["reservation"]["id"]
    assert len(store.list(RESERVATIONS, owner)) == 1
    other = purchase(procurement, actor=member)
    with pytest.raises(ConflictError, match="幂等键"):
        reserve(service, member, other, plan, "shared-key")
    owned_by_admin = purchase(procurement)
    with pytest.raises(AccessError):
        reserve(service, member, owned_by_admin, plan, "shared-key")


@pytest.mark.parametrize("currency,amount,valid", [
    ("CNY", "0", True), ("CNY", "1.23", True), ("CNY", "1.001", False),
    ("JPY", "1", True), ("JPY", "1.1", False),
])
def test_currency_precision_and_zero_amount(procurement, currency, amount, valid):
    _, owner, _, _, _, _, _, service = procurement
    plan = budget(procurement, "100", currency)
    request = purchase(procurement, amount, currency=currency)
    if valid:
        assert reserve(service, owner, request, plan)["reservation"]["amount"] == str(amount)
    else:
        with pytest.raises(ValueError, match="小数"):
            reserve(service, owner, request, plan)


def test_large_budget_totals_keep_small_reservations_when_subtracting(procurement):
    _, owner, _, _, _, _, _, service = procurement
    plan = budget(procurement, "2000000000000000000000000000000")
    reserve(service, owner, purchase(procurement, "0.01"), plan, "small")
    reserve(service, owner, purchase(procurement, "1000000000000000000000000000000"), plan, "large")
    summary = service.summary(owner, plan["id"])
    assert summary["available_amount"] == "999999999999999999999999999999.99"
    with pytest.raises(ConflictError, match="剩余额度不足"):
        reserve(service, owner, purchase(procurement, "1000000000000000000000000000000"), plan, "cannot-drop-small-fraction")


@pytest.mark.parametrize("value", [float("nan"), float("inf"), -float("inf"), True, "01", -1])
def test_invalid_numeric_values_are_rejected(value):
    with pytest.raises(ValueError):
        number(value, "金额", currency="CNY")


def test_missing_or_different_currency_does_not_guess_conversion(procurement):
    _, owner, _, _, _, _, _, service = procurement
    plan = budget(procurement)
    with pytest.raises(ValueError, match="币种"):
        reserve(service, owner, purchase(procurement, currency="USD"), plan)
    with pytest.raises(ValueError, match="币种"):
        reserve(service, owner, purchase(procurement, currency=None), plan)
    with pytest.raises(ValidationError):
        Reserve.model_validate({"version": 1, "budget_record_id": "id", "idempotency_key": "key", "amount": 1})


def test_concurrent_budget_requests_do_not_overreserve(procurement):
    store, owner, member, _, _, _, _, service = procurement
    plan = budget(procurement, "100")
    purchases = [purchase(procurement, "60", actor=actor) for actor in (owner, member)]
    gate = Barrier(2)

    def attempt(pair):
        actor, request = pair
        gate.wait(timeout=5)
        try:
            return reserve(service, actor, request, plan, "concurrent-" + actor.user_id)
        except ConflictError:
            return None

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(attempt, zip((owner, member), purchases, strict=True)))
    assert sum(result is not None for result in results) == 1
    assert service.summary(owner, plan["id"])["reserved_amount"] == "60"
    assert len(store.list(RESERVATIONS, owner)) == 1


def test_posted_receipts_accumulate_acceptance_and_track_rejected_replacements(procurement):
    store, owner, _, _, records, _, _, service = procurement
    request = purchase(procurement, quantity=10, approve=True)
    one = receipt(procurement, request, accepted=4, rejected=6)
    result = post(service, owner, one)
    assert result["summary"]["accepted_quantity"] == "4"
    assert result["summary"]["rejected_quantity"] == "6"
    assert result["summary"]["remaining_quantity"] == "6"
    assert post(service, owner, one)["replayed"] is True
    with pytest.raises(ConflictError, match="已经登记"):
        post(service, owner, result["receipt"], "different-key")
    with pytest.raises(ConflictError):
        records.archive(owner, one["id"], result["receipt"]["version"])
    two = receipt(procurement, request, accepted=6, rejected=2)
    result2 = post(service, owner, two, "replacement")
    assert result2["summary"]["accepted_quantity"] == "10"
    assert result2["summary"]["rejected_quantity"] == "8"
    assert result2["summary"]["remaining_quantity"] == "0"
    summary = service.summary(owner, two["id"])
    assert summary["kind"] == "receipt"
    assert summary["purchase_summary"]["record_id"] == request["id"]
    assert len(store.list(POSTINGS, owner)) == 2


def test_unapproved_overquantity_and_empty_receipts_do_not_post(procurement):
    store, owner, _, _, _, _, _, service = procurement
    unapproved_purchase = purchase(procurement)
    one = receipt(procurement, unapproved_purchase)
    with pytest.raises(ConflictError, match="审批"):
        post(service, owner, one)
    request = purchase(procurement, quantity=2, approve=True)
    unapproved_receipt = receipt(procurement, request, approve=False)
    with pytest.raises(ConflictError, match="审批"):
        post(service, owner, unapproved_receipt)
    with pytest.raises(ConflictError, match="超过"):
        post(service, owner, receipt(procurement, request, accepted=3))
    with pytest.raises(ValueError, match="全部为零"):
        post(service, owner, receipt(procurement, request, accepted=0))
    assert store.list(POSTINGS, owner) == []


def test_post_receipt_checks_scope_and_both_record_authorities(procurement):
    _, owner, member, outsider, _, _, _, service = procurement
    request = purchase(procurement, approve=True)
    private_receipt = receipt(procurement, request, scope="private")
    with pytest.raises(AccessError, match="相同可见范围"):
        post(service, owner, private_receipt)
    foreign_receipt = receipt(procurement, request, actor=member)
    with pytest.raises(AccessError):
        post(service, member, foreign_receipt)
    with pytest.raises(NotFoundError):
        post(service, outsider, foreign_receipt)
    assert post(service, owner, foreign_receipt)["posting"]["status"] == "posted"


def test_posting_is_version_fenced_and_private_data_cannot_be_queried(procurement):
    store, owner, member, _, _, _, _, service = procurement
    request = purchase(procurement, approve=True, scope="private")
    one = receipt(procurement, request)
    with pytest.raises(ConflictError, match="版本"):
        service.post_receipt(owner, one["id"], {"version": one["version"] - 1, "idempotency_key": "stale"})
    with pytest.raises(AccessError):
        service.summary(member, one["id"])
    assert store.list(POSTINGS, owner) == []
