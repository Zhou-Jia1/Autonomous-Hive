"""Public read reuse observes new permissions, real facts and changed physical originals."""
import pytest
from test_procurement_purpose_corrections import (  # noqa: F401 - actual dual-store fixture chain.
    decimal_case,
    decimal_pg_url,
    invoices,
    lots,
    operations,
    payables,
    persistent_snapshot,
    prepare,
    project_cost,
    request_settlement,
    request_target,
    sourcing,
)
from test_procurement_purpose_corrections import purpose as purpose_fixture

from hive.enterprise.permissions import AccessPolicy
from hive.store import AccessError, ConflictError

purpose = purpose_fixture


def test_public_calculations_do_not_reuse_authority_after_real_permission_write(purpose):
    c = purpose
    payable, _, _, line, _ = request_settlement(c)
    body = {**c.base_body(), 'targets': [request_target(line)]}
    assert c.purpose.options(c.user, payable['source_id'])['targets']
    assert c.purpose.preview(c.user, body)['valid']
    assert not c.purpose.history(c.user, payable['source_id'])['batches']
    AccessPolicy(c.store).save(c.user, 'supplier', {
        'version': 0, 'fields': {'qualification': {'read': []}}})
    before = persistent_snapshot(c)
    for read in [lambda: c.purpose.options(c.user, payable['source_id']),
                 lambda: c.purpose.preview(c.user, body),
                 lambda: c.purpose.history(c.user, payable['source_id'])]:
        with pytest.raises(AccessError):
            read()
        assert persistent_snapshot(c) == before


def test_same_service_public_reads_observe_committed_inverse_and_detach_display(purpose):
    c = purpose
    payable, _, _, line, _ = request_settlement(c)
    options = c.purpose.options(c.user, payable['source_id'])
    row = next(r for r in options['targets'] if r['settlement_line_id'] == line['id'])
    assert row['remaining_amount'] == '82.5'
    row['label'] = 'caller-only display change'
    row['reservation_descriptors'].clear()
    before = persistent_snapshot(c)
    next_row = next(r for r in c.purpose.options(c.user, payable['source_id'])['targets']
                    if r['settlement_line_id'] == line['id'])
    assert next_row['label'] != row['label'] and next_row['reservation_descriptors']
    assert persistent_snapshot(c) == before
    assert not c.purpose.history(c.user, payable['source_id'])['batches']
    source, apply, _, _ = prepare(c, [request_target(line)])
    result = c.purpose.apply(c.user, source['id'], apply)['result']
    before = persistent_snapshot(c)
    row = next(r for r in c.purpose.options(c.user, payable['source_id'])['targets']
               if r['settlement_line_id'] == line['id'])
    assert row['remaining_amount'] == '0' and not row['eligible']
    assert [r['id'] for r in c.purpose.history(c.user, payable['source_id'])['batches']] == [result['id']]
    with pytest.raises(ConflictError):
        c.purpose.preview(c.user, {**c.base_body(), 'targets': [request_target(line)]})
    assert persistent_snapshot(c) == before


def test_warmed_public_history_rechecks_actual_original_bytes_on_next_call(purpose):
    c = purpose
    payable, _, _, line, _ = request_settlement(c)
    source, apply, _, _ = prepare(c, [request_target(line)])
    result = c.purpose.apply(c.user, source['id'], apply)['result']
    assert c.purpose.history(c.user, payable['source_id'])['batches'][0]['id'] == result['id']
    with c.store._read_snapshot() as con:
        material = c.materials.get_locked(con, c.user, apply['material_id'])
    path = c.materials._path(material)
    original = path.read_bytes()
    before = persistent_snapshot(c)
    try:
        path.write_bytes(b'actual changed bytes after the first public read')
        with pytest.raises(ConflictError):
            c.purpose.history(c.user, payable['source_id'])
        assert persistent_snapshot(c) == before
    finally:
        path.write_bytes(original)
    assert c.purpose.history(c.user, payable['source_id'])['batches'][0]['id'] == result['id']
    assert persistent_snapshot(c) == before
