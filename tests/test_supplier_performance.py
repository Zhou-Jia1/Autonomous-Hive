"""Real L/M originals, approvals and additive supplier performance on both stores."""
import uuid
from copy import deepcopy
from datetime import date, timedelta
from types import SimpleNamespace

import pytest
from test_procurement_lot_smoke import decimal_case, decimal_pg_url, operations, project_cost  # noqa: F401
from test_procurement_lot_smoke import lots as lot_fixture
from test_procurement_lot_smoke import sourcing as sourcing_fixture

from hive.enterprise.permissions import AccessPolicy
from hive.enterprise.procurement import POSTINGS
from hive.enterprise.procurement_allocation_effects import ORDER_ISSUES
from hive.enterprise.procurement_effects import RETURNS
from hive.enterprise.supplier_governance_contract import PERFORMANCE_REVIEWS, PERFORMANCES
from hive.enterprise.supplier_performance import SupplierPerformanceService
from hive.enterprise.supplier_state import SupplierState
from hive.store import AccessError, ConflictError

lots = lot_fixture
sourcing = sourcing_fixture


def key():
    return uuid.uuid4().hex


def metrics(c, issue, line=None):
    service = SupplierPerformanceService(SupplierState(c.store, c.materials))
    with c.store._read_snapshot() as connection:
        user = service.base.admit(connection, c.user)
        return service.metrics(connection, user, "allocated" if line else "legacy", issue["id"],
                               line["id"] if line else None)


def post_batch(c, setup, issue, accepted="2", rejected="1", line=None):
    selected = [line] if line else issue["lines"]
    prepared = c.receipts.prepare(c.user, {"order_id": issue["order_id"], "version": issue["version"],
        "origin_versions": {p["id"]: c.current(p)["version"] for p in setup.originals},
        "lines": [{"order_line_id": row["id"], "accepted_quantity": accepted, "rejected_quantity": rejected,
                   "received_date": c.today.isoformat(), "evidence": "Actual synthetic receipt by original order line"}
                  for row in selected], "idempotency_key": key()})
    approved = []
    for receipt in prepared["receipts"]:
        c.file(receipt)
        approved.append(c.approve(c.current(receipt)))
    return c.receipts.post(c.user, prepared["batch"]["id"], {"version": prepared["batch"]["version"],
        "receipt_versions": {r["id"]: r["version"] for r in approved}, "idempotency_key": key()})


def revise_batch(c, setup, issue):
    quote_map = {p["id"]: c.quote(SimpleNamespace(purchase=p), supplied_by=setup.supplier,
        quantity="4", net_amount="150", tax_amount="15", freight_amount="5", total_amount="170")
        for p in setup.originals}
    source = c.orders.create_order(c.user, {"lot_id": setup.lot_id, "version": 1,
        "previous_issue_id": issue["id"], "lines": [{"allocation_id": line["allocation_id"],
        "quote_id": quote_map[line["purchase_id"]].source["id"]} for line in issue["lines"]],
        "selection_reason": "Actual approved revision, preserve prior receipt scope",
        "single_source_reason": "Same approved supplier", "idempotency_key": key()})["record"]
    material = c.file(source)
    source = c.approve(c.current(source))
    return c.orders.issue_order(c.user, source["id"], {"version": source["version"],
        "origin_versions": {p["id"]: c.current(p)["version"] for p in setup.originals},
        "order_number": issue["order_number"], "issue_date": c.today.isoformat(), "material_id": material["id"],
        "idempotency_key": key()})["order"]


def test_legacy_receipt_without_formal_link_is_unattributed_not_zero_failure(sourcing):
    c = sourcing
    old = c.setup(accepted=6, rejected=1)
    order = c.ready(old)
    issue = c.issue(old, order)[0]["order"]
    result = metrics(c, issue)
    assert result["coverage"]["status"] == "insufficient_unattributed"
    assert result["coverage"]["unattributed_posting_ids"] == [old.received.posting["id"]]
    assert result["on_time_order_ratio"] is None
    assert result["rejection_inspection_ratio"] is None
    assert result["gross_accepted_quantity"] == "0"


