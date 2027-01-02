"""Persistent local reconciliation, with current chain authorization and facts.

The inherited revenue fixture hashes actual local files. These checks never imply
bank settlement or a posted accounting entry.
"""

import uuid
from datetime import datetime
from zoneinfo import ZoneInfo

import pytest
import test_enterprise_revenue as revenue_tests
from pydantic import ValidationError

from hive.auth import Auth
from hive.enterprise.permissions import AccessPolicy
from hive.enterprise.reconciliation import ReconciliationService
from hive.enterprise.records import RECORDS
from hive.enterprise.revenue_base import RECEIPTS, SOURCES
from hive.store import AccessError, ConflictError, NotFoundError

revenue_fixture = revenue_tests.revenue


@pytest.fixture
def reconciliation(request):
    case = request.getfixturevalue("revenue_fixture")
    return case, ReconciliationService(case.store, case.materials, case.service)


def act(service, user, case, action, key, evidence="核对固定原始凭据与当前本地账项后留下处理依据。", **extra):
    return service.action(user, case["id"], {
        "version": case["version"], "idempotency_key": key, "action": action,
        "evidence": evidence, **extra,
    })["case"]


def scan(service, user, record, key="explicit-scan", as_of="2026-11-10"):
    return service.scan(user, {"record_id": record["id"], "as_of": as_of,
                              "timezone": "Asia/Shanghai", "idempotency_key": key})


def overdue(case):
    chain = case.chain()
    acceptance = case.accept(chain, "aging-accept-" + uuid.uuid4().hex)["acceptance"]
    record = case.create("receivable", {
        "counterparty": chain["customer"]["values"]["company_name"],
        "amount": "1000", "currency": "CNY", "due_date": "2026-11-01",
    })
    recognition = case.recognize(record, acceptance, "aging-recognize-" + uuid.uuid4().hex)["recognition"]
    return chain, record, recognition


def snapshot(case):
    with case.store._read_snapshot() as connection:
        documents = [tuple(row) for row in connection.execute(
            "SELECT kind,id,data,version,updated_at FROM documents WHERE tenant_id=? ORDER BY kind,id",
            (case.owner.tenant_id,),
        )]
        events = [tuple(row) for row in connection.execute(
            "SELECT id,event_type,payload FROM events WHERE tenant_id=? ORDER BY id", (case.owner.tenant_id,),
        )]
    return documents, events


def test_duplicate_submission_keeps_candidate_and_original_with_command_recovery(reconciliation):
    case, service = reconciliation
    chain, _, record, recognition = case.prepared()
    body = case.collect_body(chain, record, recognition, "400", "first-local-source")
    recorded = service.submit_receipt(case.owner, body)
    assert recorded["outcome"] == "recorded"
    original = case.store.get(RECEIPTS, recorded["receipt"]["id"], case.owner)
    candidate = {**body, "version": case.current(record)["version"],
                 "amount": "600", "evidence": "第二份人工原始凭据金额600，需核查是否重复来源。",
                 "idempotency_key": "candidate-source"}
    result = service.submit_receipt(case.owner, candidate)
    assert result["outcome"] == "needs_review"
    review = result["case"]
    assert review["kind"] == "duplicate_source" and review["state"] == "open"
    assert "600" in str(review["origin"]) and candidate["evidence"] in str(review["origin"])
    assert original["id"] in str(review)
    assert case.store.get(RECEIPTS, original["id"], case.owner) == original
    assert len(case.store.list(RECEIPTS, case.owner)) == len(case.store.list(SOURCES, case.owner)) == 1
    replay = service.submit_receipt(case.owner, candidate)
    assert replay["replayed"] and replay["case"]["id"] == review["id"]
    same_candidate = service.submit_receipt(case.owner, {**candidate, "idempotency_key": "another-transport-key"})
    assert same_candidate["case"]["id"] == review["id"]
    assert service.cases(case.owner)["total"] == 1
    recovered = service.command_status(case.owner, candidate["idempotency_key"])
    assert recovered["found"] and review["id"] in str(recovered)
    assert service.command_status(case.owner, "not-submitted")["found"] is False
    with pytest.raises(ConflictError):
        service.submit_receipt(case.owner, {**candidate, "amount": "700"})
    # The legacy API retains its explicit duplicate rejection contract.
    with pytest.raises(ConflictError):
        case.service.record_collection(case.owner, {**candidate, "idempotency_key": "legacy-duplicate"})


