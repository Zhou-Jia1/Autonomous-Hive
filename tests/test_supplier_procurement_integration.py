"""Real historical transport and controlled two-actor writer interleavings."""

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier, Event, current_thread

import pytest
from supplier_legacy_writer import bind_legacy_orders, bind_legacy_sourcing
from test_supplier_procurement_gate import (  # noqa: F401
    allocated_draft,
    decimal_case,
    decimal_pg_url,
    governance,
    key,
    operations,
    pause,
    project_cost,
    ready_allocated,
)
from test_supplier_procurement_gate import lots as lots_fixture
from test_supplier_procurement_gate import sourcing as sourcing_fixture

from hive.enterprise.procurement_sourcing import ISSUES
from hive.enterprise.supplier_governance_contract import ORDER_BASIS_LOCK
from hive.store import ConflictError

sourcing = sourcing_fixture
lots = lots_fixture

def fixture_root(c):
    return Path(c.store.data_dir).resolve()


def test_fixed_N5_legacy_L_writer_and_current_history_after_pause(sourcing, monkeypatch):
    c = sourcing
    old = c.setup()
    with monkeypatch.context() as transport:
        bind_legacy_sourcing(c, transport, fixture_root(c))
        order = c.ready(old)
        result, body = c.issue(old, order)
    fact = result['order']
    assert 'supplier_governance_basis' not in fact
    assert ORDER_BASIS_LOCK not in c.current(order.source).get('domain_locks', {})
    assert [a['order_kind'] for a in c.legacy_writer_audits] == ['legacy', 'legacy']
    assert all(a['hive_files'] == 97 and a['model_calls'] == 0 and not a['outside_fixed']
               for a in c.legacy_writer_audits)
    g = governance(c, order.quotes[0].supplier, [old.purchase])
    pause(g)
    assert c.sourcing.summary(c.user, old.purchase['id'])['current_order']['id'] == fact['id']
    assert c.sourcing.issue_order(c.user, order.source['id'], body)['replayed']
    with c.store._read_snapshot() as connection:
        raw = c.sourcing._raw(connection, c.user, ISSUES, fact['id'])
        assert g.governance.state.historical_mapping(connection, c.user, old.purchase['id'], raw)['id'] == g.mappings[0]['id']
    assert c.receipt(old.purchase, 1).posting['accepted_quantity'] == '1'


def test_fixed_N5_legacy_M_writer_and_current_history_after_pause(lots, monkeypatch):
    from hive.enterprise.procurement_allocation_effects import ORDER_ISSUES

    c = lots
    setup = allocated_draft(c)
    with monkeypatch.context() as transport:
        bind_legacy_orders(c, transport, fixture_root(c))
        ready = ready_allocated(c, setup)
        result = c.orders.issue_order(c.user, ready.source['id'], ready.issue)
    fact = result['order']
    assert 'supplier_governance_basis' not in fact
    assert ORDER_BASIS_LOCK not in c.current(ready.source).get('domain_locks', {})
    assert [a['order_kind'] for a in c.legacy_writer_audits] == ['allocated', 'allocated']
    g = governance(c, setup.supplier, setup.originals)
    pause(g)
    with c.store._read_snapshot() as connection:
        raw = c.orders._raw(connection, c.user, ORDER_ISSUES, fact['id'])
        c.orders.check_issue(connection, c.user, raw)
        for purchase in setup.originals:
            mapping = g.governance.state.historical_mapping(connection, c.user, purchase['id'], raw)
            assert mapping['purchase_id'] == purchase['id']
    assert c.orders.issue_order(c.user, ready.source['id'], ready.issue)['replayed']


def risk_ready(g):
    created, _ = g.gov_source({'operation': 'risk', 'supplier_id': g.supplier['id'],
        'policy_id': g.policy['id'], 'decision': 'suspend', 'category': 'actual_review',
        'evidence_date': g.today, 'description': 'Actual concurrent reviewed suspension',
        'valid_from': g.today, 'valid_until': g.until, 'reviewer_user_ids': [g.user.user_id]})
    source = created['record']
    material = g.gov_file(source)
    source = g.gov_approve(source)
    return source, {'version': source['version'], 'material_id': material['id'], 'idempotency_key': key()}


def test_actual_order_holding_governance_lock_serializes_pause_then_replay(sourcing, monkeypatch):
    c = sourcing
    old = c.setup(project=True)
    quote = c.quote(old)
    g = governance(c, quote.supplier, [old.purchase])
    order = c.ready(old, quotes=[quote])
    actor = c.second_admin()
    source, apply_body = risk_ready(g)
    held, release, pause_started = Event(), Event(), Event()
    lock = c.sourcing.supplier_governance.lock_new_business
    calls = []

    def held_lock(connection, user, suppliers):
        lock(connection, user, suppliers)
        calls.append(tuple(suppliers))
        if not held.is_set():
            held.set()
            assert release.wait(15), 'test did not release actual governance lock'

    monkeypatch.setattr(c.sourcing.supplier_governance, 'lock_new_business', held_lock)

    def suspend():
        pause_started.set()
        return g.governance.apply(g.user, source['id'], apply_body)

    with ThreadPoolExecutor(max_workers=2) as pool:
        issuing = pool.submit(c.issue, old, order, actor=actor)
        try:
            assert held.wait(15)
            pausing = pool.submit(suspend)
            assert pause_started.wait(5)
            # Both are actual service transactions. SQLite serializes at BEGIN;
            # PostgreSQL serializes the second transaction at the policy lock.
            assert not pausing.done()
        finally:
            release.set()
        issued, request = issuing.result(timeout=30)
        assert pausing.result(timeout=30)['result']['decision'] == 'suspend'
    assert calls and all(ids == (quote.supplier['id'],) for ids in calls)
    assert c.sourcing.issue_order(actor, order.source['id'], request)['replayed']
    with pytest.raises(ConflictError, match='暂停'):
        c.create_order(old, [quote], previous=issued['order'], actor=actor)