def test_returned_and_replaced_units_are_not_counted_twice_as_timely_fulfillment(lots):
    c = lots
    setup = c.setup()
    issue = setup.issued["order"]
    posted = post_batch(c, setup, issue)
    line = issue["lines"][0]
    posting = next(p for p in posted["postings"] if p["purchase_id"] == line["purchase_id"])
    old = SimpleNamespace(purchase=c.current({"id": line["purchase_id"]}),
        received=SimpleNamespace(source=c.current({"id": posting["receipt_id"]}), posting=posting))
    returned = c.create_return(old, "1")
    c.confirm(old, returned)
    post_batch(c, setup, issue, "1", "0", line)
    result = metrics(c, issue, line)
    assert result["gross_accepted_quantity"] == "3"
    assert result["confirmed_return_quantity"] == "1"
    assert result["net_accepted_quantity"] == "2"
    assert result["on_time_accepted_quantity"] == "2"
    assert result["on_time_order_ratio"] == "0.5"
    assert result['rejected_quantity'] == '1'
    assert result['rejection_inspection_ratio'] == '0.25'


def test_selected_issue_does_not_take_receipts_from_a_future_order_revision(lots):
    c = lots
    setup = c.setup()
    first = setup.issued["order"]
    post_batch(c, setup, first)
    revised = revise_batch(c, setup, first)
    post_batch(c, setup, revised, "1", "0")
    result = metrics(c, first, first["lines"][0])
    assert result["gross_accepted_quantity"] == "2"
    current = metrics(c, revised, revised["lines"][0])
    assert current["gross_accepted_quantity"] == "3"
    assert current["stable_order_line_id"] == revised["lines"][0]["allocation_id"]
    assert set(current["order_revision_ids"]) == {first["id"], revised["id"]}
    assert ORDER_ISSUES in {kind for kind, _ in current["_fact_refs"]}


def formal_legacy_link(c, old, issue, quantity="6"):
    from hive.enterprise.apps import APP_BY_KEY
    from hive.enterprise.procurement_invoices import ProcurementInvoiceService
    c.records.install(c.user, APP_BY_KEY['procurement_settlement'])
    service = ProcurementInvoiceService(c.store, c.materials)
    source = service.create_legacy_link(c.user, {'purchase_id': old.purchase['id'],
        'purchase_version': c.current(old.purchase)['version'], 'posting_id': old.received.posting['id'],
        'order_ref': {'kind': 'legacy', 'order_id': issue['order_id'], 'issue_id': issue['id']},
        'quantity': quantity, 'unit': '台', 'net_amount': '100', 'tax_amount': '10', 'freight_amount': '0',
        'reason': 'Actual internal manual assignment to this exact old order issue', 'idempotency_key': key()})['record']
    material = c.file(source)
    source = c.approve(c.current(source))
    return service.apply_legacy_link(c.user, source['id'], {'version': source['version'],
        'material_id': material['id'], 'idempotency_key': key()})['link']


def test_formal_legacy_link_and_revised_promise_do_not_wash_away_late_delivery(sourcing):
    c = sourcing
    old = c.setup(accepted=6, rejected=1)
    supplier = c.supplier()
    original_promise = (date.fromisoformat(old.received.posting['received_date']) - timedelta(days=1)).isoformat()
    early = c.quote(old, supplied_by=supplier, delivery_date=original_promise,
                    valid_from=(c.today - timedelta(days=5)).isoformat())
    first_order = c.ready(old, [early])
    first = c.issue(old, first_order, issue_date=(c.today - timedelta(days=2)).isoformat())[0]['order']
    link = formal_legacy_link(c, old, first)
    revised_quote = c.quote(old, supplied_by=supplier, delivery_date=(c.today + timedelta(days=5)).isoformat())
    revised_order = c.ready(old, [revised_quote], previous=first)
    revised = c.issue(old, revised_order)[0]['order']
    result = metrics(c, revised)
    assert result['gross_accepted_quantity'] == '6'
    assert result['rejected_quantity'] == '1'
    assert result['original_delivery_date'] == early.source['values']['delivery_date']
    assert result['evaluated_delivery_date'] == revised_quote.source['values']['delivery_date']
    assert result['on_time_accepted_quantity'] == '0'
    assert result['formally_revised_on_time_quantity'] == '6'
    assert result['on_time_order_ratio'] == '0'
    assert result['rejection_inspection_ratio'] == '0.142857'
    assert result['coverage']['status'] == 'complete_explicit'
    assert link['id'] in {identifier for _, identifier in result['_fact_refs']}