def test_submit_recovers_a_successful_legacy_command_without_a_false_duplicate(reconciliation):
    case, service = reconciliation
    chain, _, record, recognition = case.prepared()
    body = case.collect_body(chain, record, recognition, "400", "legacy-response-lost")
    original = case.service.record_collection(case.owner, body)["receipt"]
    recovered = service.submit_receipt(case.owner, body)
    assert recovered["outcome"] == "recorded"
    assert recovered["receipt"]["id"] == original["id"] and recovered.get("case") is None
    assert service.cases(case.owner)["total"] == 0
    assert service.submit_receipt(case.owner, body)["replayed"]
    assert case.service.record_collection(case.owner, body)["replayed"]
    assert len(case.store.list(RECEIPTS, case.owner)) == 1
    with pytest.raises(ConflictError):
        service.submit_receipt(case.owner, {**body, "amount": "500"})
    assert service.cases(case.owner)["total"] == 0


def test_amount_difference_requires_current_correction_and_evidence_to_resolve(reconciliation):
    case, service = reconciliation
    chain, _, record, recognition = case.prepared()
    result = service.submit_receipt(case.owner, case.collect_body(chain, record, recognition, "1001", "excess"))
    assert result["outcome"] == "needs_review"
    review, receipt = result["case"], result["receipt"]
    assert review["kind"] == "receipt_difference" and "overpayment" in str(review["current"])
    origin = review["origin"]
    review = act(service, case.owner, review, "comment", "explain-only")
    with pytest.raises(ConflictError):
        act(service, case.owner, review, "resolve", "cannot-fake-repair", disposition="corrected")
    with pytest.raises((ValueError, ValidationError, ConflictError)):
        act(service, case.owner, review, "resolve", "wrong-disposition", disposition="documented_not_duplicate")
    case.reverse("receipt", receipt, "void-incorrect-evidence")
    current = service.get(case.owner, review["id"])["case"]
    closed = act(service, case.owner, current, "resolve", "verified-void", disposition="corrected")
    assert closed["state"] == "resolved"
    assert closed["origin"] == origin
    assert len(closed["history"]) >= 3
    assert case.store.get(RECEIPTS, receipt["id"], case.owner)["amount"] == "1001"


def test_manual_duplicate_disposition_records_explanation_without_creating_money(reconciliation):
    case, service = reconciliation
    chain, _, record, recognition = case.prepared()
    body = case.collect_body(chain, record, recognition, "400", "same-source")
    service.submit_receipt(case.owner, body)
    duplicate = service.submit_receipt(case.owner, {
        **body, "version": case.current(record)["version"], "idempotency_key": "same-source-candidate",
    })["case"]
    with pytest.raises((ValueError, ValidationError, ConflictError)):
        act(service, case.owner, duplicate, "resolve", "too-short", evidence="已核对",
            disposition="documented_not_duplicate")
    closed = act(service, case.owner, duplicate, "resolve", "documented-review",
                 evidence="已核对原凭据，候选仅是人工再次提交的相同材料，没有另行登记第二笔收款。",
                 disposition="documented_not_duplicate")
    assert closed["state"] == "resolved"
    assert len(case.store.list(RECEIPTS, case.owner)) == 1
    assert case.service.summary(case.owner, record["id"])["totals"]["matched_amount"] == "0"


def test_legacy_match_discovers_new_difference_and_reopens_after_balance_changes(reconciliation):
    case, service = reconciliation
    chain, _, record, recognition = case.prepared()
    first = case.collect(chain, record, recognition, "600", "first-pending")["receipt"]
    second = case.collect(chain, record, recognition, "600", "second-pending")["receipt"]
    assert service.cases(case.owner)["total"] == 0
    immutable = case.store.get(RECEIPTS, second["id"], case.owner)
    match = case.match(first, "first-confirmed")["match"]
    reviews = service.cases(case.owner)["items"]
    assert len(reviews) == 1
    review = reviews[0]
    assert review["kind"] == "receipt_difference"
    assert second["id"] in str(review) and "overpayment" in str(review["current"])
    case.reverse("match", match, "restore-balance")
    current = service.get(case.owner, review["id"])["case"]
    closed = act(service, case.owner, current, "resolve", "balance-verified", disposition="corrected")
    assert closed["state"] == "resolved"
    case.match(first, "first-confirmed-again")
    reopened = service.get(case.owner, review["id"])["case"]
    assert reopened["state"] in {"open", "in_progress"}
    assert case.store.get(RECEIPTS, second["id"], case.owner) == immutable


