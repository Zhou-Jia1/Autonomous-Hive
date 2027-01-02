"""Actual Worker maintenance of local AP differences on SQLite and PostgreSQL."""
import asyncio
from datetime import timedelta
from types import SimpleNamespace

import pytest

from test_procurement_payables import payables as payables_fixture, key
from test_procurement_payables import invoices, lots, sourcing, operations, project_cost, decimal_case, decimal_pg_url

from hive.auth import Auth, SecretVault
from hive.enterprise.permissions import AccessPolicy
from hive.enterprise.procurement_finance_contract import (
    CASES, CASE_ACTIONS, PAYMENT_EVENTS, PAYMENT_MATCHES, PAYMENT_REQUESTS,
    PAYMENT_RESERVATIONS, RESERVATION_RELEASES,
)
from hive.enterprise.records import HISTORY, RECORDS
from hive.runtime import Runtime
from hive.store import AccessError, NotFoundError

payables = payables_fixture


class NoModel:
    async def complete(self, *args, **kwargs):
        raise AssertionError("Local settlement maintenance must not call a model")


@pytest.fixture
def settlement_maintenance(payables):
    c = payables
    p = c.debts[0]
    schedule = c.service.create_schedule(c.user, {
        **c.base_body(), 'payable_id': p['id'], 'expected_epoch': 0,
        'installments': [{'key': 'explicit-overdue', 'amount': p['amount'],
            'due_date': (c.today - timedelta(days=2)).isoformat(),
            'basis_type': 'fixed_date', 'basis_date': c.today.isoformat(),
            'basis_reason': '实际批准合同明确到期日，后台只核对本地记录'}],
    })['record']
    c.applied(schedule, 'schedule')
    source = c.service.create_request(c.user, c.request_body())['record']
    request, _ = c.applied(source, 'request')
    source = c.service.create_execution_observation(c.user, {
        **c.base_body(), 'request_id': request['result']['id'], 'state': 'outcome_unknown',
    })['record']
    c.applied(source, 'execution')
    runtime = Runtime(c.store, SecretVault(c.store.data_dir), c.store.data_dir, provider=NoModel())
    maintenance = runtime.enterprise_procurement_settlement
    assert not c.store.list(CASES, c.user)
    return SimpleNamespace(c=c, runtime=runtime, maintenance=maintenance)


def financial_snapshot(store):
    return {kind: store.query(kind, limit=5000) for kind in (
        PAYMENT_REQUESTS, PAYMENT_RESERVATIONS, RESERVATION_RELEASES,
        PAYMENT_EVENTS, PAYMENT_MATCHES,
    )}


@pytest.mark.asyncio
async def test_actual_worker_start_discovers_overdue_and_unknown_without_releasing_money(settlement_maintenance):
    t = settlement_maintenance
    c = t.c
    before = financial_snapshot(c.store)
    await t.runtime.start()
    try:
        async def cases_ready():
            while True:
                rows = await asyncio.to_thread(c.store.list, CASES, c.user)
                if len(rows) == 3:
                    return rows
                await asyncio.sleep(0.02)
        cases = await asyncio.wait_for(cases_ready(), 15)
        assert t.runtime.enterprise_loop_task and not t.runtime.enterprise_loop_task.done()
    finally:
        await t.runtime.stop()
    assert {row['case_type'] for row in cases} == {'overdue', 'execution_unknown'}
    assert all(row['actor_id'] == c.user.user_id and row['tenant_id'] == c.user.tenant_id for row in cases)
    assert financial_snapshot(c.store) == before
    with c.store._read_snapshot() as con:
        for p in c.debts:
            state = c.service.payable_state(con, c.user, p['id'])
            assert state['reserved_amount'] == state['open_amount'] == '82.5'
            assert state['settled_amount'] == '0' and state['bank_status'] == 'not_connected'
    after = c.store.list(CASES, c.user)
    assert t.maintenance.tick() == {'processed': 1, 'payables_checked': 2, 'errors': 0}
    assert c.store.list(CASES, c.user) == after
    assert not c.store.list(CASE_ACTIONS, c.user)