@pytest.fixture
def performance_case(lots):
    from test_supplier_support import attach_governance
    c = attach_governance(lots)
    c.performance_setup = c.setup()
    c.performance_issue = c.performance_setup.issued['order']
    c.performance_posted = post_batch(c, c.performance_setup, c.performance_issue)
    line = c.performance_issue['lines'][0]
    c.performance_data = {'operation': 'performance', 'supplier_id': c.performance_setup.supplier['id'],
        'order_kind': 'allocated', 'issue_id': c.performance_issue['id'], 'order_line_id': line['id'],
        'evaluation_date': c.today.isoformat(), 'rule_version': 'actual_delivery_v1',
        'dimension': 'delivery', 'score': '95', 'opinion': 'Human judgement distinct from factual fulfillment',
        'reviewer_user_ids': [c.user.user_id]}
    return c


def test_actual_performance_and_two_additive_reviews_preserve_original_metrics(performance_case):
    c = performance_case
    applied = c.gov_applied(c.performance_data, reviewers=[c.user, c.member])
    original = applied.result['result']
    frozen = deepcopy(c.store.get(PERFORMANCES, original['id'], c.user))
    assert original['score'] == '95' and original['metrics']['on_time_order_ratio'] == '0.5'
    assert original['subjective_assessment']['rule_version'] == 'manual_dimension_score_v1'
    assert original['subjective_assessment']['aggregate_score_applied'] is False
    assert original['actual_reviewers'] == sorted([c.user.user_id, c.member.user_id])
    assert original['metrics']['unit'] == '台' and original['metrics']['currency'] == 'CNY'
    objection = c.gov_applied({'operation': 'performance_review', 'performance_id': original['id'],
        'review_type': 'internal_objection', 'opinion': 'Internal reentry of objection, no external authentication',
        'dimension': 'delivery', 'score': None, 'reviewer_user_ids': [c.user.user_id]}).result['result']
    correction = c.gov_applied({'operation': 'performance_review', 'performance_id': original['id'],
        'review_type': 'correction', 'previous_review_id': objection['id'], 'opinion': 'Corrected human opinion only',
        'dimension': 'delivery', 'score': '70', 'reviewer_user_ids': [c.user.user_id]}).result['result']
    assert correction['previous_review_id'] == objection['id']
    assert correction['original_metrics_unchanged'] is True
    assert c.store.get(PERFORMANCES, original['id'], c.user) == frozen
    assert len(c.store.list(PERFORMANCE_REVIEWS, c.user)) == 2
    replay = c.governance.apply(c.user, applied.source['id'], applied.apply_body)
    assert replay['replayed'] and replay['result']['id'] == original['id']
    assert len(c.store.list(PERFORMANCES, c.user)) == 1


def test_required_reviewer_is_not_replaced_by_another_approver(performance_case):
    c = performance_case
    data = {**c.performance_data, 'reviewer_user_ids': [c.member.user_id]}
    created, _ = c.gov_source(data)
    source = created['record']
    material = c.gov_file(source)
    source = c.gov_approve(source, reviewers=[c.user])
    with pytest.raises(ConflictError, match='评审人'):
        c.governance.apply(c.user, source['id'], {'version': source['version'], 'material_id': material['id'],
                                               'idempotency_key': key()})
    assert c.store.list(PERFORMANCES, c.user) == []


def test_changed_actual_receipt_requires_new_performance_source_and_manual_review(performance_case):
    c = performance_case
    created, _ = c.gov_source(c.performance_data)
    source = created['record']
    material = c.gov_file(source)
    source = c.gov_approve(source)
    post_batch(c, c.performance_setup, c.performance_issue, '1', '0', c.performance_issue['lines'][0])
    with pytest.raises(ConflictError, match='履约|评审'):
        c.governance.apply(c.user, source['id'], {'version': source['version'], 'material_id': material['id'],
                                               'idempotency_key': key()})
    assert c.store.list(PERFORMANCES, c.user) == []


