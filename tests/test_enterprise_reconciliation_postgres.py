"""Real PostgreSQL reconciliation races and transaction boundaries.

The imported fixture starts PostgreSQL when no explicit test database is supplied.
Missing PostgreSQL tooling fails these acceptance checks instead of skipping them.
"""

import uuid

import pytest
import test_enterprise_revenue_postgres as revenue_tests

from hive.enterprise.permissions import AccessPolicy
from hive.enterprise.reconciliation import ReconciliationService
from hive.enterprise.revenue_base import RECEIPTS, SOURCES
from hive.store import AccessError, ConflictError

revenue_pg_fixture = revenue_tests.revenue_pg
revenue_pg_store = revenue_tests.revenue_pg_store
revenue_pg_url = revenue_tests.revenue_pg_url
durable_snapshot = revenue_tests.durable_snapshot
prepared = revenue_tests.prepared
simultaneous = revenue_tests.simultaneous
successful = revenue_tests.successful


@pytest.fixture
def reconciliation_pg(request):
    case = request.getfixturevalue("revenue_pg_fixture")
    return case, ReconciliationService(case.store, case.materials, case.service)


def test_postgres_two_source_submissions_keep_one_receipt_and_one_durable_candidate(reconciliation_pg):
    case, service = reconciliation_pg
    chain, _, record, recognition = prepared(case)
    body = case.collection_request(chain, record, recognition, "400", key="first-submission", source="race-source")
    second = {**body, "idempotency_key": "second-submission", "amount": "500"}
    results = simultaneous(
        lambda: service.submit_receipt(case.owner, body),
        lambda: service.submit_receipt(case.second, second),
    )
    assert len(successful(results)) == 2
    assert {item["outcome"] for item in results} == {"recorded", "needs_review"}
    receipts = case.store.list(RECEIPTS, case.owner)
    assert len(receipts) == len(case.store.list(SOURCES, case.owner)) == 1
    review = next(item["case"] for item in results if item["outcome"] == "needs_review")
    assert review["kind"] == "duplicate_source"
    assert service.cases(case.owner)["total"] == 1
    assert review["id"] == service.get(case.second, review["id"])["case"]["id"]
    assert receipts[0]["id"] in str(review)


def test_postgres_same_command_two_admins_recovers_one_case_and_receipt(reconciliation_pg):
    case, service = reconciliation_pg
    chain, _, record, recognition = prepared(case)
    body = case.collection_request(chain, record, recognition, "1001", key="same-review-command", source="review-source")
    results = simultaneous(*(
        lambda actor=actor: service.submit_receipt(actor, body)
        for actor in (case.owner, case.second)
    ))
    assert len(successful(results)) == 2
    assert sum(item["replayed"] for item in results) == 1
    assert len({item["case"]["id"] for item in results}) == 1
    assert len({item["receipt"]["id"] for item in results}) == 1
    assert len(case.store.list(RECEIPTS, case.owner)) == 1
    assert service.cases(case.owner)["total"] == 1
    recovered = service.command_status(case.second, body["idempotency_key"])
    assert recovered["found"] and results[0]["case"]["id"] in str(recovered)


def test_postgres_reconciliation_and_legacy_receipts_share_source_serialization(reconciliation_pg):
    case, service = reconciliation_pg
    chain, _, record, recognition = prepared(case)
    original = case.collection_request(chain, record, recognition, "400", key="legacy-race", source="shared-source-lock")
    candidate = {**original, "amount": "500", "idempotency_key": "review-race"}
    results = simultaneous(
        lambda: case.service.record_collection(case.owner, original),
        lambda: service.submit_receipt(case.second, candidate),
    )
    assert not isinstance(results[1], Exception)
    assert len(case.store.list(RECEIPTS, case.owner)) == len(case.store.list(SOURCES, case.owner)) == 1
    if isinstance(results[0], ConflictError):
        assert results[1]["outcome"] == "recorded"
        assert service.cases(case.owner)["total"] == 0
    else:
        assert results[1]["outcome"] == "needs_review"
        assert service.cases(case.owner)["total"] == 1


def test_postgres_same_candidate_under_different_transport_keys_is_one_case(reconciliation_pg):
    case, service = reconciliation_pg
    chain, _, record, recognition = prepared(case)
    original = case.collection_request(chain, record, recognition, "400", source="deduplicated-source")
    service.submit_receipt(case.owner, original)
    candidate = {**original, "version": case.current(record)["version"], "amount": "500",
                 "evidence": "相同候选原始凭据由两名管理员并发再次提交，须按内容稳定去重。"}
    results = simultaneous(*(
        lambda actor=actor, key=key: service.submit_receipt(actor, {**candidate, "idempotency_key": key})
        for actor, key in ((case.owner, "candidate-one"), (case.second, "candidate-two"))
    ))
    assert len(successful(results)) == 2
    assert all(item["outcome"] == "needs_review" for item in results)
    assert len({item["case"]["id"] for item in results}) == 1
    assert service.cases(case.owner)["total"] == 1
    assert len(case.store.list(RECEIPTS, case.owner)) == 1