def test_documented_duplicate_reopens_when_original_is_voided_and_source_is_replaced(reconciliation):
    case, service = reconciliation
    chain, _, record, recognition = case.prepared()
    original_body = case.collect_body(chain, record, recognition, "400", "replace-source")
    receipt = service.submit_receipt(case.owner, original_body)["receipt"]
    immutable = case.store.get(RECEIPTS, receipt["id"], case.owner)
    candidate = {**original_body, "version": case.current(record)["version"],
                 "amount": "500", "idempotency_key": "replace-candidate"}
    review = service.submit_receipt(case.owner, candidate)["case"]
    origin = review["origin"]
    closed = act(service, case.owner, review, "resolve", "replace-documented",
                 evidence="已按人工原始资料核实候选信息，保留来源冲突并明确记录当前复核结论和限制。",
                 disposition="documented_not_duplicate")
    assert closed["state"] == "resolved"
    case.reverse("receipt", receipt, "void-original-for-replacement")
    service.tick()
    reopened = service.get(case.owner, review["id"])["case"]
    assert reopened["state"] == "open"
    closed_again = act(service, case.owner, reopened, "resolve", "original-void-verified", disposition="corrected")
    assert closed_again["state"] == "resolved"
    replacement = service.submit_receipt(case.owner, {
        **candidate, "version": case.current(record)["version"], "idempotency_key": "explicit-replacement",
        "replaces_receipt_id": receipt["id"],
    })["receipt"]
    service.tick()
    after = service.get(case.owner, review["id"])["case"]
    assert after["state"] == "open"
    assert after["origin"] == origin
    assert after["current"]["source_receipt_id"] == replacement["id"]
    assert len(after["history"]) > len(closed_again["history"])
    assert case.store.get(RECEIPTS, receipt["id"], case.owner) == immutable


def test_source_content_change_invalidates_review_while_version_only_change_does_not(reconciliation):
    case, service = reconciliation
    chain, _, record, recognition = case.prepared()
    body = case.collect_body(chain, record, recognition, "400", "content-sensitive-source")
    receipt = service.submit_receipt(case.owner, body)["receipt"]
    review = service.submit_receipt(case.owner, {
        **body, "version": case.current(record)["version"], "idempotency_key": "content-candidate",
    })["case"]
    closed = act(service, case.owner, review, "resolve", "content-reviewed",
                 evidence="已复核原始来源和全部业务内容，候选为同一资料再次提交，保留当前复核依据和边界。",
                 disposition="documented_not_duplicate")
    project = case.current(chain["project"])
    # A trusted legacy importer can advance a source row independently of the
    # business editor. An unchanged payload/version bump is not a new fact.
    unchanged = case.store.update(RECORDS, project["id"], case.owner,
                                  {"values": project["values"]}, project["version"])
    service.tick()
    stable = service.get(case.owner, review["id"])["case"]
    assert stable["state"] == "resolved" and stable["version"] == closed["version"]
    original_receipt = case.store.get(RECEIPTS, receipt["id"], case.owner)
    case.store.update(RECORDS, project["id"], case.owner,
                      {"values": {**unchanged["values"], "scope": "导入核实后更新的合同成果范围"}}, unchanged["version"])
    invalid = service.get(case.owner, review["id"])["case"]
    assert invalid["state"] == "open" and not invalid["resolution_valid"]
    service.tick()
    reopened = service.get(case.owner, review["id"])["case"]
    assert reopened["state"] == "open" and reopened["origin"] == review["origin"]
    assert reopened["current"]["source_fingerprint"] != closed["current"]["source_fingerprint"]
    assert len(reopened["history"]) > len(closed["history"])
    retained_resolution = next(item for item in reopened["history"] if item["action"] == "resolve")
    assert retained_resolution["disposition"] == "documented_not_duplicate"
    assert retained_resolution["facts"] == closed["current"]
    assert retained_resolution["state_before"] == "open" and retained_resolution["state_after"] == "resolved"
    assert retained_resolution["command_id"]
    assert case.store.get(RECEIPTS, receipt["id"], case.owner) == original_receipt