def test_current_source_acl_closes_performance_and_original_key_recovery(performance_case):
    c = performance_case
    applied = c.gov_applied(c.performance_data)
    before = c.facts(POSTINGS, RETURNS, PERFORMANCES)
    AccessPolicy(c.store).save(c.user, 'supplier', {'version': 0, 'fields': {'qualification': {'read': []}}})
    with pytest.raises(AccessError):
        metrics(c, c.performance_issue, c.performance_issue['lines'][0])
    with pytest.raises(AccessError):
        c.governance.apply(c.user, applied.source['id'], applied.apply_body)
    assert all(c.store.list(kind, c.user) == rows for kind, rows in before.items())


def test_legacy_partial_link_with_returns_remains_unknown_without_proportional_assignment(sourcing):
    c = sourcing
    old = c.setup(accepted=6, rejected=1)
    issue = c.issue(old, c.ready(old))[0]['order']
    formal_legacy_link(c, old, issue, '4')
    returned = c.create_return(old, '2')
    confirmed = c.confirm(old, returned)[0]['return']
    result = metrics(c, issue)
    assert result['gross_accepted_quantity'] == '4'
    assert result['coverage']['status'] == 'insufficient_unattributed'
    assert result['coverage']['unattributed_return_ids'] == [confirmed['id']]
    assert result['net_accepted_quantity_is_lower_bound'] is True
    assert result['remaining_quantity_is_upper_bound'] is True
    assert result['on_time_order_ratio'] is None and result['return_accepted_ratio'] is None
    assert result['events'][0]['confirmed_return_quantity'] is None
    assert c.store.get(RETURNS, confirmed['id'], c.user)['quantity'] == '2'


def test_changed_legacy_issue_quantity_cannot_replace_the_approved_order_source(sourcing):
    from hive.enterprise.procurement_sourcing import ISSUES
    c = sourcing
    old = c.setup()
    issue = c.issue(old, c.ready(old))[0]['order']
    # Deliberate corruption is a negative integrity case, never a positive ledger fixture.
    c.store.update(ISSUES, issue['id'], c.user, {'quantity': '999'})
    with pytest.raises(ConflictError):
        metrics(c, issue)


def test_completed_original_review_survives_later_reviewer_suspension(performance_case):
    from hive.auth import Auth
    c = performance_case
    applied = c.gov_applied({**c.performance_data, 'reviewer_user_ids': [c.member.user_id]}, reviewers=[c.member])
    Auth(c.store).set_member_status(c.user, c.member.user_id,
        {'version': 0, 'enabled': False, 'reason': 'Normal suspension after the original actual approval'})
    summary = c.governance.summary(c.user, c.performance_setup.supplier['id'])
    assert applied.result['result']['id'] in {row['id'] for row in summary['performances']}
    assert applied.result['result']['actual_reviewers'] == [c.member.user_id]


def test_objection_and_correction_require_current_head_and_same_dimension(performance_case):
    c = performance_case
    original = c.gov_applied(c.performance_data).result['result']
    body = {'operation': 'performance_review', 'performance_id': original['id'],
        'review_type': 'internal_objection', 'opinion': 'A real internal review of the original dimension',
        'dimension': 'delivery', 'reviewer_user_ids': [c.user.user_id]}
    stale, _ = c.gov_source(body)
    material = c.gov_file(stale['record'])
    approved = c.gov_approve(stale['record'])
    first = c.gov_applied(body).result['result']
    with pytest.raises(ConflictError, match='当前版本'):
        c.governance.apply(c.user, approved['id'], {'version': approved['version'],
            'material_id': material['id'], 'idempotency_key': key()})
    with pytest.raises(ConflictError, match='维度'):
        c.gov_source({**body, 'dimension': 'different-quality', 'previous_review_id': first['id']})
    assert len(c.store.list(PERFORMANCE_REVIEWS, c.user)) == 1


