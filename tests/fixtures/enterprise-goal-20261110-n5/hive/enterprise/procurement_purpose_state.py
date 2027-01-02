"""One transaction's exact purpose balances, derived from original immutable consumption."""
from decimal import Decimal

from hive.enterprise.procurement import exact_sum, rendered
from hive.enterprise.procurement_finance_contract import (
    ADVANCE_TRANSFERS,
    PAYMENT_MATCH_REVERSALS,
    PAYMENT_MATCHES,
    PAYMENT_REQUESTS,
    RESERVATION_RELEASES,
)
from hive.enterprise.procurement_purpose_contract import (
    ADVANCE_TRANSFER_INVERSES,
    PAYLOAD_TYPE,
    PURPOSE_CORRECTIONS,
    RESERVATION_RESTORES,
    SOURCE_KEY,
)
from hive.enterprise.procurement_time import local_day, validate_as_of
from hive.enterprise.revenue_base import ReadProjection
from hive.store import ConflictError


class PurposeState:
    def __init__(self, base):
        self.base = base

    @staticmethod
    def _date(as_of):
        validate_as_of(as_of)

    def _verify(self, c, u, rows):
        self.base.context(c, u, fact_refs=[(r['kind'], r['id']) for r in rows])
        for source_id in sorted({r['source_id'] for r in rows}):
            source = self.base.record(ReadProjection(c), u, source_id)
            data = self.base.approved(c, u, source)
            self.base.verify_materials(c, u, source)
            if source['object_key'] == SOURCE_KEY and data.get('payload_type') != PAYLOAD_TYPE:
                raise ConflictError('用途更正缺少当前明确版本的批准来源。')

    def _batch(self, c, u, row):
        batch = self.base.raw(c, u, PURPOSE_CORRECTIONS, row['correction_batch_id'])
        if batch['source_id'] != row['source_id'] or batch.get('payload_type') != PAYLOAD_TYPE:
            raise ConflictError('恢复事实与整笔用途更正批准来源不一致。')
        self._verify(c, u, [batch])
        source = self.base.record(ReadProjection(c), u, batch['source_id'])
        data = self.base.approved(c, u, source, SOURCE_KEY)
        if batch['targets'] != data['targets']:
            raise ConflictError('整笔用途更正事实与实际批准的完整目标不一致。')
        if row['kind'] == RESERVATION_RESTORES:
            authorized = any(t['operation'] == 'request_settlement_reverse'
                and t['settlement_line_id'] == row['settlement_line_id']
                and row['release_id'] in t['reservation_release_ids'] for t in batch['targets'])
        else:
            authorized = any(t['operation'] in {'paid_advance_transfer_inverse', 'unpaid_advance_transfer_inverse'}
                and t['advance_transfer_id'] == row['advance_transfer_id'] for t in batch['targets'])
        if not authorized:
            raise ConflictError('恢复事实未被此新版本来源明确授权。')
        if row.get('settlement_line_id'):
            reversals = [r for r in self.base.rows(c, u, PAYMENT_MATCH_REVERSALS,
                'settlement_line_id', row['settlement_line_id']) if r.get('correction_batch_id') == batch['id']]
            line = self.base.raw(c, u, PAYMENT_MATCHES, row['settlement_line_id'])
            if len(reversals) != 1 or reversals[0]['amount'] != line['amount']:
                raise ConflictError('用途恢复缺少同批原完整结算行的实际反转。')
            self._verify(c, u, reversals)
        return batch

    def reservation_remaining(self, c, u, reservation, as_of=None):
        self._date(as_of)
        releases = self.base.rows(c, u, RESERVATION_RELEASES, 'reservation_id', reservation['id'])
        restores = self.base.rows(c, u, RESERVATION_RESTORES, 'reservation_id', reservation['id'])
        self._verify(c, u, [reservation, *releases, *restores])
        by_id = {r['id']: r for r in releases}
        restored = {}
        for row in restores:
            release = by_id.get(row['release_id'])
            if (not release or row['request_id'] != reservation['request_id']
                    or row['payable_id'] != reservation['payable_id']
                    or not release.get('release_reason', '').startswith('matched:')
                    or (PAYMENT_MATCHES, row['settlement_line_id']) not in self.base.refs(release['fact_refs'])
                    or row.get('installment_key') != reservation.get('installment_key')
                    or Decimal(row['amount']) <= 0):
                raise ConflictError('申请占用恢复必须逐项指向原真实匹配消耗及稳定分期。')
            self._batch(c, u, row)
            restored.setdefault(release['id'], []).append(Decimal(row['amount']))
        for release_id, amounts in restored.items():
            if exact_sum(amounts) > Decimal(by_id[release_id]['amount']):
                raise ConflictError('恢复超过指定匹配释放的原始净消费。')
        if as_of and local_day(reservation) > as_of:
            return Decimal(0)
        amount = exact_sum([Decimal(reservation['amount']),
            exact_sum(Decimal(r['amount']) for r in releases if not as_of or local_day(r) <= as_of).copy_negate(),
            exact_sum(Decimal(r['amount']) for r in restores if not as_of or local_day(r) <= as_of)])
        if amount < 0 or amount > Decimal(reservation['amount']):
            raise ConflictError('申请保留的实际释放与恢复超过原批准容量。')
        return amount

    def transfer_history(self, c, u, advance, as_of=None):
        self._date(as_of)
        transfers = self.base.rows(c, u, ADVANCE_TRANSFERS, 'advance_id', advance['id'])
        inverses = self.base.rows(c, u, ADVANCE_TRANSFER_INVERSES, 'advance_id', advance['id'])
        self._verify(c, u, [advance, *transfers, *inverses])
        by_id = {r['id']: r for r in transfers}
        for inverse in inverses:
            transfer = by_id.get(inverse['advance_transfer_id'])
            if (not transfer or any(inverse.get(k) != advance.get(k) for k in
                    ('purchase_id', 'allocation_id', 'currency')) or Decimal(inverse['amount']) <= 0):
                raise ConflictError('逆核转须指向原预付的真实同资金范围核转。')
            refs = self.base.refs(transfer['fact_refs'])
            if (inverse.get('settlement_line_id') and (PAYMENT_MATCHES, inverse['settlement_line_id']) not in refs
                    or inverse.get('converted_request_id') and (PAYMENT_REQUESTS, inverse['converted_request_id']) not in refs):
                raise ConflictError('逆核转结算或转换申请与原消费不一致。')
            if (Decimal(inverse['amount']) != Decimal(transfer['amount'])
                    or bool(inverse.get('settlement_line_id')) == bool(inverse.get('converted_request_id'))):
                raise ConflictError('此版本逆核转必须对应完整原消费，并明确已付或未付用途。')
            self._batch(c, u, inverse)
            if inverse.get('converted_request_id'):
                cancelled = [r for r in self.base.rows(c, u, RESERVATION_RELEASES,
                    'request_id', inverse['converted_request_id'])
                    if r.get('correction_batch_id') == inverse['correction_batch_id']
                    and r.get('release_reason') == 'purpose_inverse_not_executed']
                if exact_sum(Decimal(r['amount']) for r in cancelled) != Decimal(inverse['amount']):
                    raise ConflictError('未付逆核转缺少同批原转换申请的实际保留释放。')
                self._verify(c, u, cancelled)
        history = []
        for transfer in transfers:
            if any(transfer.get(k) != advance.get(k) for k in ('purchase_id', 'allocation_id', 'currency')):
                raise ConflictError('预付核转与原义务的资金范围或币种不一致。')
            related = [r for r in inverses if r['advance_transfer_id'] == transfer['id']]
            total = exact_sum(Decimal(r['amount']) for r in related)
            if total > Decimal(transfer['amount']):
                raise ConflictError('逆核转累计超过指定原核转真实净额。')
            if as_of and local_day(transfer) > as_of:
                continue
            selected = [r for r in related if not as_of or local_day(r) <= as_of]
            inversed = exact_sum(Decimal(r['amount']) for r in selected)
            refs = self.base.refs(transfer['fact_refs'])
            history.append({**{k: transfer.get(k) for k in ('id', 'source_id', 'payable_id',
                'payment_event_id', 'amount', 'currency', 'recorded_at')},
                'converted_request_id': next((i for k, i in refs if k == PAYMENT_REQUESTS), None),
                'settlement_line_id': next((i for k, i in refs if k == PAYMENT_MATCHES), None),
                'inversed_amount': rendered(inversed),
                'effective_amount': rendered(exact_sum([Decimal(transfer['amount']), inversed.copy_negate()])),
                'inverse_history': [{k: r.get(k) for k in ('id', 'source_id', 'amount',
                    'recorded_at', 'correction_batch_id')} for r in selected]})
        return history

    def advance_remaining(self, c, u, advance, as_of=None):
        history = self.transfer_history(c, u, advance, as_of)
        if as_of and local_day(advance) > as_of:
            return Decimal(0)
        remaining = exact_sum([Decimal(advance['amount']),
            exact_sum(Decimal(r['effective_amount']) for r in history).copy_negate()])
        if remaining < 0 or remaining > Decimal(advance['amount']):
            raise ConflictError('预付有效核转与逆核转超过原义务真实容量。')
        return remaining