def test_quote_supplier_changed_between_provisional_read_and_business_lock_is_rejected(sourcing, monkeypatch):
    c = sourcing
    old = c.setup()
    quote = c.quote(old, approved=False)
    replacement = c.supplier()
    actor = c.second_admin()
    prior_id = quote.supplier['id']
    before_lock, resume = Event(), Event()
    lock = c.sourcing.supplier_governance.lock_new_business
    locked = []

    def change_quote():
        current = c.current(quote.source)
        edited = c.records.edit(c.user, current['id'], {'version': current['version'],
            'values': {**current['values'], 'supplier_id': replacement['id']}})
        original = c.file(edited, content=b'actual corrected supplier quotation original')
        edited = c.records.edit(c.user, edited['id'], {'version': c.current(edited)['version'],
            'values': {**edited['values'], 'material_id': original['id']}})
        c.approve(edited)

    def wait_before_lock(connection, user, suppliers):
        locked.append(tuple(suppliers))
        before_lock.set()
        assert resume.wait(20), 'test did not finish actual quotation correction'
        return lock(connection, user, suppliers)

    if getattr(c.store, 'database_url', None):
        # Real PostgreSQL interleaving: source is corrected/approved by another
        # actor after provisional read and before the first governance lock.
        monkeypatch.setattr(c.sourcing.supplier_governance, 'lock_new_business', wait_before_lock)
        with ThreadPoolExecutor(max_workers=1) as pool:
            creating = pool.submit(c.create_order, old, [quote], actor=actor)
            try:
                assert before_lock.wait(15)
                change_quote()
            finally:
                resume.set()
            with pytest.raises(ConflictError, match='供应商已变化'):
                creating.result(timeout=30)
    else:
        # SQLite's writer mutex forbids that interleaving. Inject only its
        # stale provisional observation after the same normal correction.
        change_quote()
        monkeypatch.setattr(c.sourcing, '_quoted_supplier', lambda *args: prior_id)
        def observed_lock(connection, user, suppliers):
            locked.append(tuple(suppliers))
            return lock(connection, user, suppliers)
        monkeypatch.setattr(c.sourcing.supplier_governance, 'lock_new_business', observed_lock)
        with pytest.raises(ConflictError, match='供应商已变化'):
            c.create_order(old, [quote], actor=actor)
    assert locked == [(prior_id,)]
    assert not c.store.list(ISSUES, c.user)


def test_allocated_reverse_project_origin_order_concurrent_issue_has_one_commit(lots, monkeypatch):
    import hive.enterprise.procurement_lot_orders as lot_module
    import hive.enterprise.supplier_eligibility as gate_module
    from hive.enterprise.records import stable_id

    c = lots
    setup = allocated_draft(c, projects=True)
    governance(c, setup.supplier, setup.originals)
    first = ready_allocated(c, setup)
    second = ready_allocated(c, setup, list(reversed(setup.body['lines'])))
    actor = c.second_admin()
    start = Barrier(2)
    trace = {}
    policy = stable_id(c.user.tenant_id, 'supplier-governance-policy-lock')
    supplier = stable_id(c.user.tenant_id, 'supplier-governance-supplier-lock', setup.supplier['id'])
    actual_gate_lock, actual_number_lock = gate_module.lock_key, lot_module.lock_key
    financial_lock = c.orders.effects.lock

    def observe_gate(store, connection, identifier):
        actual_gate_lock(store, connection, identifier)
        trace.setdefault(current_thread().name, []).append(identifier)

    def observe_number(store, connection, identifier):
        # The actual policy and supplier locks must precede the number lock.
        assert trace[current_thread().name][:2] == [policy, supplier]
        result = actual_number_lock(store, connection, identifier)
        trace[current_thread().name].append('actual_order_number_lock')
        return result

    def observe_financial(connection, user, *args):
        assert trace[current_thread().name][:3] == [policy, supplier, 'actual_order_number_lock']
        return financial_lock(connection, user, *args)

    monkeypatch.setattr(gate_module, 'lock_key', observe_gate)
    monkeypatch.setattr(lot_module, 'lock_key', observe_number)
    monkeypatch.setattr(c.orders.effects, 'lock', observe_financial)

    def issue(ready, user):
        start.wait(timeout=10)
        try:
            return c.orders.issue_order(user, ready.source['id'], ready.issue)
        except ConflictError:
            return None

    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(issue, first, c.user), pool.submit(issue, second, actor)]
        results = [f.result(timeout=45) for f in futures]
    assert sum(result is not None for result in results) == 1
    assert len(trace) == 2 and all(ids[:2] == [policy, supplier] for ids in trace.values())
    winner = first if results[0] else second
    assert c.orders.issue_order(c.user, winner.source['id'], winner.issue)['replayed']