def test_read_scope_is_write_free_and_invalid_dates_or_foreign_identity_do_not_expose_metrics(performance_case):
    import hashlib
    import json

    from hive.auth import Auth
    from hive.enterprise.read_scope import scope_reads
    from hive.store import NotFoundError
    c = performance_case
    service = SupplierPerformanceService(SupplierState(c.store, c.materials))
    issue, line = c.performance_issue, c.performance_issue['lines'][0]
    def snapshot():
        with c.store._read_snapshot() as connection:
            rows = [[dict(row) for row in connection.execute(query)] for query in
                    ('SELECT * FROM documents ORDER BY kind,id', 'SELECT * FROM events ORDER BY id')]
        return hashlib.sha256(json.dumps(rows, sort_keys=True, default=str).encode()).hexdigest()
    before = snapshot()
    with c.store._read_snapshot() as connection:
        user = service.base.admit(connection, c.user)
        result = service.metrics(scope_reads(connection), user, 'allocated', issue['id'], line['id'])
    assert result['gross_accepted_quantity'] == '2' and snapshot() == before
    for invalid in ('', '2026-1-1', (c.today + timedelta(days=1)).isoformat()):
        with pytest.raises(ValueError), c.store._read_snapshot() as connection:
            user = service.base.admit(connection, c.user)
            service.metrics(connection, user, 'allocated', issue['id'], line['id'], invalid)
    foreign, _ = Auth(c.store).register('foreign-performance@test.local', 'foreign performance password', 'Foreign tenant')
    before = snapshot()
    with pytest.raises((AccessError, NotFoundError)), c.store._read_snapshot() as connection:
        user = service.base.admit(connection, foreign)
        service.metrics(scope_reads(connection), user, 'allocated', issue['id'], line['id'])
    assert snapshot() == before


def test_effective_performance_source_is_protected_from_generic_edit(performance_case):
    c = performance_case
    applied = c.gov_applied(c.performance_data)
    source = c.current(applied.source)
    with pytest.raises(ConflictError):
        c.records.edit(c.user, source['id'], {'version': source['version'],
            'values': {'reason': 'Attempt to rewrite an effective evaluation through generic editing'}})
    assert c.current(source) == source


def test_actual_performance_original_corruption_closes_read_and_recovery(performance_case):
    c = performance_case
    applied = c.gov_applied(c.performance_data)
    material = c.materials.verify(c.user, applied.material['id'])
    c.materials._path(material).write_bytes(b'Intentional negative integrity case; no positive fact forged')
    with pytest.raises(ConflictError):
        c.governance.apply(c.user, applied.source['id'], applied.apply_body)
    with pytest.raises(ConflictError):
        c.governance.summary(c.user, c.performance_setup.supplier['id'])
    assert len(c.store.list(PERFORMANCES, c.user)) == 1


def test_actual_large_decimal_delivery_does_not_round_proven_net_quantity(sourcing):
    c = sourcing
    for object_key, selected_fields in [('purchase_request', {'quantity'}),
                                         ('purchase_receipt', {'accepted_quantity', 'rejected_quantity'})]:
        with c.store._read_snapshot() as connection:
            schema = c.records._schema(connection, c.user, object_key)
        fields = []
        for field in schema['fields']:
            changed = dict(field)
            if field['key'] in selected_fields:
                changed['type'] = 'decimal'
                for bound in ('minimum', 'maximum'):
                    if changed.get(bound) is not None:
                        changed[bound] = str(changed[bound])
            fields.append(changed)
        c.records.revise_schema(c.user, object_key, {'version': schema['version'], 'fields': fields})
    amount = '900719925474099312345678901234567890.01'
    old = c.setup(quantity=amount, accepted=amount, rejected='0')
    quote = c.quote(old, quantity=amount)
    issue = c.issue(old, c.ready(old, [quote]))[0]['order']
    formal_legacy_link(c, old, issue, amount)
    result = metrics(c, issue)
    assert result['gross_accepted_quantity'] == amount
    assert result['net_accepted_quantity'] == amount
    assert result['on_time_accepted_quantity'] == amount
    assert result['remaining_quantity'] == '0'
    assert result['on_time_order_ratio'] == '1'
