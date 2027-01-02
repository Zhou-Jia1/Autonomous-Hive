"""Independent authorization boundaries for one-snapshot financial read reuse."""
import uuid

import pytest
from test_procurement_settlement_base import finance as finance_fixture
from test_procurement_settlement_base import sourcing, operations, project_cost, decimal_case, decimal_pg_url

from hive.auth import Auth
from hive.enterprise.permissions import AccessPolicy
from hive.enterprise.procurement_finance_contract import BUYERS, INVOICES
from hive.enterprise.procurement_finance_profiles import ProcurementFinanceProfiles
from hive.enterprise.read_scope import scope_reads
from hive.store import AccessError, NotFoundError

finance = finance_fixture


def key():
    return uuid.uuid4().hex


def private_project(c):
    return c.records.create(c.user, {'object_key': 'project', 'title': '真实私有项目', 'scope': 'private',
        'values': {'manager': '本人', 'scope': '私有原依据', 'budget': '100', 'due_date': '2026-11-30'}})


def buyer_source(c, anchor=None, **extra):
    anchor = anchor or c.supplier()
    return ProcurementFinanceProfiles(c.store, c.materials).create_buyer(c.user, {
        'anchor_id': anchor['id'], 'version': c.current(anchor)['version'], 'legal_name': '真实缓存边界买方',
        'legal_identity': 'CACHE-' + key(), 'identity_scheme': 'explicit_local', 'jurisdiction': '本地人工资料',
        'reason': '以真实来源核验单次读取缓存边界', 'extra_values': extra, 'idempotency_key': key()})['record']


def project_ref_field(c):
    with c.store._read_snapshot() as con:
        schema = c.records._schema(con, c.user, 'buyer_finance_profile')
    return c.records.revise_schema(c.user, 'buyer_finance_profile', {'version': schema['version'],
        'fields': [*schema['fields'], {'key': 'inspection_project', 'label': '原核对项目',
            'type': 'string', 'reference_key': 'project'}]}), schema['fields']


def activate_buyer(c, source):
    material = c.file(source); source = c.approve(c.current(source))
    return ProcurementFinanceProfiles(c.store, c.materials).apply(c.user, source['id'], {
        'version': source['version'], 'material_id': material['id'], 'idempotency_key': key()}, 'buyer')['result']


def test_exact_context_reuses_only_completed_validation_and_returns_detached_set(finance, monkeypatch):
    c, base = finance; source = buyer_source(c)
    count = 0; original = base._first_revision
    def observed(*args, **kwargs):
        nonlocal count
        count += 1
        return original(*args, **kwargs)
    monkeypatch.setattr(base, '_first_revision', observed)
    with c.store._read_snapshot() as con:
        scope = scope_reads(con)
        first = base.context(scope, c.member, record_ids=[source['id']])
        calls = count
        first.add('caller-mutation-is-not-an-authorized-root')
        second = base.context(scope, c.member, record_ids=[source['id'], source['id']])
        assert count == calls and calls > 0
        assert 'caller-mutation-is-not-an-authorized-root' not in second


def test_scope_validation_is_partitioned_by_actual_principal_and_tenant(finance):
    c, base = finance; private = private_project(c)
    foreign, _ = Auth(c.store).register('cache-foreign@test.local', 'actual cache foreign password', '其他团队')
    with c.store._read_snapshot() as con:
        scope = scope_reads(con)
        assert private['id'] in base.context(scope, c.user, record_ids=[private['id']])
        with pytest.raises(AccessError):
            base.context(scope, c.member, record_ids=[private['id']])
        with pytest.raises((AccessError, NotFoundError)):
            base.context(scope, foreign, record_ids=[private['id']])


def test_new_private_unapplied_source_cannot_reuse_or_poison_public_context(finance):
    c, base = finance; public = c.supplier(); private = private_project(c)
    source = buyer_source(c, anchor=private)
    assert source['status'] == 'draft' and source['scope'] == 'private'
    with c.store._read_snapshot() as con:
        scope = scope_reads(con)
        before = base.context(scope, c.member, record_ids=[public['id']])
        for _ in range(2):
            with pytest.raises(AccessError):
                base.context(scope, c.member, record_ids=[source['id']])
        assert base.context(scope, c.member, record_ids=[public['id']]) == before
        assert source['id'] not in before and private['id'] not in before


