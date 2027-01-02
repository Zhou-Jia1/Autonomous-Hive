"""Actual generated finance sources, approvals, files and original-key recovery."""
import io
import uuid

import pytest
from test_procurement_sourcing import sourcing as sourcing_fixture
from test_procurement_sourcing import operations, project_cost, decimal_case, decimal_pg_url

from hive.enterprise.apps import APP_BY_KEY
from hive.enterprise.procurement_finance_contract import BUYERS, COMMANDS
from hive.enterprise.procurement_settlement_base import SettlementBase
from hive.enterprise.records import RECORDS, stable_id
from hive.store import AccessError, ConflictError

sourcing = sourcing_fixture


@pytest.fixture
def finance(sourcing):
    c = sourcing
    c.records.install(c.user, APP_BY_KEY['procurement_settlement'])
    return c, SettlementBase(c.store, c.materials)


def new_source(c, base):
    anchor = c.supplier()
    fingerprint = stable_id('real-create', anchor['id'])
    with c.store._transaction() as connection:
        command_id, old = base.command(connection, c.user, 'buyer_create', uuid.uuid4().hex)
        assert old is None
        source = base.make_source(connection, c.user, 'buyer_finance_profile', anchor,
            {'legal_identity': 'actual-local-buyer', 'name': '合成买方主体'}, '实际资料人工核对', command_id,
            record_ids=[anchor['id']], fingerprint=fingerprint)
        base.save_command(connection, c.user, command_id, fingerprint, 'buyer_create', source,
            RECORDS, source['id'], record_ids=[anchor['id']], generated=True)
    return anchor, source


def test_unapproved_source_cannot_create_financial_fact(finance):
    c, base = finance
    _, source = new_source(c, base)
    with pytest.raises(ConflictError):
        with c.store._transaction() as connection:
            base.fact(connection, c.user, BUYERS, uuid.uuid4().hex, source, {'legal_identity': 'actual-local-buyer'})
    assert not c.store.list(BUYERS, c.user)


def test_real_approval_original_file_and_committed_result_recover_without_duplicate(finance):
    c, base = finance
    anchor, source = new_source(c, base)
    material = c.file(source)
    source = c.approve(c.current(source))
    key = uuid.uuid4().hex
    fingerprint = stable_id(source['id'], source['version'])
    with c.store._transaction() as connection:
        command_id, old = base.command(connection, c.user, 'buyer_activate', key)
        assert old is None
        assert base.approved(connection, c.user, source)['legal_identity'] == 'actual-local-buyer'
        assert base.material(connection, c.user, source, material['id'])['bytes'] > 0
        fact = base.fact(connection, c.user, BUYERS, stable_id(source['id'], 'buyer'), source,
                         {'legal_identity': 'actual-local-buyer'}, record_ids=[anchor['id']])
        base.save_command(connection, c.user, command_id, fingerprint, 'buyer_activate', source,
                          BUYERS, fact['id'], record_ids=[anchor['id']])
    with c.store._transaction() as connection:
        _, command = base.command(connection, c.user, 'buyer_activate', key)
        result = base.replay(connection, c.user, command, fingerprint, anchor['id'])
        assert result['replayed'] and result['result']['id'] == fact['id']
        assert result['anchor']['record_id'] == source['id']
    assert len(c.store.list(BUYERS, c.user)) == 1
    current = c.records.get(c.user, source['id'])
    assert current['domain_locks']['procurement_settlement'] is True
    with pytest.raises(ConflictError, match='领域占用'):
        c.records.archive(c.user, source['id'], current['version'])


def test_current_supplier_field_revocation_closes_source_and_old_command(finance):
    c, base = finance
    anchor, source = new_source(c, base)
    material = c.file(source)
    source = c.approve(c.current(source))
    from hive.enterprise.permissions import AccessPolicy
    AccessPolicy(c.store).save(c.user, 'supplier', {'version': 0, 'fields': {'qualification': {'read': []}}})
    for read in [lambda: c.records.get(c.user, source['id']), lambda: c.records.history(c.user, source['id']),
                 lambda: c.materials.list(c.user, source['id']), lambda: c.materials.verify(c.user, material['id']),
                 lambda: c.materials.download(c.user, material['id']),
                 lambda: c.processes.get(c.user, source['last_process_id'])]:
        with pytest.raises(AccessError): read()
    with c.store._read_snapshot() as connection:
        command = next(row for row in base.rows(connection, c.user, COMMANDS) if row['source_id'] == source['id'])
        with pytest.raises(AccessError):
            base.replay(connection, c.user, command)


def test_empty_appendix_does_not_reject_real_financial_original(finance):
    c, base = finance
    _, source = new_source(c, base)
    c.file(source)
    c.materials.upload(c.user, source['id'], c.current(source)['version'], uuid.uuid4().hex,
                       'empty-appendix.txt', io.BytesIO(b''))
    source = c.approve(c.current(source))
    with c.store._transaction() as connection:
        base.fact(connection, c.user, BUYERS, stable_id(source['id'], 'buyer'), source,
                  {'legal_identity': 'actual-local-buyer'})
    assert len(c.store.list(BUYERS, c.user)) == 1