def test_duplicate_review_reopens_for_original_recognition_and_acceptance_reversals(reconciliation):
    case, service = reconciliation
    first_chain, first_acceptance, first_record, first_recognition = case.prepared()
    receipt_body = case.collect_body(first_chain, first_record, first_recognition, "400", "upstream-source")
    original_receipt = service.submit_receipt(case.owner, receipt_body)["receipt"]
    candidate_chain = case.chain()
    candidate_acceptance = case.accept(candidate_chain, "upstream-candidate-accept")["acceptance"]
    candidate_record = case.receivable(candidate_chain)
    candidate_recognition = case.recognize(candidate_record, candidate_acceptance, "upstream-candidate-recognize")["recognition"]
    candidate = case.collect_body(candidate_chain, candidate_record, candidate_recognition, "500", "upstream-candidate")
    candidate["source_reference"] = receipt_body["source_reference"]
    review = service.submit_receipt(case.owner, candidate)["case"]
    case.reverse("receipt", original_receipt, "upstream-original-void")
    service.tick()
    current = service.get(case.owner, review["id"])["case"]
    closed = act(service, case.owner, current, "resolve", "upstream-reviewed-void", disposition="corrected")
    assert closed["current"]["source_ledger"][first_recognition["id"]]["recognition_active"]
    assert closed["current"]["source_ledger"][candidate_recognition["id"]]["recognition_active"]
    case.reverse("recognition", first_recognition, "upstream-recognition-reversed")
    service.tick()
    reopened = service.get(case.owner, review["id"])["case"]
    assert reopened["state"] == "open"
    assert not reopened["current"]["source_ledger"][first_recognition["id"]]["recognition_active"]
    assert reopened["current"]["source_ledger"][candidate_recognition["id"]]["recognition_active"]
    closed_again = act(service, case.owner, reopened, "resolve", "upstream-recognition-reviewed", disposition="corrected")
    case.reverse("acceptance", first_acceptance, "upstream-acceptance-reversed")
    service.tick()
    after_acceptance = service.get(case.owner, review["id"])["case"]
    assert after_acceptance["state"] == "open"
    assert not after_acceptance["current"]["source_ledger"][first_recognition["id"]]["acceptance_active"]
    assert after_acceptance["origin"] == review["origin"]
    assert len(after_acceptance["history"]) > len(closed_again["history"])
    retained_resolutions = [item for item in after_acceptance["history"] if item["action"] == "resolve"]
    assert len(retained_resolutions) == 2
    assert all(item["disposition"] == "corrected" and item["command_id"] for item in retained_resolutions)
    assert retained_resolutions[0]["facts"] == closed["current"]
    assert retained_resolutions[1]["facts"] == closed_again["current"]


def test_assignee_work_is_separate_from_business_write_authority(reconciliation):
    case, service = reconciliation
    chain, _, record, recognition = case.prepared()
    review = service.submit_receipt(case.owner, case.collect_body(chain, record, recognition, "1001", "work"))["case"]
    with pytest.raises(AccessError):
        act(service, case.member, review, "comment", "unassigned-member")
    assigned = act(service, case.owner, review, "assign", "assign-member", assignee_id=case.member.user_id)
    assert assigned["history"][-1]["previous_assignee_id"] == case.owner.user_id
    started = act(service, case.member, assigned, "start", "start-work")
    assert started["state"] == "in_progress"
    commented = act(service, case.member, started, "comment", "document-work")
    assert len(commented["history"]) > len(started["history"])
    with pytest.raises(AccessError):
        service.submit_receipt(case.member, case.collect_body(chain, record, recognition, "10", "not-business-owner"))
    transferred = act(service, case.member, commented, "assign", "return-work", assignee_id=case.owner.user_id)
    assert transferred["assignee_id"] == case.owner.user_id
    with pytest.raises(AccessError):
        act(service, case.member, transferred, "comment", "former-assignee")
    with pytest.raises((AccessError, NotFoundError, ValueError)):
        act(service, case.owner, transferred, "assign", "foreign-assignee", assignee_id=case.outsider.user_id)