def test_discovery_uses_same_current_owner_and_keeps_foreign_tenant_out(settlement_maintenance, monkeypatch):
    t = settlement_maintenance
    c = t.c
    foreign, _ = Auth(c.store).register('foreign-maintenance@test.local', 'foreign actual password', '其他团队')
    calls = []
    actual = t.maintenance.service.maintain
    def observed(user, *args, **kwargs):
        calls.append(user)
        return actual(user, *args, **kwargs)
    monkeypatch.setattr(t.maintenance.service, 'maintain', observed)
    assert t.maintenance.tick()['payables_checked'] == 2
    assert [(u.tenant_id, u.user_id) for u in calls] == [(c.user.tenant_id, c.user.user_id)]
    assert actual(foreign) == {'cases': [], 'payables_checked': 0}
    assert not c.store.list(CASES, foreign)
    for row in c.store.list(CASES, c.user):
        with pytest.raises((AccessError, NotFoundError)):
            c.store.get(CASES, row['id'], foreign)
    # Discovery is an untrusted work hint: a mismatched persisted tenant hint
    # never authorizes running the same account in the other team.
    query = c.store.query
    def stale_candidate(kind, *args, **kwargs):
        rows = query(kind, *args, **kwargs)
        from hive.enterprise.procurement_finance_contract import PAYABLES
        return [{**r, 'tenant_id': foreign.tenant_id} for r in rows] if kind == PAYABLES else rows
    with monkeypatch.context() as patch:
        patch.setattr(c.store, 'query', stale_candidate)
        rejected = t.maintenance.tick()
        assert rejected['processed'] == rejected['payables_checked'] == 0 and rejected['errors'] >= 1
    assert len(calls) == 1


def test_disabled_owner_is_skipped_and_restored_identity_is_fresh(settlement_maintenance, monkeypatch):
    t = settlement_maintenance
    c = t.c
    # Bootstrap the fixture's second administrator; the actual disable/enable
    # operations below use normal lifecycle admission and status versions.
    with c.store._transaction() as con:
        con.execute("UPDATE users SET role='admin' WHERE id=? AND tenant_id=?", (c.member.user_id, c.member.tenant_id))
    other_admin = c.store.principal(c.member.user_id)
    auth = Auth(c.store)
    disabled = auth.set_member_status(other_admin, c.user.user_id, {
        'version': 0, 'enabled': False, 'reason': '正常后台责任人生命周期暂停',
    })
    before = financial_snapshot(c.store)
    assert t.maintenance.tick() == {'processed': 0, 'payables_checked': 0, 'errors': 1}
    assert not c.store.query(CASES)
    assert financial_snapshot(c.store) == before
    auth.set_member_status(other_admin, c.user.user_id, {
        'version': disabled['version'], 'enabled': True, 'reason': '核对后正常恢复本地差异维护',
    })
    called = []
    actual = t.maintenance.service.maintain
    def observed(user, *args, **kwargs):
        called.append(user)
        return actual(user, *args, **kwargs)
    monkeypatch.setattr(t.maintenance.service, 'maintain', observed)
    assert t.maintenance.tick()['payables_checked'] == 2
    assert called[0].user_id == c.user.user_id and called[0].identity_version == 2
    assert financial_snapshot(c.store) == before


def test_current_field_permission_revocation_suppresses_cases_without_releasing_reservation(settlement_maintenance):
    t = settlement_maintenance
    c = t.c
    policy = AccessPolicy(c.store)
    saved = policy.save(c.user, 'supplier', {'version': 0, 'fields': {'qualification': {'read': []}}})
    before = financial_snapshot(c.store)
    assert t.maintenance.tick() == {'processed': 1, 'payables_checked': 0, 'errors': 0}
    assert not c.store.list(CASES, c.user)
    assert financial_snapshot(c.store) == before
    policy.save(c.user, 'supplier', {'version': saved['version'], 'fields': {}})
    assert t.maintenance.tick()['payables_checked'] == 2
    assert len(c.store.list(CASES, c.user)) == 3
    assert financial_snapshot(c.store) == before