@pytest.mark.parametrize("duplicate", [False, True])
def test_postgres_late_case_failure_rolls_back_every_fact_command_and_event(reconciliation_pg, monkeypatch, duplicate):
    case, service = reconciliation_pg
    chain, _, record, recognition = prepared(case)
    body = case.collection_request(chain, record, recognition, "1001", key="atomic-review", source="atomic-source")
    if duplicate:
        service.submit_receipt(case.owner, {**body, "amount": "400", "idempotency_key": "original-source"})
        body["version"] = case.current(record)["version"]
    before = durable_snapshot(case)
    original = case.store._create
    reached_case = []

    def fail_after_case(connection, kind, *args, **kwargs):
        document = original(connection, kind, *args, **kwargs)
        if "reconciliation" in kind and "case" in kind:
            reached_case.append(document["id"])
            raise RuntimeError("injected after postgres reconciliation case")
        return document

    monkeypatch.setattr(case.store, "_create", fail_after_case)
    with pytest.raises(RuntimeError, match="injected after postgres"):
        service.submit_receipt(case.owner, body)
    assert len(reached_case) == 1
    assert durable_snapshot(case) == before


def test_postgres_concurrent_case_actions_fence_versions(reconciliation_pg):
    case, service = reconciliation_pg
    chain, _, record, recognition = prepared(case)
    review = service.submit_receipt(case.owner, case.collection_request(
        chain, record, recognition, "1001", source="action-source"))["case"]
    results = simultaneous(*(
        lambda actor=actor: service.action(actor, review["id"], {
            "version": review["version"], "idempotency_key": "comment-" + actor.user_id,
            "action": "comment", "evidence": "并发填写核对意见，保留版本冲突与获胜意见。",
        })
        for actor in (case.owner, case.second)
    ))
    assert len(successful(results)) == 1
    current = service.get(case.owner, review["id"])["case"]
    assert current["version"] == review["version"] + 1
    assert len(current["history"]) == len(review["history"]) + 1


def test_postgres_duplicate_authorizes_original_and_candidate_chains_before_persisting(reconciliation_pg):
    case, service = reconciliation_pg
    first_chain, _, first_record, first_recognition = prepared(case, actor=case.second)
    original = case.collection_request(first_chain, first_record, first_recognition, "400", source="hidden-original")
    service.submit_receipt(case.second, original)
    chain, _, record, recognition = prepared(case)
    candidate = case.collection_request(chain, record, recognition, "500", source="hidden-original")
    AccessPolicy(case.store).save(case.owner, "receivable", {
        "version": 0, "actions": {"read": [{"type": "owner"}]},
    })
    before = durable_snapshot(case)
    with pytest.raises(AccessError):
        service.submit_receipt(case.owner, candidate)
    assert durable_snapshot(case) == before
    assert service.cases(case.owner)["items"] == []


def test_postgres_candidate_payer_permission_revocation_hides_case_and_recovery(reconciliation_pg):
    case, service = reconciliation_pg
    chain, _, record, recognition = prepared(case)
    payer = case.create("customer", {"customer_code": uuid.uuid4().hex, "company_name": "另一个付款主体"})
    body = case.collection_request(chain, record, recognition, "400", key="payer-review", source="payer-source")
    body["customer_id"] = payer["id"]
    review = service.submit_receipt(case.owner, body)["case"]
    assert review["kind"] == "receipt_difference"
    AccessPolicy(case.store).save(case.owner, "customer", {
        "version": 0, "fields": {"company_name": {"read": []}},
    })
    listing = service.cases(case.owner)
    assert listing["items"] == [] and listing["total"] == 0
    for operation in (
        lambda: service.get(case.owner, review["id"]),
        lambda: service.command_status(case.owner, body["idempotency_key"]),
        lambda: service.submit_receipt(case.owner, body),
    ):
        with pytest.raises(AccessError):
            operation()


def test_postgres_case_balance_cannot_reveal_a_match_with_a_hidden_historical_source_chain(reconciliation_pg):
    case, service = reconciliation_pg
    old_chain, _, old_record, old_recognition = prepared(case, actor=case.second)
    old_receipt = case.collect(old_chain, old_record, old_recognition, "400", actor=case.second,
                               source="historical-source-chain")["receipt"]
    case.service.reverse(case.second, "receipt", old_receipt["id"], {
        "version": case.current(old_record)["version"], "reason": "显式纠正原始凭据关联的应收对象。",
        "idempotency_key": "void-historical-source",
    })
    chain, _, record, recognition = prepared(case)
    replacement_body = case.collection_request(chain, record, recognition, "400", source="historical-source-chain")
    replacement_body["replaces_receipt_id"] = old_receipt["id"]
    replacement = service.submit_receipt(case.owner, replacement_body)["receipt"]
    case.service.reconcile_collection(case.owner, replacement["id"], {
        "version": case.current(record)["version"], "idempotency_key": "match-replaced-source",
    })
    candidate_body = case.collection_request(chain, record, recognition, "1000", source="balance-sensitive-candidate")
    review = service.submit_receipt(case.owner, candidate_body)["case"]
    assert "600" in str(review["current"])
    AccessPolicy(case.store).save(case.owner, "receivable", {
        "version": 0, "actions": {"read": [{"type": "owner"}]},
    })
    # The visible current receivable alone cannot authorize a total derived from
    # the replacement's historical receipt on another owner's receivable.
    assert case.records.get(case.owner, record["id"])["id"] == record["id"]
    listing = service.cases(case.owner)
    assert listing["total"] == 0 and listing["items"] == []
    for operation in (
        lambda: service.get(case.owner, review["id"]),
        lambda: service.command_status(case.owner, candidate_body["idempotency_key"]),
    ):
        with pytest.raises(AccessError):
            operation()