def test_overdue_current_local_balance_closes_then_reopens_after_match_reversal(reconciliation):
    case, service = reconciliation
    chain, record, recognition = overdue(case)
    result = scan(service, case.owner, record)
    review = next(item for item in result["cases"] if item["kind"] == "overdue")
    assert review["state"] == "open" and "1000" in str(review["current"])
    origin = review["origin"]
    receipt = service.submit_receipt(case.owner, case.collect_body(chain, record, recognition, "1000", "fully-paid"))["receipt"]
    matched = case.match(receipt, "close-local-balance")["match"]
    current = service.get(case.owner, review["id"])["case"]
    closed = act(service, case.owner, current, "resolve", "confirmed-local-zero", disposition="corrected")
    assert closed["state"] == "resolved"
    case.reverse("match", matched, "reopen-local-balance")
    reopened = service.get(case.owner, review["id"])["case"]
    assert reopened["state"] in {"open", "in_progress"}
    assert reopened["origin"] == origin
    assert len(reopened["history"]) > len(closed["history"])
    assert "1000" in str(reopened["current"])


def test_scan_uses_explicit_past_as_of_and_ignores_future_due_date(reconciliation):
    case, service = reconciliation
    _, _, future_record, _ = case.prepared()
    result = scan(service, case.owner, future_record, "future-due")
    assert not [item for item in result["cases"] if item["kind"] == "overdue"]
    _, past_record, _ = overdue(case)
    body = {"record_id": past_record["id"], "as_of": "2026-11-10", "timezone": "Asia/Shanghai",
            "idempotency_key": "past-due"}
    result = service.scan(case.owner, body)
    replay = service.scan(case.owner, body)
    assert replay["replayed"] and {item["id"] for item in result["cases"]} == {item["id"] for item in replay["cases"]}
    with pytest.raises((ValueError, ValidationError)):
        service.scan(case.owner, {**body, "idempotency_key": "unknown-zone", "timezone": "No/Such_Zone"})
    with pytest.raises((ValueError, ValidationError)):
        service.scan(case.owner, {**body, "idempotency_key": "invalid-date", "as_of": "2026-02-30"})
    with pytest.raises((ValueError, ValidationError)):
        service.scan(case.owner, {**body, "idempotency_key": "future-asof", "as_of": "2099-12-31"})


def test_as_of_before_recognition_cannot_create_a_historical_overdue_fact(reconciliation):
    case, service = reconciliation
    _, record, recognition = overdue(case)
    assert recognition["recognized_date"] == "2026-11-10"
    before = scan(service, case.owner, record, "before-recognized", as_of="2026-11-02")
    assert before["cases"] == []
    current = scan(service, case.owner, record, "after-recognized", as_of="2026-11-10")
    assert [item["kind"] for item in current["cases"]] == ["overdue"]


@pytest.mark.parametrize("object_key,field", [("contract", None), ("receivable", "amount"), ("deliverable", None)])
def test_list_detail_action_and_recovery_recheck_entire_current_chain(reconciliation, object_key, field):
    case, service = reconciliation
    chain, _, record, recognition = case.prepared()
    body = case.collect_body(chain, record, recognition, "1001", "visible-original")
    review = service.submit_receipt(case.owner, body)["case"]
    policy = {"version": 0, "fields": {field: {"read": []}}} if field else {"version": 0, "actions": {"read": []}}
    AccessPolicy(case.store).save(case.owner, object_key, policy)
    listing = service.cases(case.owner)
    assert listing["total"] == 0 and listing["items"] == []
    assert review["id"] not in str(listing)
    for operation in (
        lambda: service.get(case.owner, review["id"]),
        lambda: service.command_status(case.owner, body["idempotency_key"]),
        lambda: act(service, case.owner, review, "comment", "denied-after-revoke"),
        lambda: service.submit_receipt(case.owner, body),
    ):
        with pytest.raises(AccessError):
            operation()


def test_private_chain_and_foreign_tenant_do_not_leak_case_counts(reconciliation):
    case, service = reconciliation
    chain, _, record, recognition = case.prepared(scope="private")
    review = service.submit_receipt(case.owner, case.collect_body(chain, record, recognition, "1001", "private-source"))["case"]
    for actor in (case.member, case.outsider):
        listing = service.cases(actor, search="private-source")
        assert listing["total"] == 0 and listing["items"] == []
        assert review["id"] not in str(listing)
        with pytest.raises((AccessError, NotFoundError)):
            service.get(actor, review["id"])


