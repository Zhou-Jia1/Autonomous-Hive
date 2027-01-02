"""Explicit approved purpose corrections, committed as one complete financial candidate."""
import re
from datetime import datetime
from decimal import Decimal
from typing import Literal

from fastapi import Depends, Query

from hive.enterprise.procurement import exact_sum, number, rendered
from hive.enterprise.procurement_finance_contract import (
    ADVANCE_TRANSFERS,
    ADVANCES,
    COMMANDS,
    INTENT_OBSERVATIONS,
    INVOICE_MATCHES,
    INVOICES,
    PAYABLES,
    PAYMENT_EVENTS,
    PAYMENT_INTENTS,
    PAYMENT_MATCH_REVERSALS,
    PAYMENT_MATCHES,
    PAYMENT_REQUESTS,
    PAYMENT_RESERVATIONS,
    RESERVATION_RELEASES,
    SCHEDULES,
)
from hive.enterprise.procurement_financial_floor import FinancialFloor
from hive.enterprise.procurement_payables import ProcurementPayableService
from hive.enterprise.procurement_payment_models import ApplySource
from hive.enterprise.procurement_purpose_contract import (
    ADVANCE_TRANSFER_INVERSES,
    ENDPOINT,
    PAYLOAD_TYPE,
    PURPOSE_CORRECTIONS,
    RESERVATION_RESTORES,
    SOURCE_KEY,
)
from hive.enterprise.procurement_purpose_models import PurposeCorrectionCreate, PurposeCorrectionPreview
from hive.enterprise.procurement_purpose_state import PurposeState
from hive.enterprise.procurement_settlement_base import SettlementBase
from hive.enterprise.procurement_time import BUSINESS_ZONE, local_day
from hive.enterprise.read_scope import scope_reads
from hive.enterprise.records import RECORDS, lock_key, stable_id
from hive.enterprise.revenue_base import ReadProjection
from hive.store import AccessError, ConflictError

CREATE_ACTION = 'purpose_correction_create'
APPLY_ACTION = 'purpose_correction_apply'
PurposeAction = Literal['purpose_correction_create', 'purpose_correction_apply']