def test_domain_permission_revocation_keeps_old_cases_readable_but_creates_no_new_business_items(settlement_maintenance):
    t = settlement_maintenance
    c = t.c
    assert t.maintenance.tick()['payables_checked'] == 2
    old_cases = c.store.list(CASES, c.user)
    assert len(old_cases) == 3
    p = c.debts[1]
    source = c.service.create_schedule(c.user, {
        **c.base_body(), 'payable_id': p['id'], 'expected_epoch': 0,
        'installments': [{'key': 'second-explicit-overdue', 'amount': p['amount'],
            'due_date': (c.today - timedelta(days=3)).isoformat(),
            'basis_type': 'fixed_date', 'basis_date': c.today.isoformat(),
            'basis_reason': '已批准的另一应付到期，不因此假定银行付款'}],
    })['record']
    c.applied(source, 'schedule')
    source_record = c.current({'id': p['source_id']})
    policy = AccessPolicy(c.store)
    changed = policy.save(c.user, source_record['object_key'], {
        'version': 0, 'actions': {'domain': []},
    })
    before = financial_snapshot(c.store)
    assert t.maintenance.tick() == {'processed': 1, 'payables_checked': 0, 'errors': 0}
    assert c.store.list(CASES, c.user) == old_cases
    assert not c.store.list(CASE_ACTIONS, c.user)
    with c.store._read_snapshot() as con:
        for row in old_cases:
            assert c.service.case_state(con, c.user, row)['status'] == 'open'
        assert c.service.payable_state(con, c.user, p['id'])['reserved_amount'] == '82.5'
    assert financial_snapshot(c.store) == before
    policy.save(c.user, source_record['object_key'], {'version': changed['version'], 'actions': {}})
    assert t.maintenance.tick()['payables_checked'] == 2
    assert len(c.store.list(CASES, c.user)) == 4
    assert not c.store.list(CASE_ACTIONS, c.user)
    assert financial_snapshot(c.store) == before


def test_second_case_insert_failure_rolls_back_complete_user_pass_and_next_tick_recovers(settlement_maintenance, monkeypatch):
    t = settlement_maintenance
    c = t.c
    frozen = c.facts(CASES, CASE_ACTIONS, RECORDS, HISTORY)
    before = financial_snapshot(c.store)
    original = t.maintenance.service.base.fact
    calls = 0
    def fail_second(con, user, kind, *args, **kwargs):
        nonlocal calls
        if kind == CASES:
            calls += 1
            if calls == 2:
                raise RuntimeError('actual second difference insert failed')
        return original(con, user, kind, *args, **kwargs)
    with monkeypatch.context() as patch:
        patch.setattr(t.maintenance.service.base, 'fact', fail_second)
        assert t.maintenance.tick() == {'processed': 0, 'payables_checked': 0, 'errors': 1}
    assert calls == 2
    c.assert_frozen(frozen)
    assert financial_snapshot(c.store) == before
    assert t.maintenance.tick()['payables_checked'] == 2
    assert len(c.store.list(CASES, c.user)) == 3
    assert financial_snapshot(c.store) == before


def test_unchanged_work_skips_until_fallback_date_or_actual_business_event(settlement_maintenance, monkeypatch):
    t = settlement_maintenance; c = t.c
    clock = [0.0]; day = [c.today.isoformat()]; calls = []
    monkeypatch.setattr(t.maintenance, '_clock', lambda: clock[0])
    monkeypatch.setattr(t.maintenance, '_today', lambda: day[0])
    actual = t.maintenance.service.maintain
    def observed(user, **kwargs):
        calls.append((user.user_id, tuple(kwargs['payable_ids'])))
        return actual(user, **kwargs)
    monkeypatch.setattr(t.maintenance.service, 'maintain', observed)
    # First pass creates actual CASEs. Their committed events invalidate once;
    # the next pass has no writes, after which unchanged ticks stay quiet.
    assert t.maintenance.tick()['payables_checked'] == 2
    assert t.maintenance.tick()['payables_checked'] == 2
    for _ in range(5):
        assert t.maintenance.tick() == {'processed': 0, 'payables_checked': 0, 'errors': 0}
    assert len(calls) == 2
    clock[0] = 29.9
    assert t.maintenance.tick()['processed'] == 0
    clock[0] = 30.0
    assert t.maintenance.tick()['payables_checked'] == 2 and len(calls) == 3
    clock[0] = 30.1
    assert t.maintenance.tick()['processed'] == 0
    day[0] = (c.today + timedelta(days=1)).isoformat()
    assert t.maintenance.tick()['payables_checked'] == 2 and len(calls) == 4
    # A normal approved schedule revision emits doc.changed/fact events.
    payable = c.debts[0]
    with c.store._read_snapshot() as con:
        current = c.service.payable_state(con, c.user, payable['id'])['schedule']
    source = c.service.create_schedule(c.user, {**c.base_body(), 'payable_id': payable['id'],
        'expected_epoch': 0, 'previous_schedule_id': current['id'], 'installments': [
            {**i, 'due_date': (c.today + timedelta(days=2)).isoformat()} for i in current['installments']]})['record']
    schedule = c.applied(source, 'schedule')[0]['result']
    assert t.maintenance.tick()['payables_checked'] == 2 and len(calls) == 5
    request = c.store.list(PAYMENT_REQUESTS, c.user)[0]
    source = c.service.create_execution_observation(c.user, {**c.base_body(),
        'request_id': request['id'], 'state': 'not_executed'})['record']
    c.applied(source, 'execution')
    assert t.maintenance.tick()['payables_checked'] == 2 and len(calls) == 6
    cash = c.actual_payment(request_id=request['id'], amount='25').result['result']
    source = c.service.create_settlement(c.user, {**c.base_body(), 'payment_event_id': cash['id'],
        'lines': [{'key': 'actual-partial', 'payable_id': payable['id'], 'amount': '25',
            'request_id': request['id'], 'schedule_id': schedule['id'], 'installment_key': 'explicit-overdue'}]})['record']
    c.applied(source, 'settlement')
    assert t.maintenance.tick()['payables_checked'] == 2 and len(calls) == 7
    assert t.maintenance.tick()['processed'] == 0
    with c.store._read_snapshot() as con:
        state = c.service.payable_state(con, c.user, payable['id'])
        assert state['settled_amount'] == '25' and state['reserved_amount'] == state['open_amount'] == '57.5'