def test_cached_anchor_does_not_hide_original_first_schema_reference(finance):
    c, base = finance; anchor = c.supplier(); private = private_project(c)
    schema, original_fields = project_ref_field(c)
    source = buyer_source(c, anchor=anchor, inspection_project=private['id'])
    schema = c.records.revise_schema(c.user, 'buyer_finance_profile', {
        'version': schema['version'], 'fields': original_fields})
    source = c.current(source)
    source = c.records.migrate(c.user, source['id'], {'version': source['version'], 'target_revision': schema['revision'],
        'values': {k: v for k, v in source['values'].items() if k != 'inspection_project'}})
    assert 'inspection_project' not in source['values']
    with c.store._read_snapshot() as con:
        scope = scope_reads(con)
        base.context(scope, c.member, record_ids=[anchor['id']])
        with pytest.raises(AccessError):
            base.context(scope, c.member, record_ids=[source['id']])


def test_new_fact_root_requires_its_own_private_source_authority(finance):
    c, base = finance; anchor = c.supplier(); private = private_project(c)
    project_ref_field(c)
    source = buyer_source(c, anchor=anchor, inspection_project=private['id'])
    fact = activate_buyer(c, source)
    with c.store._read_snapshot() as con:
        scope = scope_reads(con)
        base.context(scope, c.member, record_ids=[anchor['id']])
        with pytest.raises(AccessError):
            base.context(scope, c.member, fact_refs=[(BUYERS, fact['id'])])


def test_fact_cache_key_keeps_kind_even_when_identifier_is_the_same(finance):
    c, base = finance; source = buyer_source(c); fact = activate_buyer(c, source)
    with c.store._read_snapshot() as con:
        scope = scope_reads(con)
        base.context(scope, c.member, fact_refs=[(BUYERS, fact['id'])])
        with pytest.raises(NotFoundError):
            base.context(scope, c.member, fact_refs=[(INVOICES, fact['id'])])


def test_values_override_new_typed_reference_is_not_a_cached_record_read(finance):
    c, base = finance; project_ref_field(c); private = private_project(c)
    source = buyer_source(c)
    with c.store._read_snapshot() as con:
        scope = scope_reads(con)
        base.require_record_refs(scope, c.member, source)
        with pytest.raises(AccessError):
            base.require_record_refs(scope, c.member, source,
                {**source['values'], 'inspection_project': private['id']})


def test_read_record_cache_does_not_grant_domain_or_export_actions(finance):
    c, base = finance; supplier = c.supplier()
    AccessPolicy(c.store).save(c.user, 'supplier', {'version': 0, 'actions': {'domain': [], 'export': []}})
    with c.store._read_snapshot() as con:
        scope = scope_reads(con)
        row = base.record(scope, c.member, supplier['id'])
        base.context(scope, c.member, record_ids=[supplier['id']])
        with pytest.raises(AccessError): base.record(scope, c.member, supplier['id'], write=True)
        with pytest.raises(AccessError): base.records.policy.require(scope, c.member, row, 'export', full=True)


def test_historical_mask_is_still_checked_after_current_record_context_hit(finance):
    c, base = finance
    project = c.records.create(c.user, {'object_key': 'project', 'title': '正常迁移项目', 'scope': 'team',
        'values': {'manager': '经办', 'scope': '原敏感范围', 'budget': '100', 'due_date': '2026-11-30'}})
    frozen = base.allocation.mask(project)
    with c.store._read_snapshot() as con:
        schema = c.records._schema(con, c.user, 'project')
    schema = c.records.revise_schema(c.user, 'project', {'version': schema['version'],
        'fields': [f for f in schema['fields'] if f['key'] != 'scope']})
    project = c.records.migrate(c.user, project['id'], {'version': project['version'], 'target_revision': schema['revision'],
        'values': {k: v for k, v in project['values'].items() if k != 'scope'}})
    AccessPolicy(c.store).save(c.user, 'project', {'version': 0, 'fields': {'scope': {'read': []}}})
    with c.store._read_snapshot() as con:
        scope = scope_reads(con)
        base.context(scope, c.member, record_ids=[project['id']])
        with pytest.raises(AccessError): base.allocation.frozen_access(scope, c.member, frozen)