class ProcurementPurposeCorrectionService:
    def __init__(self, store, materials=None):
        self.store, self.base = store, SettlementBase(store, materials)
        self.payables = ProcurementPayableService(store, materials)
        self.state = PurposeState(self.base)
        self.identity = self.payables.identity

    def validate_replay(self, c, user, command):
        """Shared by dedicated and generic recovery; draft creation needs no future file."""
        if command is None or command.get('action') not in {CREATE_ACTION, APPLY_ACTION}:
            return
        self.base.context(c, user, fact_refs=[(COMMANDS, command['id'])], origin_ids=command['origin_ids'])
        source = self.base.record(ReadProjection(c), user, command['source_id'])
        self._data(source)
        if command['action'] == APPLY_ACTION:
            if command.get('generated') or command['result_kind'] != PURPOSE_CORRECTIONS:
                raise ConflictError('用途更正应用回执缺少实际批准的完整批次。')
            self._actual(c, user, PURPOSE_CORRECTIONS, command['result_id'])
        elif not command.get('generated') or command['result_kind'] != RECORDS:
            raise ConflictError('用途更正生成回执与原来源创建不一致。')
        elif source.get('domain_locks', {}).get('procurement_settlement'):
            # Once this proposal has become financial authority, even its create
            # receipt must not present an invalid effective original as intact.
            self.base.approved(c, user, source, SOURCE_KEY)
            self.base.verify_materials(c, user, source)
        # Authority comes from the original consumption, not only its routing IDs.
        # A generated draft itself may not yet have any uploaded/approved original.
        for kind, identifier in self.base.refs(self.base.payload(source['values']['finance_data'])['fact_refs']):
            self._actual(c, user, kind, identifier)

    def _replay(self, c, user, command, fingerprint=None, anchor=None):
        result = self.base.replay(c, user, command, fingerprint, anchor)
        if result is not None:
            self.validate_replay(c, user, command)
        return result

    def _actual(self, c, u, kind, identifier):
        row = self.base.raw(c, u, kind, identifier)
        self.base.context(c, u, fact_refs=[(kind, identifier)])
        source = self.base.record(ReadProjection(c), u, row['source_id'])
        self.base.approved(c, u, source)
        self.base.verify_materials(c, u, source)
        return row

    def _payable_description(self, c, u, payable_id, installment_key=None):
        """Display only facts already belonging to this AP's full authorized chain."""
        payable = self._display_fact(c, u, PAYABLES, payable_id)
        closed = self.base.context(c, u, fact_refs=[(PAYABLES, payable_id)])
        invoice = self.base.raw(c, u, INVOICES, payable['invoice_id'])
        match = self.base.raw(c, u, INVOICE_MATCHES, payable['match_id'])
        if any(row['source_id'] not in closed for row in (invoice, match)):
            raise ConflictError('业务描述不能越出原应付已有的完整来源引用。')
        invoice = self._display_fact(c, u, INVOICES, invoice['id'])
        match = self._display_fact(c, u, INVOICE_MATCHES, match['id'])
        purchase = self.base.record(ReadProjection(c), u, payable['purchase_id'])
        if purchase['id'] not in closed:
            raise ConflictError('业务描述缺少原应付的实际采购来源。')
        selected = [(index, row) for index, row in enumerate(invoice['lines']) if row['id'] == match['invoice_line_id']]
        if len(selected) != 1:
            raise ConflictError('业务描述须指向原正式发票的真实票面行。')
        line_number, invoice_line = selected[0][0] + 1, selected[0][1]
        basis = match['order_basis']
        if basis['source_id'] not in closed:
            raise ConflictError('订单描述不能扩展原事实的公开来源范围。')
        issue = self._display_fact(c, u, basis['issue_kind'], basis['issue_id'])
        due_date, installment_label = None, '原用途未指定批准分期'
        if installment_key:
            schedule = self.payables._schedule(c, u, payable_id)
            if not schedule:
                raise ConflictError('原稳定分期缺少当前实际批准方案。')
            schedule = self._display_fact(c, u, SCHEDULES, schedule['id'])
            items = [(index, row) for index, row in enumerate(schedule['installments']) if row['key'] == installment_key]
            if len(items) != 1 or schedule['payable_id'] != payable_id:
                raise ConflictError('分期描述须属于此应付的实际稳定期次。')
            due_date = items[0][1]['due_date']
            installment_label = f'原稳定第{items[0][0] + 1}期 · 到期 {due_date}'
        description = {'invoice_identity': invoice['official_identity'], 'invoice_line_number': line_number,
            'invoice_line_description': invoice_line['description'], 'order_number': issue['order_number'],
            'order_revision': issue['revision'], 'purchase_title': purchase['title'],
            'installment_key': installment_key, 'due_date': due_date, 'installment_label': installment_label}
        description['context_label'] = (f"发票 {description['invoice_identity']} · 第{line_number}行 {invoice_line['description']} · "
            f"原采购 {purchase['title']} · 订单 {issue['order_number']} 第{issue['revision']}版 · {installment_label}")
        return description

    def _display_fact(self, c, u, kind, identifier):
        # Descriptions add no new financial/material authority. Every display
        # lookup still enforces the existing complete current/first ACL closure.
        self.base.context(c, u, fact_refs=[(kind, identifier)])
        return self.base.raw(c, u, kind, identifier)

    def _reservation_description(self, c, u, reservation, remaining):
        reservation = self._display_fact(c, u, PAYMENT_RESERVATIONS, reservation['id'])
        request = self._display_fact(c, u, PAYMENT_REQUESTS, reservation['request_id'])
        source = self.base.record(ReadProjection(c), u, request['source_id'])
        description = self._payable_description(c, u, reservation['payable_id'], reservation.get('installment_key'))
        label = f"原申请 {source['title']} · {description['context_label']}"
        return {**description, 'id': reservation['id'], 'request_id': request['id'],
            'payable_id': reservation['payable_id'], 'request_source_id': source['id'],
            'label': label, 'context_label': label, 'currency': request['currency'],
            'original_amount': reservation['amount'], 'remaining_amount': remaining}

    def _consumption_description(self, c, u, row):
        description = self._payable_description(c, u, row['payable_id'], row.get('installment_key'))
        source = self.base.record(ReadProjection(c), u, row['source_id'])
        data = self.base.payload(source['values']['finance_data'])['data']
        local_day(row)  # Reject ambiguous time rather than guessing a display chronology.
        recorded = datetime.fromisoformat(row['recorded_at']).astimezone(BUSINESS_ZONE).isoformat(timespec='microseconds')
        fragment = ''
        if row.get('key'):
            for index, line in enumerate(data.get('lines', [])):
                if line.get('key') == row['key'] and line.get('payable_id') == row['payable_id']:
                    fragment = f' · 该实际结算来源第{index + 1}行'
            for index, target in enumerate(data.get('targets', [])):
                for position, line in enumerate(target.get('rematches', [])):
                    if (line['key'] == row['key'] and line['payable_id'] == row['payable_id']
                            and row['id'] == stable_id(row.get('correction_batch_id'), index, line['key'], 'rematch')):
                        fragment = f' · 已批准更正第{index + 1}项重匹配第{position + 1}行'
        evidence = ''
        if row.get('payment_event_id'):
            cash = self.identity.state(c, u, row['payment_event_id'])
            cash_source = self.base.record(ReadProjection(c), u, cash['source_id'])
            cash_data = self.base.payload(cash_source['values']['finance_data'])['data']
            reference = cash_data.get('source_reference', '')
            if isinstance(reference, str) and reference and not re.fullmatch(r'[a-fA-F0-9-]{24,}', reference):
                evidence = ' · 实际凭据编号 ' + reference
            evidence += ' · 凭据日期 ' + cash['paid_date']
        description['context_label'] += (f" · 实际消费来源 {source['title']}{fragment} · 记录 {recorded}"
            f" · 原消费 {row['amount']} {row['currency']}{evidence}")
        return description

    def _candidate(self, c, u, targets):
        targets = [t.model_dump() if hasattr(t, 'model_dump') else t for t in targets]
        plans, refs, origins = [], set(), set()
        payables, advances, cashes, reservations = {}, {}, {}, {}
        sd, rd, ad, cd, slots_s, slots_r = {}, {}, {}, {}, {}, {}

        def delta(mapping, key, amount):
            mapping[key] = exact_sum([mapping.get(key, Decimal(0)), amount])

        def payable(identifier):
            if identifier not in payables:
                payables[identifier] = self.payables.payable_state(c, u, identifier)
                refs.add((PAYABLES, identifier))
                origins.add(payables[identifier]['purchase_id'])
            return payables[identifier]

        def reserve(row):
            if row['id'] not in reservations:
                reservations[row['id']] = (row, self.state.reservation_remaining(c, u, row))
                refs.add((PAYMENT_RESERVATIONS, row['id']))
            return reservations[row['id']]

        def slot(mapping, state, key, amount):
            if key:
                if not state['schedule'] or not any(i['key'] == key for i in state['installments']):
                    raise ConflictError('原稳定分期已不在当前批准方案，不能自动改用另一分期。')
                delta(mapping, (state['id'], key), amount)

        for index, target in enumerate(targets):
            operation = target['operation']
            plan = {'index': index, 'target': target, 'restores': [], 'cancel_reservations': []}
            line = None
            if target.get('settlement_line_id'):
                line = self._actual(c, u, PAYMENT_MATCHES, target['settlement_line_id'])
                refs.add((PAYMENT_MATCHES, line['id']))
                if self.base.rows(c, u, PAYMENT_MATCH_REVERSALS, 'settlement_line_id', line['id']):
                    raise ConflictError('原完整结算行已被反转，不能再次消费或恢复。')
                state = payable(line['payable_id'])
                cash = self.identity.state(c, u, line['payment_event_id'])
                self.payables.profiles.account_basis(c, u, cash['account_id'], current=False)
                cashes[cash['id']] = cash
                refs.add((PAYMENT_EVENTS, cash['id']))
                amount = Decimal(line['amount'])
                if line.get('purchase_id') != state['purchase_id'] or line['currency'] != state['currency'] or line['currency'] != cash['currency']:
                    raise ConflictError('原结算、真实应付和 canonical 现金的资金范围或币种不一致。')
                delta(sd, state['id'], amount.copy_negate())
                delta(cd, cash['id'], amount)
                slot(slots_s, state, line.get('installment_key'), amount.copy_negate())
                plan.update(line=line, cash=cash)
            if operation == 'request_settlement_reverse':
                request_id = line.get('request_id')
                if not request_id or cash.get('request_id') != request_id or cash.get('advance_id'):
                    raise ConflictError('须保留原结算和 canonical 现金一致的付款申请用途。')
                request = self._actual(c, u, PAYMENT_REQUESTS, request_id)
                if request['account_id'] != cash['account_id'] or request['currency'] != cash['currency']:
                    raise ConflictError('申请、原现金账户不一致。')
                refs.add((PAYMENT_REQUESTS, request_id))
                releases = [r for r in self.base.rows(c, u, RESERVATION_RELEASES)
                    if (PAYMENT_MATCHES, line['id']) in self.base.refs(r['fact_refs'])]
                if not releases or target['reservation_release_ids'] and set(target['reservation_release_ids']) != {r['id'] for r in releases}:
                    raise ConflictError('须完整明确此原结算实际消耗的匹配释放，不可猜测或遗漏。')
                target['reservation_release_ids'] = sorted(r['id'] for r in releases)
                if exact_sum(Decimal(r['amount']) for r in releases) != Decimal(line['amount']):
                    raise ConflictError('整行结算金额与实际原匹配释放不一致。')
                for release in releases:
                    self._actual(c, u, RESERVATION_RELEASES, release['id'])
                    reservation = self._actual(c, u, PAYMENT_RESERVATIONS, release['reservation_id'])
                    reserve(reservation)
                    if (release.get('request_id') != request_id or reservation['request_id'] != request_id
                            or release['payable_id'] != line['payable_id']
                            or reservation['payable_id'] != line['payable_id']
                            or not release.get('release_reason', '').startswith('matched:')):
                        raise ConflictError('恢复依据不是此申请、应付及原S的真实匹配消费。')
                    if self.base.rows(c, u, RESERVATION_RESTORES, 'release_id', release['id']):
                        raise ConflictError('此原匹配释放已恢复，不能再次恢复。')
                    refs.add((RESERVATION_RELEASES, release['id']))
                    restored = Decimal(release['amount'])
                    if restored <= 0:
                        raise ConflictError('原匹配释放必须有实际正数金额。')
                    delta(rd, reservation['id'], restored)
                    slot(slots_r, state, reservation.get('installment_key'), restored)
                    plan['restores'].append((release, reservation))
                if len({r['id'] for _, r in plan['restores']}) != 1:
                    raise ConflictError('初版须明确同一原申请应付的唯一保留槽位。')
                plan['reservation'] = plan['restores'][0][1]
            else:
                transfer = self._actual(c, u, ADVANCE_TRANSFERS, target['advance_transfer_id'])
                advance = self._actual(c, u, ADVANCES, transfer['advance_id'])
                self.payables.profiles.account_basis(c, u, advance['account_id'], current=False)
                history = self.state.transfer_history(c, u, advance)
                original = next(t for t in history if t['id'] == transfer['id'])
                if Decimal(original['inversed_amount']) != 0:
                    raise ConflictError('此原核转已被逆转，不能再次消费原核转额度。')
                if Decimal(original['effective_amount']) != Decimal(transfer['amount']):
                    raise ConflictError('原核转的实际净消费已变化。')
                advances[advance['id']] = advance
                refs.update([(ADVANCES, advance['id']), (ADVANCE_TRANSFERS, transfer['id'])])
                origins.add(advance['purchase_id'])
                state = payable(transfer['payable_id'])
                for key in ('purchase_id', 'allocation_id', 'currency', 'buyer_id', 'supplier_profile_id'):
                    if state.get(key) != advance.get(key):
                        raise ConflictError('原核转、应付和预付资金范围或主体不一致。')
                delta(ad, advance['id'], Decimal(transfer['amount']))
                plan.update(advance=advance, transfer=transfer)
                if operation == 'paid_advance_transfer_inverse':
                    if (not transfer.get('payment_event_id') or original['settlement_line_id'] != line['id']
                            or line.get('advance_id') != advance['id'] or cash.get('advance_id') != advance['id']
                            or cash.get('request_id') or cash['account_id'] != advance['account_id']
                            or self.identity.canonical(c, u, transfer['payment_event_id']) != cash['id']
                            or line['payable_id'] != transfer['payable_id']
                            or line['amount'] != transfer['amount']):
                        raise ConflictError('已付逆核转须逐项对应原完整S、原核转和同一用途 canonical 现金。')
                else:
                    request_id = original['converted_request_id']
                    if transfer.get('payment_event_id') or not request_id or original['settlement_line_id']:
                        raise ConflictError('未付逆核转须对应真实未付转换申请，不能借此反转实际现金。')
                    request = self._actual(c, u, PAYMENT_REQUESTS, request_id)
                    if (request.get('converted_advance_id') != advance['id'] or request.get('execution_state') != 'not_dispatched'
                            or request['account_id'] != advance['account_id'] or request['currency'] != advance['currency']
                            or request['amount'] != transfer['amount'] or len(request['lines']) != 1
                            or request['lines'][0]['payable_id'] != transfer['payable_id']):
                        raise ConflictError('原转换申请已不属于明确未派发状态。')
                    if (self.base.rows(c, u, PAYMENT_EVENTS, 'request_id', request_id)
                            or self.base.rows(c, u, PAYMENT_EVENTS, 'advance_id', advance['id'])
                            or self.base.rows(c, u, PAYMENT_INTENTS, 'request_id', request_id)
                            or self.base.rows(c, u, PAYMENT_INTENTS, 'advance_id', advance['id'])):
                        raise ConflictError('已有实际现金或派发记录，不能按未执行逆转转换申请。')
                    observations = self.base.rows(c, u, INTENT_OBSERVATIONS, 'request_id', request_id)
                    advance_observations = self.base.rows(c, u, INTENT_OBSERVATIONS, 'advance_id', advance['id'])
                    if (not observations or max(observations, key=lambda r: (r['recorded_at'], r['id']))['state'] != 'not_executed'
                            or advance_observations and max(advance_observations, key=lambda r: (r['recorded_at'], r['id']))['state'] == 'outcome_unknown'):
                        raise ConflictError('须有转换申请当前真实批准的未执行依据，未知结果不能逆转。')
                    for observation in [*observations, *advance_observations]:
                        self._actual(c, u, INTENT_OBSERVATIONS, observation['id'])
                        refs.add((INTENT_OBSERVATIONS, observation['id']))
                    held = self.base.rows(c, u, PAYMENT_RESERVATIONS, 'request_id', request_id)
                    if not held or exact_sum(self.state.reservation_remaining(c, u, r) for r in held) != Decimal(transfer['amount']):
                        raise ConflictError('转换保留已被消费或释放，不能按原全额未执行恢复。')
                    for reservation in held:
                        reserve(reservation)
                        value = reservations[reservation['id']][1]
                        delta(rd, reservation['id'], value.copy_negate())
                        slot(slots_r, payable(reservation['payable_id']), reservation.get('installment_key'), value.copy_negate())
                        plan['cancel_reservations'].append(reservation)
                    refs.add((PAYMENT_REQUESTS, request_id))
                    plan['converted_request_id'] = request_id
            for rematch in target['rematches']:
                new_state = payable(rematch['payable_id'])
                value = number(rematch['amount'], '同批重新匹配', currency=new_state['currency'], positive=True)
                if operation == 'request_settlement_reverse':
                    reservation = plan['reservation']
                    if (rematch['payable_id'] != reservation['payable_id']
                            or rematch.get('installment_key') != (reservation.get('installment_key') or line.get('installment_key'))):
                        raise ConflictError('申请重新匹配须保留原应付和稳定分期用途。')
                    delta(rd, reservation['id'], value.copy_negate())
                    slot(slots_r, new_state, reservation.get('installment_key'), value.copy_negate())
                else:
                    if any(new_state.get(k) != advance.get(k) for k in
                           ('purchase_id', 'allocation_id', 'buyer_id', 'supplier_profile_id', 'currency')):
                        raise ConflictError('预付重新核转须保留原预付的资金份额、主体和币种。')
                    delta(ad, advance['id'], value.copy_negate())
                if any(new_state.get(k) != cash.get(k) for k in ('buyer_id', 'supplier_profile_id', 'currency')):
                    raise ConflictError('重新匹配的主体或币种不属于原现金用途。')
                if rematch.get('installment_key') and (not new_state['schedule'] or rematch['schedule_id'] != new_state['schedule']['id']):
                    raise ConflictError('重新匹配须引用当前批准分期版本。')
                delta(sd, new_state['id'], value)
                delta(cd, cash['id'], value.copy_negate())
                slot(slots_s, new_state, rematch.get('installment_key'), value)
            plans.append(plan)

        final_reservations = {}
        for identifier, (reservation, value) in reservations.items():
            remaining = exact_sum([value, rd.get(identifier, Decimal(0))])
            if remaining < 0 or remaining > Decimal(reservation['amount']):
                raise ConflictError('本批恢复和重新消费超过原保留槽位真实容量。')
            final_reservations[identifier] = rendered(remaining)
        final_payables = []
        for identifier, state in sorted(payables.items()):
            settled = exact_sum([Decimal(state['settled_amount']), sd.get(identifier, Decimal(0))])
            reserved = exact_sum([Decimal(state['reserved_amount']), *[value for r, value in rd.items()
                if reservations[r][0]['payable_id'] == identifier]])
            if settled < 0 or reserved < 0 or exact_sum([settled, reserved]) > Decimal(state['debt_amount']):
                raise ConflictError('更正最终结算与恢复占用超过当前真实债务，必须整批拒绝。')
            installments = []
            for item in state['installments']:
                key = (identifier, item['key'])
                paid = exact_sum([Decimal(item['settled_amount']), slots_s.get(key, Decimal(0))])
                held = exact_sum([Decimal(item['reserved_amount']), slots_r.get(key, Decimal(0))])
                if paid < 0 or held < 0 or exact_sum([paid, held]) > Decimal(item['amount']):
                    raise ConflictError('更正最终结算与恢复占用超过当前批准稳定分期容量。')
                installments.append({'key': item['key'], 'settled_amount': rendered(paid), 'reserved_amount': rendered(held)})
            final_payables.append({'id': identifier, 'purchase_id': state['purchase_id'], 'epoch': state['epoch'],
                'schedule_id': state['schedule']['id'] if state['schedule'] else None,
                'debt_amount': state['debt_amount'], 'settled_amount': rendered(settled), 'reserved_amount': rendered(reserved),
                'open_amount': rendered(exact_sum([Decimal(state['debt_amount']), settled.copy_negate()])), 'installments': installments})
        final_advances, advance_deltas = [], []
        for identifier, advance in sorted(advances.items()):
            remaining = exact_sum([self.state.advance_remaining(c, u, advance), ad.get(identifier, Decimal(0))])
            if remaining < 0 or remaining > Decimal(advance['amount']):
                raise ConflictError('本批逆核转与重新核转超过原预付义务容量。')
            final_advances.append({'id': identifier, 'remaining_amount': rendered(remaining)})
            advance_deltas.append({'advance_id': identifier, 'purchase_id': advance['purchase_id'],
                'allocation_id': advance.get('allocation_id'), 'amount': rendered(ad.get(identifier, Decimal(0)))})
        final_cashes = []
        for identifier, cash in sorted(cashes.items()):
            available = exact_sum([Decimal(cash['available_amount']), cd.get(identifier, Decimal(0))])
            if available < 0 or available > exact_sum([Decimal(cash['amount']), Decimal(cash['refunded_amount']).copy_negate()]):
                raise ConflictError('更正整批重新匹配超过 canonical 现金原有唯一本金。')
            final_cashes.append({'id': identifier, 'amount': cash['amount'], 'available_amount': rendered(available),
                'request_id': cash.get('request_id'), 'advance_id': cash.get('advance_id')})
        self.base.context(c, u, fact_refs=refs, origin_ids=origins)
        floor = FinancialFloor(self.base).evaluate(c, u, sorted(origins), advance_deltas=advance_deltas)
        floor['scopes'] = sorted(floor['scopes'], key=lambda row: (row['purchase_id'], row.get('allocation_id') or ''))
        changes = []
        for plan in plans:
            original = plan.get('line') or plan['transfer']
            title = self.base.record(ReadProjection(c), u, original['source_id'])['title']
            changes.append({'operation': plan['target']['operation'], 'label': title,
                'context_label': self._consumption_description(c, u, original)['context_label'],
                'amount': original['amount'], 'currency': original['currency'],
                'settlement_reversal_amount': original['amount'] if plan.get('line') else '0',
                'reservation_restore_amount': rendered(exact_sum(Decimal(r['amount']) for r, _ in plan['restores'])),
                'advance_restore_amount': plan['transfer']['amount'] if 'transfer' in plan else '0',
                'reservation_release_amount': rendered(exact_sum(Decimal(r['amount']) for r in plan['cancel_reservations'])),
                'rematch_amount': rendered(exact_sum(Decimal(r['amount']) for r in plan['target']['rematches']))})
        reservation_descriptors = [self._reservation_description(c, u, reservations[identifier][0], amount)
            for identifier, amount in sorted(final_reservations.items())]
        public = {'targets': targets, 'changes': changes, 'payables': final_payables, 'advances': final_advances,
            'reservation_descriptors': reservation_descriptors,
            'payments': final_cashes, 'reservations': final_reservations, 'financial_floor': floor, 'valid': True}
        footprint = {'payables': [{k: p[k] for k in ('id', 'epoch', 'debt_amount', 'settled_amount', 'reserved_amount', 'schedule', 'installments')}
                       for _, p in sorted(payables.items())],
            'cash': [{**cash, 'matches': sorted(cash['matches'], key=lambda row: row['id'])}
                     for cash in sorted(cashes.values(), key=lambda row: row['id'])],
            'reservations': {i: rendered(v) for i, (_, v) in sorted(reservations.items())},
            'advance_remaining': {i: rendered(self.state.advance_remaining(c, u, a)) for i, a in sorted(advances.items())},
            'refs': [(kind, identifier, stable_id(self.base.raw(c, u, kind, identifier))) for kind, identifier in sorted(refs)],
            'candidate': {**{key: value for key, value in public.items() if key != 'reservation_descriptors'},
                          'changes': [{key: value for key, value in change.items() if key != 'context_label'} for change in changes]}}
        public['state_digest'] = stable_id(footprint)
        return public, plans, refs, origins

    def preview(self, user, request):
        body = request if isinstance(request, PurposeCorrectionPreview) else PurposeCorrectionPreview.model_validate(request)
        with self.store._read_snapshot() as c:
            user = self.base.admit(c, user)
            c = scope_reads(c)
            self.base.version(self.base.record(ReadProjection(c), user, body.anchor_id), body.version)
            public, _, _, origins = self._candidate(c, user, body.targets)
            for identifier in {body.anchor_id, *origins}:
                self.base.record(ReadProjection(c), user, identifier, write=True)
            return public

    def create(self, user, request):
        body = request if isinstance(request, PurposeCorrectionCreate) else PurposeCorrectionCreate.model_validate(request)
        fingerprint = stable_id(body.model_dump())
        with self.store._transaction() as c:
            user = self.base.admit(c, user)
            command_id, command = self.base.command(c, user, CREATE_ACTION, body.idempotency_key)
            replay = self._replay(c, user, command, fingerprint)
            if replay:
                return replay
            _, _, refs, origins = self._candidate(c, user, body.targets)
            ids = self.base.context(c, user, record_ids=[body.anchor_id], fact_refs=refs, origin_ids=origins)
            locked = self.base.lock(c, user, ids, {body.anchor_id, *origins}, origins)
            anchor = locked[body.anchor_id]
            self.base.version(anchor, body.version)
            candidate, _, refs, origins = self._candidate(c, user, body.targets)
            if candidate['state_digest'] != body.expected_state_digest:
                raise ConflictError('用途更正候选已变化，请保留输入并重新预览。')
            data = {'payload_type': PAYLOAD_TYPE, 'targets': candidate['targets'],
                    'expected_state_digest': body.expected_state_digest, 'preview': candidate}
            source = self.base.make_source(c, user, SOURCE_KEY, anchor, data, body.reason, command_id,
                fact_refs=refs, extra_values=body.extra_values, fingerprint=fingerprint)
            self.base.save_command(c, user, command_id, fingerprint, CREATE_ACTION, source, RECORDS, source['id'],
                record_ids=[body.anchor_id], fact_refs=refs, origin_ids=origins, anchor_ids=[body.anchor_id], generated=True)
            return {'record': self.base.present(c, user, source), 'result': self.base.present(c, user, source),
                    'result_kind': RECORDS, 'replayed': False}

    def _commit(self, c, u, source, data, candidate, plans, refs, origins):
        batch_id = stable_id(source['id'], 'purpose-correction-batch')
        frozen_preview = data.get('preview', candidate)
        batch = self.base.fact(c, u, PURPOSE_CORRECTIONS, batch_id, source,
            {'payload_type': PAYLOAD_TYPE, 'targets': data['targets'], 'state_digest': candidate['state_digest'],
             'final_payables': candidate['payables'], 'final_advances': candidate['advances'],
             'final_payments': candidate['payments'], 'final_reservations': candidate['reservations'],
             'final_reservation_descriptors': frozen_preview.get('reservation_descriptors', []),
             'financial_floor': candidate['financial_floor'], 'preview': frozen_preview}, fact_refs=refs, origin_ids=origins)
        for plan in plans:
            target, index = plan['target'], plan['index']
            operation = target['operation']
            line = plan.get('line')
            if line:
                self.base.fact(c, u, PAYMENT_MATCH_REVERSALS, stable_id(batch_id, index, 'reverse'), source,
                    {'settlement_line_id': line['id'], 'payment_event_id': line['payment_event_id'],
                     'payable_id': line['payable_id'], 'amount': line['amount'], 'reason': source['values']['reason'],
                     'correction_batch_id': batch_id}, fact_refs=[(PAYMENT_MATCHES, line['id']), (PURPOSE_CORRECTIONS, batch_id)],
                    origin_ids=line['origin_ids'])
            for release, reservation in plan['restores']:
                self.base.fact(c, u, RESERVATION_RESTORES, stable_id(batch_id, release['id'], 'restore'), source,
                    {'reservation_id': reservation['id'], 'release_id': release['id'], 'settlement_line_id': line['id'],
                     'request_id': reservation['request_id'], 'payable_id': reservation['payable_id'],
                     'installment_key': reservation.get('installment_key'), 'original_schedule_id': reservation.get('schedule_id'),
                     'schedule_id': next(p['schedule_id'] for p in candidate['payables'] if p['id'] == reservation['payable_id']),
                     'amount': release['amount'], 'currency': line['currency'], 'correction_batch_id': batch_id},
                    fact_refs=[(PAYMENT_RESERVATIONS, reservation['id']), (RESERVATION_RELEASES, release['id']),
                               (PAYMENT_MATCHES, line['id']), (PURPOSE_CORRECTIONS, batch_id)], origin_ids=reservation['origin_ids'])
            if 'advance' in plan:
                advance, transfer = plan['advance'], plan['transfer']
                inverse_refs = [(ADVANCES, advance['id']), (ADVANCE_TRANSFERS, transfer['id']), (PURPOSE_CORRECTIONS, batch_id)]
                if line:
                    inverse_refs.extend([(PAYMENT_MATCHES, line['id']), (PAYMENT_EVENTS, plan['cash']['id'])])
                if plan.get('converted_request_id'):
                    inverse_refs.append((PAYMENT_REQUESTS, plan['converted_request_id']))
                self.base.fact(c, u, ADVANCE_TRANSFER_INVERSES, stable_id(batch_id, transfer['id'], 'inverse'), source,
                    {'advance_transfer_id': transfer['id'], 'advance_id': advance['id'],
                     'settlement_line_id': line['id'] if line else None,
                     'converted_request_id': plan.get('converted_request_id'),
                     'payment_event_id': plan['cash']['id'] if line else None,
                     'amount': transfer['amount'], 'purchase_id': advance['purchase_id'],
                     'allocation_id': advance.get('allocation_id'), 'currency': advance['currency'],
                     'correction_batch_id': batch_id}, fact_refs=inverse_refs, origin_ids=[advance['purchase_id']])
            for reservation in plan['cancel_reservations']:
                self.base.fact(c, u, RESERVATION_RELEASES, stable_id(batch_id, reservation['id'], 'inverse-cancel'), source,
                    {'reservation_id': reservation['id'], 'request_id': reservation['request_id'],
                     'payable_id': reservation['payable_id'], 'amount': reservation['amount'],
                     'release_reason': 'purpose_inverse_not_executed', 'correction_batch_id': batch_id},
                    fact_refs=[(PAYMENT_RESERVATIONS, reservation['id']), (PURPOSE_CORRECTIONS, batch_id)],
                    origin_ids=reservation['origin_ids'])
            for rematch in target['rematches']:
                cash = plan['cash']
                state = next(p for p in candidate['payables'] if p['id'] == rematch['payable_id'])
                match_id = stable_id(batch_id, index, rematch['key'], 'rematch')
                match_refs = [(PAYMENT_EVENTS, cash['id']), (PAYABLES, state['id']), (PURPOSE_CORRECTIONS, batch_id)]
                values = {**rematch, 'payment_event_id': cash['id'], 'purchase_id': state['purchase_id'],
                    'currency': cash['currency'], 'evidence_class': 'manual_evidence', 'status': 'matched_local',
                    'correction_batch_id': batch_id}
                if operation == 'request_settlement_reverse':
                    values['request_id'] = plan['reservation']['request_id']
                    match_refs.append((PAYMENT_REQUESTS, values['request_id']))
                else:
                    values['advance_id'] = plan['advance']['id']
                    match_refs.append((ADVANCES, values['advance_id']))
                self.base.fact(c, u, PAYMENT_MATCHES, match_id, source, values,
                    fact_refs=match_refs, origin_ids=[state['purchase_id']])
                if operation == 'request_settlement_reverse':
                    reservation = plan['reservation']
                    self.base.fact(c, u, RESERVATION_RELEASES, stable_id(match_id, 'matched-release'), source,
                        {'reservation_id': reservation['id'], 'request_id': reservation['request_id'],
                         'payable_id': state['id'], 'amount': rematch['amount'], 'release_reason': 'matched:' + rematch['key'],
                         'correction_batch_id': batch_id}, fact_refs=[(PAYMENT_RESERVATIONS, reservation['id']),
                            (PAYMENT_MATCHES, match_id), (PURPOSE_CORRECTIONS, batch_id)], origin_ids=reservation['origin_ids'])
                else:
                    advance = plan['advance']
                    self.base.fact(c, u, ADVANCE_TRANSFERS, stable_id(match_id, 'transfer'), source,
                        {'advance_id': advance['id'], 'payable_id': state['id'], 'amount': rematch['amount'],
                         'payment_event_id': cash['id'], 'purchase_id': advance['purchase_id'],
                         'allocation_id': advance.get('allocation_id'), 'currency': advance['currency'],
                         'correction_batch_id': batch_id}, fact_refs=[(ADVANCES, advance['id']),
                            (PAYABLES, state['id']), (PAYMENT_MATCHES, match_id), (PAYMENT_EVENTS, cash['id']),
                            (PURPOSE_CORRECTIONS, batch_id)], origin_ids=[advance['purchase_id']])
        return batch

    def _data(self, source):
        data = self.base.payload(source['values']['finance_data'])['data']
        if source['object_key'] != SOURCE_KEY or data.get('payload_type') != PAYLOAD_TYPE:
            raise ConflictError('此来源不是当前版本的显式用途更正授权。')
        # Revalidate stored targets just as strictly as public intake.
        from hive.enterprise.procurement_purpose_models import PurposeCorrectionTarget
        return {**data, 'targets': [PurposeCorrectionTarget.model_validate(t).model_dump() for t in data['targets']]}

    def apply(self, user, source_id, request):
        body = request if isinstance(request, ApplySource) else ApplySource.model_validate(request)
        fingerprint = stable_id(source_id, body.model_dump())
        with self.store._transaction() as c:
            user = self.base.admit(c, user)
            command_id, command = self.base.command(c, user, APPLY_ACTION, body.idempotency_key)
            replay = self._replay(c, user, command, fingerprint)
            if replay:
                return replay
            ids = self.base.context(c, user, record_ids=[source_id])
            source = self.base.record(ReadProjection(c), user, source_id)
            data = self._data(source)
            generated = [r for r in self.base.rows(c, user, COMMANDS, 'source_id', source_id) if r.get('generated')]
            if len(generated) != 1:
                raise ConflictError('须使用服务生成的用途更正来源。')
            origins = generated[0]['origin_ids']
            locked = self.base.lock(c, user, ids, {source_id, *origins}, origins)
            source = locked[source_id]
            self.base.version(source, body.version)
            data = self.base.approved(c, user, source, SOURCE_KEY)
            self.base.material(c, user, source, body.material_id)
            self._data(source)
            for target in sorted(data['targets'], key=lambda t: (t.get('settlement_line_id') or '', t.get('advance_transfer_id') or '')):
                for kind, identifier in [(PAYMENT_MATCHES, target.get('settlement_line_id')),
                                         (ADVANCE_TRANSFERS, target.get('advance_transfer_id')),
                                         *[(RESERVATION_RELEASES, i) for i in target['reservation_release_ids']]]:
                    if identifier:
                        lock_key(self.store, c, stable_id(user.tenant_id, 'purpose-correction-consumption', kind, identifier))
            candidate, plans, refs, origins = self._candidate(c, user, data['targets'])
            if candidate['state_digest'] != data['expected_state_digest']:
                raise ConflictError('批准后原消费、用途或余额已变化，须重新生成并批准更正。')
            if any(r['action'] == APPLY_ACTION for r in self.base.rows(c, user, COMMANDS, 'source_id', source_id)):
                raise ConflictError('此用途更正来源已生效，请恢复原请求。')
            result = self._commit(c, user, source, data, candidate, plans, refs, origins)
            # Validate real persisted projections only after the complete batch exists.
            for expected in candidate['payables']:
                actual = self.payables.payable_state(c, user, expected['id'])
                if any(actual[key] != expected[key] for key in ('debt_amount', 'settled_amount', 'reserved_amount')):
                    raise ConflictError('用途更正实际持久结果与完整候选不一致。')
            for expected in candidate['advances']:
                actual = self.state.advance_remaining(c, user, self.base.raw(c, user, ADVANCES, expected['id']))
                if rendered(actual) != expected['remaining_amount']:
                    raise ConflictError('实际预付余额与完整逆核转候选不一致。')
            FinancialFloor(self.base).evaluate(c, user, sorted(origins))
            self.base.save_command(c, user, command_id, fingerprint, APPLY_ACTION, source,
                PURPOSE_CORRECTIONS, result['id'], record_ids=[source_id], origin_ids=origins)
            return {'record': self.base.present(c, user, source), 'result': self.base.view(result),
                    'result_kind': PURPOSE_CORRECTIONS, 'replayed': False}

    def source_actions(self, c, user, source):
        if source['object_key'] != SOURCE_KEY:
            return {'actions': {}, 'reasons': {}}
        try:
            self.base.record(ReadProjection(c), user, source['id'], write=True)
            data = self.base.approved(c, user, source, SOURCE_KEY)
            self.base.verify_materials(c, user, source)
            self._data(source)
            if any(r['action'] == APPLY_ACTION for r in self.base.rows(c, user, COMMANDS, 'source_id', source['id'])):
                raise ConflictError('用途更正已生效，可恢复原请求。')
            candidate, _, _, origins = self._candidate(c, user, data['targets'])
            for identifier in origins:
                self.base.record(ReadProjection(c), user, identifier, write=True)
            if candidate['state_digest'] != data['expected_state_digest']:
                raise ConflictError('批准来源的原消费或余额已变化。')
            return {'actions': {APPLY_ACTION: True}, 'reasons': {}}
        except (AccessError, ValueError) as error:
            return {'actions': {APPLY_ACTION: False}, 'reasons': {APPLY_ACTION: str(error)}}

    def status(self, user, anchor, idempotency_key, action=None):
        if action is not None and action not in {CREATE_ACTION, APPLY_ACTION}:
            raise ValueError('须明确原用途更正生成或应用操作。')
        with self.store._transaction() as c:
            user = self.base.admit(c, user)
            matches = []
            for original_action in (action,) if action else (APPLY_ACTION, CREATE_ACTION):
                _, command = self.base.command(c, user, original_action, idempotency_key)
                if command:
                    self.base.context(c, user, fact_refs=[(COMMANDS, command['id'])])
                    matches.append(command)
            if len(matches) > 1:
                raise ConflictError('同一原标识命中多种用途更正操作，须明确原操作类型 action。')
            if matches:
                return self._replay(c, user, matches[0], anchor=anchor)
            record, _ = self.base.resolve(c, user, anchor)
            self.base.context(c, user, record_ids=[record['id']])
            return {'found': False, 'action': action, 'idempotency_key': idempotency_key}

    def history(self, user, anchor):
        with self.store._read_snapshot() as c:
            user = self.base.admit(c, user)
            c = scope_reads(c)
            record, resolved = self.base.resolve(c, user, anchor)
            ids = self.base.context(c, user, record_ids=[record['id']])
            rows = self.base.rows(c, user, PURPOSE_CORRECTIONS)
            output = []
            for row in rows:
                if row['source_id'] == record['id'] or set(row.get('origin_ids', [])) & ids:
                    self._actual(c, user, PURPOSE_CORRECTIONS, row['id'])
                    output.append(self.base.view(row))
            return {'record': self.base.present(c, user, record), 'anchor': resolved, 'batches': output,
                    'bank_status': 'not_connected', 'accounting_status': 'not_connected'}

    def options(self, user, anchor):
        with self.store._read_snapshot() as c:
            user = self.base.admit(c, user)
            c = scope_reads(c)
            record, resolved = self.base.resolve(c, user, anchor)
            ids = self.base.context(c, user, record_ids=[record['id']])
            writable = True
            try:
                self.base.record(ReadProjection(c), user, record['id'], write=True)
            except AccessError:
                writable = False
            candidates = []
            rows = [(PAYMENT_MATCHES, r) for r in self.base.rows(c, user, PAYMENT_MATCHES) if r.get('request_id')]
            rows += [(ADVANCE_TRANSFERS, r) for r in self.base.rows(c, user, ADVANCE_TRANSFERS)]
            for kind, row in rows:
                if not set(row.get('origin_ids', [])) & ids:
                    continue
                try:
                    self._actual(c, user, kind, row['id'])
                    if kind == PAYMENT_MATCHES:
                        target = {'operation': 'request_settlement_reverse', 'settlement_line_id': row['id'],
                            'advance_transfer_id': None, 'reservation_release_ids': [r['id'] for r in
                                self.base.rows(c, user, RESERVATION_RELEASES)
                                if (PAYMENT_MATCHES, row['id']) in self.base.refs(r['fact_refs'])], 'rematches': []}
                        restored = exact_sum(Decimal(r['amount']) for r in self.base.rows(c, user, RESERVATION_RESTORES)
                            if r.get('settlement_line_id') == row['id'])
                        advance = None
                    else:
                        advance = self._actual(c, user, ADVANCES, row['advance_id'])
                        item = next(r for r in self.state.transfer_history(c, user, advance) if r['id'] == row['id'])
                        target = {'operation': 'paid_advance_transfer_inverse' if row.get('payment_event_id') else 'unpaid_advance_transfer_inverse',
                            'settlement_line_id': item['settlement_line_id'], 'advance_transfer_id': row['id'],
                            'reservation_release_ids': [], 'rematches': []}
                        restored = Decimal(item['inversed_amount'])
                    description = self._consumption_description(c, user, row)
                    title = description['context_label']
                    rematch_payables = []
                    reservation_descriptors, release_descriptors = [], []
                    required_installment_key = row.get('installment_key') if kind == PAYMENT_MATCHES else None
                    required_payable_id = row['payable_id'] if kind == PAYMENT_MATCHES else None
                    if kind == PAYMENT_MATCHES:
                        for release_id in target['reservation_release_ids']:
                            release = self._actual(c, user, RESERVATION_RELEASES, release_id)
                            reservation = self._actual(c, user, PAYMENT_RESERVATIONS, release['reservation_id'])
                            if reservation.get('installment_key'):
                                required_installment_key = reservation['installment_key']
                            display = self._reservation_description(c, user, reservation,
                                rendered(self.state.reservation_remaining(c, user, reservation)))
                            if not any(item['id'] == display['id'] for item in reservation_descriptors):
                                reservation_descriptors.append(display)
                            restored_release = exact_sum(Decimal(item['amount']) for item in
                                self.base.rows(c, user, RESERVATION_RESTORES, 'release_id', release['id']))
                            release_descriptors.append({'id': release['id'], 'reservation_id': reservation['id'],
                                'label': display['label'] + ' · 原匹配释放 ' + release['amount'] + ' ' + row['currency'],
                                'amount': release['amount'], 'currency': row['currency'],
                                'already_restored_amount': rendered(restored_release),
                                'remaining_restore_amount': rendered(exact_sum([Decimal(release['amount']), restored_release.copy_negate()]))})
                    if target['operation'] != 'unpaid_advance_transfer_inverse':
                        for p in self.base.rows(c, user, PAYABLES):
                            if (advance and all(p.get(k) == advance.get(k) for k in
                                    ('purchase_id', 'allocation_id', 'buyer_id', 'supplier_profile_id', 'currency'))
                                    or not advance and p['id'] == row['payable_id']):
                                self._actual(c, user, PAYABLES, p['id'])
                                state = self.payables.payable_state(c, user, p['id'])
                                if kind == PAYMENT_MATCHES:
                                    state['installments'] = [item for item in state['installments']
                                        if required_installment_key and item['key'] == required_installment_key]
                                rematch_payables.append({**state,
                                    'label': self._payable_description(c, user, p['id'], required_installment_key)['context_label']})
                    eligible, reason, requires_rematch, default_rematches = writable, '', False, []
                    candidate_origins = set(row.get('origin_ids', []))
                    try:
                        _, _, _, candidate_origins = self._candidate(c, user, [target])
                    except (ConflictError, ValueError) as error:
                        eligible, reason = False, str(error)
                        if target['operation'] == 'paid_advance_transfer_inverse' and rematch_payables:
                            original_match = self._actual(c, user, PAYMENT_MATCHES, target['settlement_line_id'])
                            current = next(p for p in rematch_payables if p['id'] == row['payable_id'])
                            default = {'key': 'original-purpose-rematch', 'payable_id': row['payable_id'], 'amount': row['amount'],
                                'installment_key': original_match.get('installment_key'),
                                'schedule_id': current['schedule']['id'] if original_match.get('installment_key') and current['schedule'] else None}
                            try:
                                _, _, _, candidate_origins = self._candidate(c, user, [{**target, 'rematches': [default]}])
                                eligible, requires_rematch, default_rematches = writable, True, [default]
                            except (ConflictError, ValueError):
                                pass
                    if eligible:
                        try:
                            for identifier in sorted(candidate_origins):
                                self.base.record(ReadProjection(c), user, identifier, write=True)
                        except AccessError as error:
                            eligible, reason = False, str(error)
                    # A paid inverse may require simultaneous rematching to satisfy F.
                    candidates.append({**target, 'source_id': row['source_id'], 'label': title,
                        'context_label': title, 'reservation_descriptors': reservation_descriptors,
                        'reservation_releases': release_descriptors,
                        'amount': row['amount'], 'original_amount': row['amount'], 'currency': row['currency'],
                        'consumed_amount': row['amount'], 'restored_amount': rendered(restored),
                        'remaining_amount': rendered(exact_sum([Decimal(row['amount']), restored.copy_negate()])),
                        'eligible': eligible, 'reason': reason, 'rematch_payables': rematch_payables,
                        'required_payable_id': required_payable_id,
                        'required_installment_key': required_installment_key,
                        'requires_rematch': requires_rematch, 'default_rematches': default_rematches,
                        'same_batch_rematch_supported': bool(rematch_payables)})
                except AccessError:
                    continue
            return {'record': self.base.present(c, user, record), 'anchor': resolved, 'targets': candidates,
                'actions': {CREATE_ACTION: writable and any(item['eligible'] for item in candidates)},
                'bank_status': 'not_connected', 'accounting_status': 'not_connected'}


PurposeCorrectionService = ProcurementPurposeCorrectionService


def install_procurement_purpose_routes(app, store, principal, materials=None):
    service = ProcurementPurposeCorrectionService(store, materials)

    @app.post(ENDPOINT + '/preview')
    def preview(body: PurposeCorrectionPreview, user=Depends(principal)):
        return service.preview(user, body)

    @app.post(ENDPOINT)
    def create(body: PurposeCorrectionCreate, user=Depends(principal)):
        return service.create(user, body)

    @app.get(ENDPOINT + '/status')
    def status(anchor: str, idempotency_key: str = Query(min_length=1, max_length=160),
               action: PurposeAction | None = None, user=Depends(principal)):
        return service.status(user, anchor, idempotency_key, action)

    @app.get(ENDPOINT + '/history')
    def history(anchor: str, user=Depends(principal)):
        return service.history(user, anchor)

    @app.get(ENDPOINT + '/options')
    def options(anchor: str, user=Depends(principal)):
        return service.options(user, anchor)

    @app.post(ENDPOINT + '/{source_id}/apply')
    def apply(source_id: str, body: ApplySource, user=Depends(principal)):
        return service.apply(user, source_id, body)

    return service