def test_cached_work_rechecks_actual_domain_and_member_lifecycle_events(payables, monkeypatch):
    c = payables
    runtime = Runtime(c.store, SecretVault(c.store.data_dir), c.store.data_dir, provider=NoModel())
    maintenance = runtime.enterprise_procurement_settlement; calls = []
    actual = maintenance.service.maintain
    def observed(user, **kwargs):
        calls.append(user)
        return actual(user, **kwargs)
    monkeypatch.setattr(maintenance.service, 'maintain', observed)
    assert maintenance.tick()['payables_checked'] == 2
    assert maintenance.tick()['processed'] == 0 and len(calls) == 1
    source = c.current({'id': c.debts[0]['source_id']})
    policy = AccessPolicy(c.store)
    denied = policy.save(c.user, source['object_key'], {'version': 0, 'actions': {'domain': []}})
    before = financial_snapshot(c.store)
    assert maintenance.tick()['payables_checked'] == 0 and len(calls) == 2
    # An authorization-filtered pass is not remembered as a successful hint.
    assert maintenance.tick()['payables_checked'] == 0 and len(calls) == 3
    assert not maintenance._hints and not c.store.list(CASES, c.user)
    policy.save(c.user, source['object_key'], {'version': denied['version'], 'actions': {}})
    assert maintenance.tick()['payables_checked'] == 2 and len(calls) == 4
    assert maintenance.tick()['processed'] == 0
    with c.store._transaction() as con:
        con.execute("UPDATE users SET role='admin' WHERE id=? AND tenant_id=?", (c.member.user_id, c.member.tenant_id))
    admin = c.store.principal(c.member.user_id)
    disabled = Auth(c.store).set_member_status(admin, c.user.user_id, {
        'version': 0, 'enabled': False, 'reason': '实际缓存暖机后正常停用原责任人'})
    assert maintenance.tick() == {'processed': 0, 'payables_checked': 0, 'errors': 1}
    assert not maintenance._hints and len(calls) == 4
    Auth(c.store).set_member_status(admin, c.user.user_id, {'version': disabled['version'],
        'enabled': True, 'reason': '按真实生命周期重新启用并取得当前身份'})
    assert maintenance.tick()['payables_checked'] == 2
    assert calls[-1].user_id == c.user.user_id and calls[-1].identity_version == 2
    assert financial_snapshot(c.store) == before and not c.store.query(CASES)


def test_force_fault_drops_hint_and_retries_without_an_event(payables, monkeypatch):
    c = payables
    maintenance = Runtime(c.store, SecretVault(c.store.data_dir), c.store.data_dir, provider=NoModel()).enterprise_procurement_settlement
    assert maintenance.tick()['payables_checked'] == 2
    assert maintenance.tick()['processed'] == 0
    actual = maintenance.service.maintain
    def broken(*args, **kwargs):
        raise RuntimeError('Actual forced maintenance pass failed before commit')
    with monkeypatch.context() as patch:
        patch.setattr(maintenance.service, 'maintain', broken)
        assert maintenance.tick(force=True) == {'processed': 0, 'payables_checked': 0, 'errors': 1}
    assert not maintenance._hints
    assert maintenance.tick()['payables_checked'] == 2
    assert maintenance.tick()['processed'] == 0
    assert maintenance.tick(force=True)['payables_checked'] == 2
    assert not c.store.list(CASES, c.user)