def test_source_collision_with_another_private_owner_cannot_reveal_or_persist_candidate(reconciliation):
    case, service = reconciliation
    chain, _, record, recognition = case.prepared(scope="private")
    body = case.collect_body(chain, record, recognition, "400", "private-source-head")
    service.submit_receipt(case.owner, body)
    other_chain = case.chain(scope="private", actor=case.member)
    accept_body = {"version": other_chain["deliverable"]["version"], "material_id": other_chain["material_id"],
                   "accepted_date": "2026-11-10", "confirmed_by": "私有资料所有者", "evidence": "核验所有者自己的固定成果文件。",
                   "idempotency_key": "member-private-accept"}
    for name in ("contract", "obligation", "project", "customer"):
        accept_body[name + "_id"] = other_chain[name]["id"]
        accept_body[name + "_version"] = other_chain[name]["version"]
    acceptance = case.service.accept_deliverable(case.member, other_chain["deliverable"]["id"], accept_body)["acceptance"]
    other_record = case.receivable(other_chain, actor=case.member)
    other_recognition = case.service.recognize_receivable(case.member, other_record["id"], {
        "version": other_record["version"], "acceptance_id": acceptance["id"], "recognized_date": "2026-11-10",
        "evidence": "按已批准的私有成果确认自己的本地应收。", "idempotency_key": "member-private-recognize",
    })["recognition"]
    candidate = {**body, "version": case.current(other_record, case.member)["version"],
                 "recognition_id": other_recognition["id"], "customer_id": other_chain["customer"]["id"],
                 "idempotency_key": "private-owner-collision"}
    before = snapshot(case)
    with pytest.raises((AccessError, NotFoundError)):
        service.submit_receipt(case.member, candidate)
    assert snapshot(case) == before
    assert service.cases(case.member)["total"] == 0
    assert service.command_status(case.member, candidate["idempotency_key"])["found"] is False


def test_case_action_replay_version_guard_and_identity_generation(reconciliation):
    case, service = reconciliation
    chain, _, record, recognition = case.prepared()
    review = service.submit_receipt(case.owner, case.collect_body(chain, record, recognition, "1001", "generation"))["case"]
    assigned = act(service, case.owner, review, "assign", "assign-generation", assignee_id=case.member.user_id)
    body = {"version": assigned["version"], "action": "comment", "idempotency_key": "comment-generation",
            "evidence": "记录当前核对过程，保留处理依据。"}
    first = service.action(case.member, review["id"], body)
    replay = service.action(case.member, review["id"], body)
    assert replay["replayed"] and replay["case"]["version"] == first["case"]["version"]
    with pytest.raises(ConflictError):
        service.action(case.member, review["id"], {**body, "idempotency_key": "stale-case-version"})
    auth = Auth(case.store)
    auth.set_member_status(case.owner, case.member.user_id, {"version": 0, "enabled": False, "reason": "停止对账身份"})
    auth.set_member_status(case.owner, case.member.user_id, {"version": 1, "enabled": True, "reason": "重新启用需刷新"})
    with pytest.raises(AccessError):
        service.action(case.member, review["id"], body)
    current = case.store.principal(case.member.user_id)
    assert service.action(current, review["id"], body)["replayed"]


def test_tick_is_fact_deduplicated_and_does_not_manufacture_receipts(reconciliation):
    case, service = reconciliation
    _, record, _ = overdue(case)
    scan(service, case.owner, record)
    before = service.cases(case.owner)
    now = datetime(2026, 11, 10, 0, 0, tzinfo=ZoneInfo("UTC"))
    service.tick(now=now, limit=100)
    after_first = service.cases(case.owner)
    service.tick(now=now, limit=100)
    after_second = service.cases(case.owner)
    assert [item["id"] for item in before["items"]] == [item["id"] for item in after_first["items"]]
    assert [(item["id"], item["version"]) for item in after_first["items"]] == [
        (item["id"], item["version"]) for item in after_second["items"]]
    assert case.store.list(RECEIPTS, case.owner) == []