def test_new_scope_after_real_permission_write_does_not_inherit_old_authority(finance):
    c, base = finance; source = buyer_source(c)
    with c.store._read_snapshot() as con:
        previous = scope_reads(con)
        base.context(previous, c.member, record_ids=[source['id']])
    AccessPolicy(c.store).save(c.user, 'supplier', {'version': 0, 'fields': {'qualification': {'read': []}}})
    with c.store._read_snapshot() as con:
        current = scope_reads(con)
        assert current is not previous
        with pytest.raises(AccessError): base.context(current, c.member, record_ids=[source['id']])


def test_decoded_record_rows_and_fact_results_do_not_share_mutable_caller_objects(finance):
    c, base = finance; source = buyer_source(c); fact = activate_buyer(c, source)
    with c.store._read_snapshot() as con:
        scope = scope_reads(con)
        row = base.record(scope, c.member, source['id'])
        reason = row['values']['reason']; row['values']['reason'] = 'caller poison'
        assert base.record(scope, c.member, source['id'])['values']['reason'] == reason
        rows = base.rows(scope, c.member, BUYERS)
        rows[0]['record_ids'].append('unverified caller reference'); rows.clear()
        assert 'unverified caller reference' not in base.rows(scope, c.member, BUYERS)[0]['record_ids']
        raw = base.raw(scope, c.member, BUYERS, fact['id'])
        raw['record_ids'].append('different caller poison')
        assert 'different caller poison' not in base.raw(scope, c.member, BUYERS, fact['id'])['record_ids']


def test_exact_single_root_never_returns_a_previously_authorized_superset(finance):
    c, base = finance; first = buyer_source(c); second = buyer_source(c)
    with c.store._read_snapshot() as con:
        scope = scope_reads(con)
        both = base.context(scope, c.member, record_ids=[first['id'], second['id']])
        one = base.context(scope, c.member, record_ids=[first['id']])
        assert first['id'] in one and second['id'] in both
        assert second['id'] not in one


def test_same_scope_actual_request_actor_and_admin_requirement_are_not_replaceable(finance):
    c, base = finance; private = private_project(c); shared = c.supplier()
    with c.store._read_snapshot() as con:
        scope = scope_reads(con)
        with c.store.actor_scope(c.user):
            base.context(scope, c.user, record_ids=[private['id']])
        with c.store.actor_scope(c.member):
            with pytest.raises(AccessError):
                base.context(scope, c.user, record_ids=[private['id']])
            base.context(scope, c.member, record_ids=[shared['id']])
        with c.store.actor_scope(c.member, admin=True):
            with pytest.raises(AccessError):
                base.context(scope, c.member, record_ids=[shared['id']])


def test_current_generation_warmup_does_not_reauthorize_original_stale_principal(finance):
    c, base = finance; shared = c.supplier(); stale = c.member
    auth = Auth(c.store)
    disabled = auth.set_member_status(c.user, c.member.user_id, {'version': 0, 'enabled': False,
        'reason': '正常停用旧身份缓存边界核验'})
    auth.set_member_status(c.user, c.member.user_id, {'version': disabled['version'], 'enabled': True,
        'reason': '正常恢复后必须使用新代际身份'})
    fresh = c.store.principal(c.member.user_id)
    assert fresh.identity_version != stale.identity_version
    with c.store._read_snapshot() as con:
        scope = scope_reads(con)
        base.context(scope, fresh, record_ids=[shared['id']])
        with pytest.raises(AccessError):
            base.context(scope, stale, record_ids=[shared['id']])