def test_work_hint_bound_stores_no_business_result(environment):
    store, user, vault, *_ = environment
    maintenance = Runtime(store, vault, store.data_dir, provider=NoModel()).enterprise_procurement_settlement
    for index in range(600):
        maintenance._remember_hint((user.tenant_id, user.user_id, str(index)), ((0, None), '2026-11-10', str(index)))
    assert len(maintenance._hints) == 512
    assert (user.tenant_id, user.user_id, '0') not in maintenance._hints
    signature, timestamp = maintenance._hints[(user.tenant_id, user.user_id, '599')]
    assert signature == ((0, None), '2026-11-10', '599') and isinstance(timestamp, float)


def test_selected_batch_changes_run_but_identical_paged_work_stays_quiet(payables, monkeypatch):
    c = payables
    maintenance = Runtime(c.store, SecretVault(c.store.data_dir), c.store.data_dir, provider=NoModel()).enterprise_procurement_settlement
    actual = maintenance.service.maintain; calls = []
    def observed(user, **kwargs):
        calls.append(set(kwargs['payable_ids']))
        return actual(user, **kwargs)
    monkeypatch.setattr(maintenance.service, 'maintain', observed)
    assert maintenance.tick()['payables_checked'] == 2
    assert maintenance.tick(limit=1)['payables_checked'] == 1
    assert maintenance.tick(limit=1)['payables_checked'] == 1
    assert maintenance.tick(limit=1)['processed'] == 0  # empty page resets cursor
    assert maintenance.tick(limit=1)['processed'] == 0
    assert maintenance.tick(limit=1)['processed'] == 0
    assert len(calls) == 3
    assert calls[0] == {p['id'] for p in c.debts}
    assert len(calls[1]) == len(calls[2]) == 1 and calls[1] != calls[2]


def test_cached_work_follows_real_source_handover_and_never_uses_old_admin(payables, monkeypatch):
    from hive.enterprise.lifecycle import LifecycleService
    c = payables
    maintenance = Runtime(c.store, SecretVault(c.store.data_dir), c.store.data_dir, provider=NoModel()).enterprise_procurement_settlement
    actual = maintenance.service.maintain; calls = []
    def observed(user, **kwargs):
        calls.append(user.user_id)
        return actual(user, **kwargs)
    monkeypatch.setattr(maintenance.service, 'maintain', observed)
    assert maintenance.tick()['payables_checked'] == 2
    assert maintenance.tick()['processed'] == 0 and calls == [c.user.user_id]
    source = c.current({'id': c.debts[0]['source_id']})
    LifecycleService(c.store).handover(c.user, {'source_user_id': c.user.user_id,
        'target_user_id': c.member.user_id, 'records': [{'record_id': source['id'], 'version': source['version']}],
        'reason': '真实财务来源正常交接，已有调度提示不得替代当前责任人', 'idempotency_key': key()})
    assert maintenance.tick()['payables_checked'] == 2
    assert calls == [c.user.user_id, c.member.user_id]
    assert maintenance.tick()['processed'] == 0
    payable = next(p for p in c.debts if next(o for o in c.s.originals if o['id'] == p['purchase_id'])['owner_id'] == c.member.user_id)
    source = c.service.create_schedule(c.member, {'anchor_id': payable['purchase_id'],
        'version': c.current({'id': payable['purchase_id']})['version'], 'payable_id': payable['id'], 'expected_epoch': 0,
        'installments': [{'key': 'owned-overdue', 'amount': payable['amount'], 'due_date': (c.today - timedelta(days=1)).isoformat(),
            'basis_type': 'fixed_date', 'basis_date': c.today.isoformat(), 'basis_reason': '交接后当前责任人真实批准到期条款'}],
        'reason': '按实际当前责任人继续本地核对', 'idempotency_key': key()})['record']
    source, material = c.approve_source(source)
    c.service.apply(c.member, source['id'], {'version': source['version'], 'material_id': material['id'],
        'idempotency_key': key()}, 'schedule')
    assert maintenance.tick()['payables_checked'] == 2 and calls[-1] == c.member.user_id
    cases = c.store.list(CASES, c.user)
    assert len(cases) == 1 and cases[0]['actor_id'] == cases[0]['responsible_user_id'] == c.member.user_id
    Auth(c.store).set_member_status(c.user, c.member.user_id, {'version': 0, 'enabled': False,
        'reason': '实际交接后暂停当前责任人，旧管理员提示不得代跑'})
    count = len(calls)
    assert maintenance.tick() == {'processed': 0, 'payables_checked': 0, 'errors': 1}
    assert len(calls) == count and c.store.list(CASES, c.user) == cases