def test_worker_keeps_transferred_team_work_after_original_owner_is_disabled(reconciliation):
    case, service = reconciliation
    chain = case.chain(actor=case.member)
    acceptance = case.accept(chain)["acceptance"]
    record = case.receivable(chain, actor=case.member)
    recognition = case.recognize(record, acceptance, actor=case.member)["recognition"]
    body = case.collect_body(chain, record, recognition, "400", "departing-owner-source")
    receipt = service.submit_receipt(case.member, body)["receipt"]
    review = service.submit_receipt(case.member, {
        **body, "version": case.current(record)["version"], "idempotency_key": "departing-owner-candidate",
    })["case"]
    assigned = act(service, case.member, review, "assign", "responsibility-transfer", assignee_id=case.owner.user_id)
    closed = act(service, case.member, assigned, "resolve", "review-before-departure",
                 evidence="已逐项核对相同来源，候选只是再次提交，未登记第二笔本地收款。",
                 disposition="documented_not_duplicate")
    Auth(case.store).set_member_status(case.owner, case.member.user_id, {
        "version": 0, "enabled": False, "reason": "原负责人已停用，工作责任已显式转交。",
    })
    case.reverse("receipt", receipt, "transferred-source-void")
    result = service.tick()
    current = service.get(case.owner, closed["id"])["case"]
    assert result["processed"] >= 1
    assert current["state"] == "open" and not current["pending_fact_refresh"]
    assert len(current["history"]) > len(closed["history"])
    assert current["assignee_id"] == case.owner.user_id


def test_duplicate_capture_only_reads_old_team_chain_without_granting_business_write(reconciliation):
    case, service = reconciliation
    original_chain, _, original_record, original_recognition = case.prepared()
    original_body = case.collect_body(original_chain, original_record, original_recognition, "400", "read-old-source")
    original = service.submit_receipt(case.owner, original_body)["receipt"]
    chain = case.chain(actor=case.member)
    acceptance = case.accept(chain, "accept-candidate-owner")["acceptance"]
    record = case.receivable(chain, actor=case.member)
    recognition = case.recognize(record, acceptance, "recognize-candidate-owner", actor=case.member)["recognition"]
    body = case.collect_body(chain, record, recognition, "500", "new-target-candidate")
    body.update(source_system=original_body["source_system"], source_reference=original_body["source_reference"])
    result = service.submit_receipt(case.member, body)
    assert result["outcome"] == "needs_review"
    assert result["case"]["kind"] == "duplicate_source"
    assert len(case.store.list(RECEIPTS, case.member)) == 1
    assert case.current(record)["version"] == body["version"]
    with pytest.raises(AccessError):
        case.service.reverse(case.member, "receipt", original["id"], {
            "version": case.current(original_record)["version"], "idempotency_key": "cannot-edit-old-chain",
            "reason": "读取旧来源不授予修改旧业务链权限。",
        })


def test_late_submission_failure_rolls_back_receipt_case_command_and_events(reconciliation, monkeypatch):
    case, service = reconciliation
    chain, _, record, recognition = case.prepared()
    before = snapshot(case)
    original = case.store._create
    reached_case = []

    def fail_after_case(connection, kind, *args, **kwargs):
        document = original(connection, kind, *args, **kwargs)
        if "reconciliation" in kind and "case" in kind:
            reached_case.append(document["id"])
            raise RuntimeError("injected after persistent reconciliation case")
        return document

    monkeypatch.setattr(case.store, "_create", fail_after_case)
    with pytest.raises(RuntimeError, match="injected after persistent"):
        service.submit_receipt(case.owner, case.collect_body(chain, record, recognition, "1001", "atomic-case"))
    assert len(reached_case) == 1
    assert snapshot(case) == before


def test_late_action_failure_rolls_back_state_history_and_events(reconciliation, monkeypatch):
    case, service = reconciliation
    chain, _, record, recognition = case.prepared()
    review = service.submit_receipt(case.owner, case.collect_body(chain, record, recognition, "1001", "action-atomic"))["case"]
    before = snapshot(case)
    original = case.store._update
    reached_case = []

    def fail_after_update(connection, document, *args, **kwargs):
        result = original(connection, document, *args, **kwargs)
        if document["id"] == review["id"]:
            reached_case.append(document["id"])
            raise RuntimeError("injected after reconciliation state change")
        return result

    monkeypatch.setattr(case.store, "_update", fail_after_update)
    with pytest.raises(RuntimeError, match="injected after reconciliation state"):
        act(service, case.owner, review, "start", "atomic-start")
    assert len(reached_case) == 1
    assert snapshot(case) == before
