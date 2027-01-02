"""Actual supplier invoices, three-way matching and origin-preserving local debt.

No tax verification, external posting or bank settlement is inferred here.
Every effective fact uses an independently approved source and physical original.
"""
from decimal import Decimal

from fastapi import Depends

from hive.enterprise.procurement import POSTINGS, exact_sum, number, rendered
from hive.enterprise.procurement_allocation_effects import RECEIPT_BINDINGS, AllocationEffects
from hive.enterprise.procurement_batch_receipts import ProcurementBatchReceiptService
from hive.enterprise.procurement_finance_contract import (
    BUYERS, SUPPLIER_PROFILES, INVOICES, INVOICE_IDENTITIES, INVOICE_CANDIDATES,
    MATCH_BATCHES, INVOICE_MATCHES, MATCH_REVERSALS, ECONOMIC_LINES, CAPACITIES,
    CAPACITY_HEADS, CAPACITY_USES, LEGACY_LINKS, COVERAGE_TRANSFERS, PAYABLES,
    PAYABLE_ADJUSTMENTS, PREFIX,
    COVERAGES, COVERAGE_RELEASES, COVERAGE_RESTORES, ADVANCES, PAYMENT_EVENTS,
)
from hive.enterprise.procurement_invoice_capacity import InvoiceCapacity, COMPONENTS
from hive.enterprise.read_scope import scope_reads
from hive.enterprise.procurement_invoice_models import (
    CreateInvoice, ApplyCommand, CreateInvoiceMatch, ApplyInvoiceMatch, CreateLegacyLink,
    ChangeCapacity, CorrectInvoiceMatch,
)
from hive.enterprise.procurement_settlement_base import SettlementBase
from hive.enterprise.records import RECORDS, lock_key, stable_id
from hive.enterprise.revenue_base import ReadProjection
from hive.store import AccessError, ConflictError, NotFoundError

BOUNDARY = '真实原件、人工复核与本地票货账核对；不代表税务验真、银行支付或财务系统最终入账。'


class ProcurementInvoiceService:
    def __init__(self, store, materials=None):
        self.store = store
        self.base = SettlementBase(store, materials)
        self.materials = self.base.materials
        self.capacity = InvoiceCapacity(self.base)
        self.allocations = AllocationEffects(store, self.materials)
        self.receipts = ProcurementBatchReceiptService(store, self.materials)

    def _party(self, c, user, buyer_id, supplier_profile_id):
        refs = [(BUYERS, buyer_id), (SUPPLIER_PROFILES, supplier_profile_id)]
        self.base.context(c, user, fact_refs=refs)
        buyer = self.base.raw(c, user, BUYERS, buyer_id)
        profile = self.base.raw(c, user, SUPPLIER_PROFILES, supplier_profile_id)
        if not buyer.get('legal_identity') or not profile.get('legal_identity') or not profile.get('supplier_id'):
            raise ConflictError('须有真实批准的买卖方财务法定身份。')
        if profile.get('buyer_id') not in (None, buyer_id):
            raise ConflictError('供应商财务档案不适用于本买方主体。')
        return buyer, profile

    def _create(self, c, user, action, body, kind, anchor, data, refs, origins=(), records=()):
        fingerprint = stable_id(body.model_dump())
        command_id, existing = self.base.command(c, user, action, body.idempotency_key)
        replay = self.base.replay(c, user, existing, fingerprint)
        if replay:
            return replay
        ids = self.base.context(c, user, record_ids={anchor['id'], *records}, fact_refs=refs, origin_ids=origins)
        self.base.lock(c, user, ids, {anchor['id'], *origins}, origins)
        source = self.base.make_source(c, user, kind, anchor, data, body.reason, command_id,
            record_ids={anchor['id'], *records}, fact_refs=refs, extra_values=body.extra_values, fingerprint=fingerprint)
        self.base.save_command(c, user, command_id, fingerprint, action, source, RECORDS, source['id'],
            record_ids={anchor['id'], *records}, fact_refs=refs, origin_ids=origins,
            anchor_ids=[anchor['id'], *[identifier for _, identifier in self.base.refs(refs)]], generated=True)
        return {'record': self.base.present(c, user, source), 'result': self.base.present(c, user, source), 'replayed': False}

    def _saved(self, c, user, command_id, fingerprint, action, source, kind, result, refs=(), origins=(), anchors=()):
        self.base.save_command(c, user, command_id, fingerprint, action, source, kind, result['id'],
            fact_refs=refs, origin_ids=origins, anchor_ids=anchors)
        return {'record': self.base.present(c, user, source), 'result': self.base.view(result), 'result_kind': kind,
                'anchor': {'kind': 'record', 'id': source['id'], 'record_id': source['id']}, 'replayed': False}

    def create_invoice(self, user, request):
        body = request if isinstance(request, CreateInvoice) else CreateInvoice.model_validate(request)
        with self.store._transaction() as c:
            user = self.base.admit(c, user)
            command_id, existing = self.base.command(c, user, 'invoice_create', body.idempotency_key)
            replay = self.base.replay(c, user, existing, stable_id(body.model_dump()))
            if replay: return replay
            anchor = self.base.record(ReadProjection(c), user, body.anchor_id)
            buyer, profile = self._party(c, user, body.buyer_id, body.supplier_profile_id)
            refs = [(BUYERS, buyer['id']), (SUPPLIER_PROFILES, profile['id'])]
            if body.original_invoice_id:
                original = self.invoice(c, user, body.original_invoice_id)
                if original['direction'] != 'blue' or any(original[k] != getattr(body, k) for k in ['buyer_id', 'supplier_profile_id', 'currency']):
                    raise ConflictError('红字须指向同买卖方及币种的真实蓝字登记。')
                refs.append((INVOICES, original['id']))
            for line in body.lines:
                for name in ['net_amount', 'tax_amount', 'gross_amount']:
                    number(getattr(line, name), '票面金额', currency=body.currency)
            data = body.model_dump(exclude={'idempotency_key', 'extra_values'})
            data.update(buyer_identity=buyer['legal_identity'], seller_identity=profile['legal_identity'],
                        supplier_id=profile['supplier_id'], evidence_class='manual_review', external_tax_status='not_connected')
            return self._create(c, user, 'invoice_create', body, 'purchase_invoice_source', anchor, data, refs)

    def register_invoice(self, user, source_id, request):
        body = request if isinstance(request, ApplyCommand) else ApplyCommand.model_validate(request)
        fingerprint = stable_id(source_id, body.model_dump())
        with self.store._transaction() as c:
            user = self.base.admit(c, user)
            command_id, existing = self.base.command(c, user, 'invoice_register', body.idempotency_key)
            replay = self.base.replay(c, user, existing, fingerprint)
            if replay: return replay
            source = self.base.record(ReadProjection(c), user, source_id)
            ids = self.base.context(c, user, record_ids=[source_id])
            records = self.base.lock(c, user, ids, {source_id})
            source = records[source_id]
            self.base.version(source, body.version)
            data = self.base.approved(c, user, source, 'purchase_invoice_source')
            material = self.base.material(c, user, source, body.material_id)
            buyer, profile = self._party(c, user, data['buyer_id'], data['supplier_profile_id'])
            if buyer['legal_identity'] != data['buyer_identity'] or profile['legal_identity'] != data['seller_identity']:
                raise ConflictError('买卖方身份已变化，须重新核对发票。')
            identity = stable_id(user.tenant_id, 'invoice-official-identity', data['buyer_identity'],
                                 data['seller_identity'], data['identity_scheme'], data['official_identity'].strip())
            lock_key(self.store, c, identity)
            heads = self.base.rows(c, user, INVOICE_IDENTITIES, 'identity_key', identity)
            if self.base.rows(c, user, INVOICES, 'source_id', source_id):
                raise ConflictError('来源已登记，请恢复原命令。')
            refs = [(BUYERS, buyer['id']), (SUPPLIER_PROFILES, profile['id'])]
            if heads:
                original = self.base.raw(c, user, INVOICES, heads[0]['invoice_id'])
                self.base.context(c, user, fact_refs=[(INVOICES, original['id'])])
                candidate = self.base.fact(c, user, INVOICE_CANDIDATES, stable_id(user.tenant_id, 'invoice-duplicate', source_id), source,
                    {'identity_key': identity, 'original_invoice_id': original['id'], 'status': 'duplicate_candidate',
                     'reason': '正式身份已占位，保留独立原件核对，不再登记发票或确认债务。'},
                    fact_refs=[*refs, (INVOICES, original['id'])], active=False)
                return {**self._saved(c, user, command_id, fingerprint, 'invoice_register', source,
                    INVOICE_CANDIDATES, candidate, refs=refs, anchors=[data['anchor_id']]), 'candidate': self.base.view(candidate)}
            identifier = stable_id(user.tenant_id, 'purchase-invoice', source_id)
            lines = [{**line, 'id': stable_id(identifier, line['key'])} for line in data['lines']]
            invoice = self.base.fact(c, user, INVOICES, identifier, source, {**data, 'lines': lines,
                'identity_key': identity, 'material_id': material['id'], 'material_sha256': material['sha256'],
                'material_bytes': material['bytes'], 'status': 'registered_local',
                'gross_amount': rendered(exact_sum(Decimal(line['gross_amount']) for line in lines))}, fact_refs=refs, active=False)
            self.base.fact(c, user, INVOICE_IDENTITIES, identity, source,
                {'identity_key': identity, 'invoice_id': identifier}, fact_refs=[(INVOICES, identifier)], active=False)
            return {**self._saved(c, user, command_id, fingerprint, 'invoice_register', source, INVOICES, invoice,
                                 refs=refs, anchors=[data['anchor_id'], identifier]), 'invoice': self.base.view(invoice)}

    def invoice(self, c, user, identifier):
        self.base.context(c, user, fact_refs=[(INVOICES, identifier)])
        row = self.base.raw(c, user, INVOICES, identifier)
        source = self.base.record(ReadProjection(c), user, row['source_id'])
        self.base.approved(c, user, source, 'purchase_invoice_source')
        material = self.base.material(c, user, source, row['material_id'])
        if any(material[key] != row['material_' + key] for key in ['sha256', 'bytes']):
            raise ConflictError('发票固定原件已不一致。')
        return row

    def _match_net(self, c, user, match):
        corrections = self.base.rows(c, user, MATCH_REVERSALS, 'match_id', match['id'])
        self.base.context(c, user, fact_refs=[(MATCH_REVERSALS, row['id']) for row in corrections])
        result = {key: exact_sum([Decimal(match.get(key) or '0'), *[Decimal(row.get(key) or '0').copy_negate() for row in corrections]])
                  for key in ['quantity', 'net_amount', 'tax_amount', 'gross_amount']}
        if any(amount < 0 for amount in result.values()):
            raise ConflictError('发票匹配更正超出原实际片段。')
        return result

    def invoice_state(self, c, user, invoice):
        matches = self.base.rows(c, user, INVOICE_MATCHES, 'invoice_id', invoice['id'])
        corrections = self.base.rows(c, user, MATCH_REVERSALS, 'red_invoice_id', invoice['id']) if invoice['direction'] == 'red' else []
        match_corrections = {row['id']: self.base.rows(c, user, MATCH_REVERSALS, 'match_id', row['id']) for row in matches}
        self.base.context(c, user, fact_refs=[(INVOICE_MATCHES, row['id']) for row in matches]
                          + [(MATCH_REVERSALS, row['id']) for row in corrections]
                          + [(MATCH_REVERSALS, row['id']) for rows in match_corrections.values() for row in rows])
        net_matches = {row['id']: self._match_net(c, user, row) for row in matches}
        result = []
        for line in invoice['lines']:
            line_matches = [row for row in matches if row['invoice_line_id'] == line['id']]
            used = {key: exact_sum(net_matches[row['id']][key] for row in line_matches)
                    for key in ['quantity', 'net_amount', 'tax_amount', 'gross_amount']}
            if corrections:
                for key in ['quantity', 'net_amount', 'tax_amount', 'gross_amount']:
                    used[key] = exact_sum(Decimal(row.get(key) or '0') for row in corrections if row['red_invoice_line_id'] == line['id'])
            # A formal credit reduces the original blue face permanently. An
            # error release only reduces active matches against that net face.
            credited = {key: exact_sum(Decimal(row[key]) for match in line_matches
                for row in match_corrections[match['id']] if row['mode'] == 'credit') for key in used}
            effective = {key: exact_sum([Decimal(line.get(key) or '0'), credited[key].copy_negate()]) for key in used}
            remaining = {key: exact_sum([effective[key], used[key].copy_negate()]) for key in used}
            if any(v < 0 for v in [*effective.values(), *remaining.values()]):
                raise ConflictError('发票片段累计超出票面原值。')
            result.append({**line, 'used': {k: rendered(v) for k, v in used.items()},
                           'credited': {k: rendered(v) for k, v in credited.items()},
                           'effective_face': {k: rendered(v) for k, v in effective.items()},
                           'remaining': {k: rendered(v) for k, v in remaining.items()}})
        return {**self.base.view(invoice), 'lines': result, 'epoch': len(matches) + len(corrections) + sum(
            len(rows) for rows in match_corrections.values())}

    def _receipt(self, c, user, reference, order):
        data = reference.model_dump() if hasattr(reference, 'model_dump') else reference
        posting = self.base.raw(c, user, POSTINGS, data['posting_id'])
        refs = [(POSTINGS, posting['id'])]
        if posting['purchase_id'] != order['scope']['purchase_id']:
            raise ConflictError('原验收登记不属于订单行原需求。')
        if order['order_kind'] == 'allocated':
            if not data.get('binding_id') or data.get('legacy_link_id'):
                raise ConflictError('份额验收须引用真实绑定，不能用旧履约伪装。')
            binding = self.base.raw(c, user, RECEIPT_BINDINGS, data['binding_id'])
            if (binding['posting_id'] != posting['id'] or binding['order_id'] != order['order_id']
                    or binding['allocation_id'] != order['scope']['allocation_id']):
                raise ConflictError('原验收绑定不属于所选稳定订单行。')
            self.receipts.check_binding(c, user, binding)
            refs.append((RECEIPT_BINDINGS, binding['id']))
        else:
            if not data.get('legacy_link_id') or data.get('binding_id'):
                raise ConflictError('旧L未绑定验收须先有明确批准历史订单关联。')
            link = self.base.raw(c, user, LEGACY_LINKS, data['legacy_link_id'])
            if any(link[key] != value for key, value in [('posting_id', posting['id']), ('order_id', order['order_id']), ('issue_id', order['issue_id'])]):
                raise ConflictError('旧验收批准关联不是本次历史订单依据。')
            refs.append((LEGACY_LINKS, link['id']))
        receipt = self.base.record(ReadProjection(c), user, posting['receipt_id'])
        if order['order_kind'] == 'allocated' or receipt.get('material_ids'):
            self.receipts.verify_receipt_materials(c, user, receipt)
        self.base.sourcing.operations._source(c, user, receipt['id'], 'purchase_receipt')
        if Decimal(str(receipt['values']['accepted_quantity'])) != Decimal(posting['accepted_quantity']):
            raise ConflictError('原验收与实际登记数量不一致。')
        returned = self.base.sourcing.effects.returned_quantity(c, user, posting['purchase_id'], posting['id'])
        net = exact_sum([Decimal(posting['accepted_quantity']), returned.copy_negate()])
        return posting, net, refs

    def _posting_used(self, c, user, posting_id):
        used = []
        for match in self.base.rows(c, user, INVOICE_MATCHES, 'receipt_posting_id', posting_id):
            transferred = exact_sum(Decimal(row['net_quantity']) for row in self._net_transfers(c, user, match['id']))
            used.extend([self._match_net(c, user, match)['quantity'], transferred.copy_negate()])
        match_ids = {row['match_id'] for row in self.base.rows(c, user, COVERAGE_TRANSFERS, 'replacement_posting_id', posting_id)}
        used.extend(Decimal(row['net_quantity']) for identifier in match_ids for row in self._net_transfers(c, user, identifier)
                    if row['replacement_posting_id'] == posting_id)
        return exact_sum(used)

    def _net_transfers(self, c, user, match_id):
        rows = self.base.rows(c, user, COVERAGE_TRANSFERS, 'match_id', match_id)
        self.base.context(c, user, fact_refs=[(COVERAGE_TRANSFERS, row['id']) for row in rows])
        transfers = [row for row in rows if row.get('action', 'transfer') == 'transfer']
        releases = [row for row in rows if row.get('action') == 'release']
        identifiers = {row['id'] for row in transfers}
        if any(row['transfer_id'] not in identifiers for row in releases):
            raise ConflictError('履约覆盖释放缺少原真实迁移。')
        result = []
        for row in transfers:
            remaining = exact_sum([Decimal(row['quantity']), *[Decimal(item['quantity']).copy_negate()
                for item in releases if item['transfer_id'] == row['id']]])
            if remaining < 0: raise ConflictError('履约覆盖释放超过原迁移数量。')
            result.append({**row, 'net_quantity': rendered(remaining)})
        return result

    def _floor(self):
        from hive.enterprise.procurement_financial_floor import FinancialFloor
        return FinancialFloor(self.base)

    def _validate_match(self, c, user, body, batch_id, enforce_versions=True):
        invoice = self.invoice(c, user, body.invoice_id)
        if invoice['direction'] != 'blue':
            raise ConflictError('红字登记从正式贷项更正入口使用，不新增蓝字债务。')
        state = self.invoice_state(c, user, invoice)
        if state['epoch'] != body.expected_invoice_epoch:
            raise ConflictError('发票核对片段已变化，请重新预览。')
        profile = self.base.raw(c, user, SUPPLIER_PROFILES, invoice['supplier_profile_id'])
        invoice_lines = {row['id']: row for row in state['lines']}
        lines, refs, records, additions, invoice_totals, posting_totals = [], [(INVOICES, invoice['id'])], {invoice['source_id']}, [], {}, {}
        legacy_component_uses = {}
        legacy_quantity_uses = {}
        for selected in body.lines:
            for amount_key in ['net_amount', 'tax_amount', 'gross_amount']:
                number(getattr(selected, amount_key), '匹配金额', currency=invoice['currency'])
            if selected.invoice_line_id not in invoice_lines:
                raise ConflictError('匹配行不属于真实原票。')
            original = invoice_lines[selected.invoice_line_id]
            order = self.capacity.order_basis(c, user, selected.order_ref)
            if order['supplier_id'] != profile['supplier_id'] or order['currency'] != invoice['currency']:
                raise ConflictError('发票供应商或币种与真实订单不一致。')
            if original['kind'] == 'goods' and (selected.quantity is None or Decimal(selected.quantity) <= 0
                    or selected.unit != original['unit'] or selected.unit != order['unit']):
                raise ConflictError('实物匹配数量与原票/订单单位须明确一致。')
            if original['kind'] == 'charge' and (selected.quantity is not None or selected.unit):
                raise ConflictError('费用行不能伪造实物数量。')
            posting, net, receipt_refs = self._receipt(c, user, selected.receipt_ref, order)
            if selected.due_basis.type == 'invoice_date' and selected.due_basis.date != invoice['invoice_date']:
                raise ConflictError('发票起算日须为原票日期。')
            if selected.due_basis.type == 'receipt_date' and selected.due_basis.date != posting['received_date']:
                raise ConflictError('验收起算日须为真实验收日期。')
            components = {key: rendered(exact_sum(Decimal(component.amount) for component in selected.component_allocations
                                                 if component.order_component == key)) for key in COMPONENTS}
            if selected.receipt_ref.legacy_link_id:
                link = self.base.raw(c, user, LEGACY_LINKS, selected.receipt_ref.legacy_link_id)
                amounts = legacy_component_uses.setdefault(link['id'], {key: [] for key in COMPONENTS})
                previous_matches = [row for row in self.base.rows(c, user, INVOICE_MATCHES)
                    if row['receipt_ref'].get('legacy_link_id') == link['id']]
                legacy_quantity_uses.setdefault(link['id'], []).append(Decimal(selected.quantity or '0'))
                if exact_sum([*[self._match_net(c, user, row)['quantity'] for row in previous_matches], *legacy_quantity_uses[link['id']]]) > Decimal(link['quantity']):
                    raise ConflictError('匹配数量超过该明确批准的旧验收关联份额。')
                for component in COMPONENTS:
                    amounts[component].append(Decimal(components[component]))
                    previous = exact_sum(Decimal(use['components'].get(component, '0')).copy_negate() if use.get('direction') == 'release' else Decimal(use['components'].get(component, '0'))
                        for old in previous_matches for use in self.base.rows(c, user, CAPACITY_USES, 'match_id', old['id']))
                    if exact_sum([previous, *amounts[component]]) > Decimal(link[component + '_amount']):
                        raise ConflictError('匹配金额超过明确批准的旧验收关联组成，不能借整单其他金额。')
            addition = {'economic_line_id': order['economic_line_id'], 'quantity': selected.quantity or '0',
                        'components': components, 'direction': 'consume'}
            before = self.capacity.state(c, user, order)
            if before['epoch'] != selected.expected_capacity_epoch:
                raise ConflictError('订单累计授权版本已变化。')
            additions.append(addition)
            self.capacity.state(c, user, order, additions)
            bucket = invoice_totals.setdefault(selected.invoice_line_id, {key: [] for key in ['quantity', 'net_amount', 'tax_amount', 'gross_amount']})
            for key in bucket:
                bucket[key].append(Decimal(getattr(selected, key) or '0'))
                if exact_sum(bucket[key]) > Decimal(original['remaining'][key]):
                    raise ConflictError('本次分片合计超出发票行未匹配数量或金额。')
            posting_totals.setdefault(posting['id'], []).append(Decimal(selected.quantity or '0'))
            if exact_sum([self._posting_used(c, user, posting['id']), *posting_totals[posting['id']]]) > net:
                raise ConflictError('同一原合格量不能被多票或多行重复覆盖。')
            match_id = stable_id(batch_id, selected.key)
            payable_id = stable_id(user.tenant_id, 'invoice-payable-fragment', match_id)
            lines.append({**selected.model_dump(), **order['scope'], 'id': match_id, 'payable_id': payable_id,
                'invoice_id': invoice['id'], 'buyer_id': invoice['buyer_id'], 'supplier_profile_id': invoice['supplier_profile_id'],
                'supplier_id': profile['supplier_id'], 'economic_line_id': order['economic_line_id'],
                'receipt_posting_id': posting['id'], 'purchase_receipt_id': posting['receipt_id'],
                'binding_id': selected.receipt_ref.binding_id, 'capacity_use': addition, 'order_basis': order,
                'components': [{'id': 'net', 'kind': 'net', 'amount': selected.net_amount},
                               {'id': 'tax', 'kind': 'tax', 'amount': selected.tax_amount}], 'amount': selected.gross_amount})
            refs.extend([*order['fact_refs'], *receipt_refs]); records.update(order['record_ids']); records.add(posting['receipt_id'])
        origins = sorted({row['purchase_id'] for row in lines})
        if set(origins) != set(body.origin_versions):
            raise ConflictError('须准确核对本次实际原需求版本，不附无关原需求写权限。')
        for identifier in origins:
            purchase = self.base.record(ReadProjection(c), user, identifier, write=True)
            if enforce_versions:
                self.base.version(purchase, body.origin_versions[identifier])
        grant_map = {row['key']: row['payable_id'] for row in lines}
        grants = [{**grant.model_dump(exclude={'payable_key'}), 'payable_id': grant_map[grant.payable_key]} for grant in body.coverage_grants]
        advance_deltas, advance_transfers = [], []
        for item in body.advance_transfers:
            advance = self.base.raw(c, user, ADVANCES, item.advance_id)
            payable = next(row for row in lines if row['key'] == item.payable_key)
            if (advance['purchase_id'] != payable['purchase_id'] or advance.get('allocation_id') != payable.get('allocation_id')
                    or advance['currency'] != payable['currency'] or advance['buyer_id'] != payable['buyer_id']
                    or advance['supplier_profile_id'] != payable['supplier_profile_id']):
                raise ConflictError('预付款核转须保留原主体、供应商、资金份额及币种。')
            if Decimal(item.amount) <= 0: raise ConflictError('预付核转金额须为正。')
            refs.append((ADVANCES, advance['id']))
            if item.payment_event_id: refs.append((PAYMENT_EVENTS, item.payment_event_id))
            advance_deltas.append({'advance_id': advance['id'], 'purchase_id': advance['purchase_id'],
                'allocation_id': advance.get('allocation_id'), 'amount': rendered(Decimal(item.amount).copy_negate())})
            advance_transfers.append({**item.model_dump(exclude={'payable_key'}), 'payable_id': payable['payable_id']})
        from hive.enterprise.project_cost import COSTS
        refs.extend((COSTS, grant['cost_entry_id']) for grant in grants)
        self.base.context(c, user, record_ids=records, fact_refs=refs, origin_ids=origins)
        floor = self._floor().evaluate(c, user, origins,
            extra_debts=[{**row, 'id': row['payable_id']} for row in lines], coverage_grants=grants,
            advance_deltas=advance_deltas)
        return {'invoice': invoice, 'invoice_state': state, 'lines': lines, 'grants': grants,
                'advance_transfers': advance_transfers, 'origin_ids': origins,
                'record_ids': sorted(records), 'fact_refs': refs, 'floor': floor}

    def preview_match(self, user, request):
        body = request if isinstance(request, CreateInvoiceMatch) else CreateInvoiceMatch.model_validate(request)
        with self.store._read_snapshot() as c:
            user = self.base.admit(c, user)
            result = self._validate_match(c, user, body, stable_id(user.tenant_id, 'invoice-preview', body.idempotency_key))
            return {'valid': True, 'lines': result['lines'], 'financial_candidate': result['floor'],
                    'invoice': result['invoice_state'], 'boundary': BOUNDARY}

    def create_match(self, user, request):
        body = request if isinstance(request, CreateInvoiceMatch) else CreateInvoiceMatch.model_validate(request)
        with self.store._transaction() as c:
            user = self.base.admit(c, user)
            command_id, existing = self.base.command(c, user, 'invoice_match_create', body.idempotency_key)
            replay = self.base.replay(c, user, existing, stable_id(body.model_dump()))
            if replay: return replay
            checked = self._validate_match(c, user, body, stable_id(user.tenant_id, 'invoice-match-batch', command_id))
            anchor = self.base.record(ReadProjection(c), user, checked['invoice']['source_id'])
            return self._create(c, user, 'invoice_match_create', body, 'purchase_invoice_match_source', anchor,
                {'request': body.model_dump(exclude={'idempotency_key', 'extra_values'}), 'basis': checked},
                checked['fact_refs'], checked['origin_ids'], checked['record_ids'])

    def apply_match(self, user, source_id, request):
        body = request if isinstance(request, ApplyInvoiceMatch) else ApplyInvoiceMatch.model_validate(request)
        fingerprint = stable_id(source_id, body.model_dump())
        with self.store._transaction() as c:
            user = self.base.admit(c, user)
            command_id, existing = self.base.command(c, user, 'invoice_match_apply', body.idempotency_key)
            replay = self.base.replay(c, user, existing, fingerprint)
            if replay: return replay
            source = self.base.record(ReadProjection(c), user, source_id)
            data = self.base.approved(c, user, source, 'purchase_invoice_match_source')
            original = CreateInvoiceMatch.model_validate({**data['request'], 'idempotency_key': 'approved-source'})
            origins = data['basis']['origin_ids']
            ids = self.base.context(c, user, record_ids=[source_id], origin_ids=origins)
            records = self.base.lock(c, user, ids, {source_id, *origins}, origins)
            source = records[source_id]
            self.base.version(source, body.version)
            if set(body.origin_versions) != set(origins):
                raise ConflictError('须准确核对全部实际原需求版本。')
            for identifier, version in body.origin_versions.items(): self.base.version(records[identifier], version)
            self.base.material(c, user, source, body.material_id)
            if self.base.rows(c, user, MATCH_BATCHES, 'source_id', source_id):
                raise ConflictError('此匹配来源已应用，请恢复原请求。')
            # IDs are fixed by the generation command, not by a new apply key.
            first = data['basis']['lines'][0]
            batch_id = stable_id(user.tenant_id, 'invoice-match-batch-source', source_id)
            checked = self._validate_match(c, user, original, batch_id, enforce_versions=False)
            before = data['basis']
            # Match IDs differ only because creation and apply have distinct
            # command IDs; the complete economic and receipt bases must agree.
            strip = lambda rows: [{k: v for k, v in row.items() if k not in {'id', 'payable_id'}} for row in rows]
            if strip(checked['lines']) != strip(before['lines']):
                raise ConflictError('原票、订单授权、验收或原资金依据已变化，请重建匹配来源。')
            matches, payables = [], []
            for row in checked['lines']:
                basis = row['order_basis']; self.capacity.ensure_locked(c, user, source, basis)
                match = self.base.fact(c, user, INVOICE_MATCHES, row['id'], source,
                    {**{k: v for k, v in row.items() if k != 'id'}, 'batch_id': batch_id}, record_ids=checked['record_ids'], fact_refs=checked['fact_refs'], origin_ids=origins)
                match_ref = [(INVOICE_MATCHES, match['id'])]
                self.base.fact(c, user, CAPACITY_USES, stable_id(match['id'], 'capacity-use'), source,
                    {**row['capacity_use'], 'match_id': match['id']}, fact_refs=match_ref, origin_ids=origins)
                payable = self.base.fact(c, user, PAYABLES, row['payable_id'], source,
                    {key: row[key] for key in ['purchase_id', 'allocation_id', 'coverage_kind', 'currency', 'reservation_id', 'budget_id',
                      'project_id', 'baseline_id', 'receipt_posting_id', 'purchase_receipt_id', 'binding_id', 'invoice_id',
                      'buyer_id', 'supplier_profile_id', 'supplier_id', 'amount', 'components', 'due_basis']}
                    | {'match_id': match['id'], 'status': 'recognized_local'}, fact_refs=match_ref, origin_ids=[row['purchase_id']])
                matches.append(match); payables.append(payable)
            if checked['advance_transfers']:
                from hive.enterprise.procurement_payables import ProcurementPayableService
                payments = ProcurementPayableService(self.store, self.materials)
                for transfer in checked['advance_transfers']:
                    payments.transfer_advance_locked(c, user, source, transfer['advance_id'], transfer['payable_id'],
                        transfer['amount'], payment_event_id=transfer['payment_event_id'], defer_floor=True)
            self._floor().commit_coverages_locked(c, user, source, checked['grants'])
            self._floor().evaluate(c, user, origins)
            batch = self.base.fact(c, user, MATCH_BATCHES, batch_id, source,
                {'invoice_id': checked['invoice']['id'], 'match_ids': [row['id'] for row in matches],
                 'payable_ids': [row['id'] for row in payables], 'status': 'recognized_local'},
                fact_refs=[(PAYABLES, row['id']) for row in payables], origin_ids=origins)
            return {**self._saved(c, user, command_id, fingerprint, 'invoice_match_apply', source, MATCH_BATCHES, batch,
                                 origins=origins, anchors=[checked['invoice']['id'], batch_id]),
                'match_batch': self.base.view(batch), 'matches': [self.base.view(row) for row in matches],
                'payables': [self.base.view(row) for row in payables]}

    def debt_state(self, c, user, payable_id):
        self.base.context(c, user, fact_refs=[(PAYABLES, payable_id)])
        payable = self.base.raw(c, user, PAYABLES, payable_id)
        corrections = self.base.rows(c, user, PAYABLE_ADJUSTMENTS, 'payable_id', payable_id)
        amounts = {component['id']: Decimal(component['amount']) for component in payable['components']}
        for row in corrections:
            component = row['debt_component_id']
            if component not in amounts or row['direction'] not in {'credit', 'debit'}:
                raise ConflictError('正式应付更正组件不属于原债务。')
            amount = Decimal(row['amount'])
            amounts[component] = exact_sum([amounts[component], amount.copy_negate() if row['direction'] == 'credit' else amount])
        if any(v < 0 for v in amounts.values()): raise ConflictError('正式贷项超过原债务组件。')
        return {**self.base.view(payable), 'debt_amount': rendered(exact_sum(amounts.values())),
            'components': [{**component, 'amount': rendered(amounts[component['id']])} for component in payable['components']],
            'epoch': len(corrections), 'origin_ids': [payable['purchase_id']],
            'funding_roots': {key: payable.get(key) for key in ['purchase_id', 'allocation_id', 'coverage_kind', 'currency',
                              'reservation_id', 'budget_id', 'project_id', 'baseline_id']},
            'record_ids': payable['record_ids'], 'fact_refs': [(PAYABLES, payable_id)]}

    def _legacy_basis(self, c, user, body):
        if body.order_ref.kind != 'legacy' or Decimal(body.quantity) <= 0:
            raise ConflictError('旧验收关联须使用真实L订单和正数量。')
        order = self.capacity.order_basis(c, user, body.order_ref)
        posting = self.base.raw(c, user, POSTINGS, body.posting_id)
        if posting['purchase_id'] != body.purchase_id or body.purchase_id != order['scope']['purchase_id']:
            raise ConflictError('历史订单和验收须属于同一原采购。')
        if self.base.rows(c, user, RECEIPT_BINDINGS, 'posting_id', posting['id']):
            raise ConflictError('已绑定M份额的验收不通过旧履约入口改归属。')
        self.base.sourcing.operations._source(c, user, posting['receipt_id'], 'purchase_receipt')
        net = exact_sum([Decimal(posting['accepted_quantity']),
            self.base.sourcing.effects.returned_quantity(c, user, body.purchase_id, posting['id']).copy_negate()])
        old = self.base.rows(c, user, LEGACY_LINKS, 'posting_id', posting['id'])
        if exact_sum([Decimal(body.quantity), *[Decimal(row['quantity']) for row in old]]) > net or body.unit != order['unit']:
            raise ConflictError('明确关联数量/单位超出原验收尚未关联的真实净合格依据。')
        for key in COMPONENTS:
            value = getattr(body, key + '_amount')
            number(value, '旧订单核对组成', currency=order['currency'])
            if Decimal(value) > Decimal(order['component_caps'][key]):
                raise ConflictError('旧订单核对金额不能超真实发行组成。')
        return {**body.model_dump(exclude={'extra_values', 'idempotency_key'}), 'order_id': order['order_id'],
            'issue_id': order['issue_id'], 'receipt_id': posting['receipt_id'], 'basis': order}

    def create_legacy_link(self, user, request):
        body = request if isinstance(request, CreateLegacyLink) else CreateLegacyLink.model_validate(request)
        with self.store._transaction() as c:
            user = self.base.admit(c, user)
            _, command = self.base.command(c, user, 'legacy_link_create', body.idempotency_key)
            replay = self.base.replay(c, user, command, stable_id(body.model_dump()))
            if replay: return replay
            basis = self._legacy_basis(c, user, body)
            purchase = self.base.record(ReadProjection(c), user, body.purchase_id)
            self.base.version(purchase, body.purchase_version)
            return self._create(c, user, 'legacy_link_create', body, 'purchase_legacy_receipt_link', purchase,
                basis, [*basis['basis']['fact_refs'], (POSTINGS, body.posting_id)],
                origins=[body.purchase_id], records=[basis['receipt_id']])

    def apply_legacy_link(self, user, source_id, request):
        body = request if isinstance(request, ApplyCommand) else ApplyCommand.model_validate(request)
        fingerprint = stable_id(source_id, body.model_dump())
        with self.store._transaction() as c:
            user = self.base.admit(c, user)
            command_id, command = self.base.command(c, user, 'legacy_link_apply', body.idempotency_key)
            replay = self.base.replay(c, user, command, fingerprint)
            if replay: return replay
            source = self.base.record(ReadProjection(c), user, source_id)
            data = self.base.approved(c, user, source, 'purchase_legacy_receipt_link')
            ids = self.base.context(c, user, record_ids=[source_id], origin_ids=[data['purchase_id']])
            records = self.base.lock(c, user, ids, {source_id, data['purchase_id']}, [data['purchase_id']])
            source = records[source_id]; self.base.version(source, body.version)
            self.base.material(c, user, source, body.material_id)
            request_values = {k: v for k, v in data.items() if k not in {'basis', 'order_id', 'issue_id', 'receipt_id'}}
            original = CreateLegacyLink.model_validate({**request_values, 'idempotency_key': 'approved-source'})
            self._legacy_basis(c, user, original)
            result = self.base.fact(c, user, LEGACY_LINKS, stable_id(user.tenant_id, 'legacy-receipt-link', source_id), source,
                data, record_ids=ids, fact_refs=[(POSTINGS, data['posting_id']), *data['basis']['fact_refs']],
                origin_ids=[data['purchase_id']])
            return {**self._saved(c, user, command_id, fingerprint, 'legacy_link_apply', source, LEGACY_LINKS, result,
                origins=[data['purchase_id']], anchors=[data['posting_id'], result['id']]), 'link': self.base.view(result)}

    def create_capacity(self, user, request):
        body = request if isinstance(request, ChangeCapacity) else ChangeCapacity.model_validate(request)
        with self.store._transaction() as c:
            user = self.base.admit(c, user)
            _, command = self.base.command(c, user, 'capacity_create', body.idempotency_key)
            replay = self.base.replay(c, user, command, stable_id(body.model_dump()))
            if replay: return replay
            basis = self.capacity.order_basis(c, user, body.order_ref)
            state = self.capacity.state(c, user, basis)
            if state['epoch'] != body.expected_epoch: raise ConflictError('当前累计开票容量已变化。')
            purchase = self.base.record(ReadProjection(c), user, basis['scope']['purchase_id'])
            return self._create(c, user, 'capacity_create', body, 'order_invoice_capacity_change_source', purchase,
                {'request': body.model_dump(exclude={'idempotency_key', 'extra_values'}), 'basis': basis},
                basis['fact_refs'], [purchase['id']], basis['record_ids'])

    def apply_capacity(self, user, source_id, request):
        body = request if isinstance(request, ApplyCommand) else ApplyCommand.model_validate(request)
        fingerprint = stable_id(source_id, body.model_dump())
        with self.store._transaction() as c:
            user = self.base.admit(c, user)
            command_id, command = self.base.command(c, user, 'capacity_apply', body.idempotency_key)
            replay = self.base.replay(c, user, command, fingerprint)
            if replay: return replay
            source = self.base.record(ReadProjection(c), user, source_id)
            data = self.base.approved(c, user, source, 'order_invoice_capacity_change_source')
            origin = data['basis']['scope']['purchase_id']
            ids = self.base.context(c, user, record_ids=[source_id], origin_ids=[origin])
            records = self.base.lock(c, user, ids, {source_id, origin}, [origin])
            source = records[source_id]; self.base.version(source, body.version)
            self.base.material(c, user, source, body.material_id)
            original = ChangeCapacity.model_validate({**data['request'], 'idempotency_key': 'approved-source'})
            result = self.capacity.change_locked(c, user, source, original)
            return {**self._saved(c, user, command_id, fingerprint, 'capacity_apply', source, CAPACITIES, result,
                origins=[origin], anchors=[data['basis']['economic_line_id'], result['id']]), 'capacity': self.base.view(result)}

    def _correction_capacity_components(self, c, user, match, body):
        uses = self.base.rows(c, user, CAPACITY_USES, 'match_id', match['id'])
        refs = [(CAPACITY_USES, row['id']) for row in uses]
        self.base.context(c, user, fact_refs=refs)
        if not uses or any(row['economic_line_id'] != match['economic_line_id']
                or row['direction'] not in ('consume', 'release') for row in uses):
            raise ConflictError('匹配缺少一致的实际容量占用依据。')
        original = {key: exact_sum(Decimal(part['amount']) for part in match['component_allocations']
                                  if part['order_component'] == key) for key in COMPONENTS}
        consumed = {key: exact_sum(Decimal(row['components'][key]) for row in uses if row['direction'] == 'consume')
                    for key in COMPONENTS}
        consumed_quantity = exact_sum(Decimal(row['quantity']) for row in uses if row['direction'] == 'consume')
        if consumed != original or consumed_quantity != Decimal(match['quantity']):
            raise ConflictError('匹配容量原始占用与固定匹配组件不一致。')
        remaining = {key: exact_sum([original[key], *[Decimal(row['components'][key]).copy_negate()
                     for row in uses if row['direction'] == 'release']]) for key in COMPONENTS}
        quantity_remaining = exact_sum([consumed_quantity, *[Decimal(row['quantity']).copy_negate()
            for row in uses if row['direction'] == 'release']])
        if any(value < 0 for value in [quantity_remaining, *remaining.values()]) or Decimal(body.quantity) > quantity_remaining:
            raise ConflictError('匹配容量释放已超过原始实际占用。')
        components = remaining
        if body.mode == 'credit':
            # Exact invoice-to-order mappings are required; never pro-rate a
            # partial credit or release capacity already released by a credit.
            for component in ['net', 'tax']:
                mappings = {part['order_component'] for part in match['component_allocations']
                    if part['invoice_component'] == component and Decimal(part['amount'])}
                if len(mappings) != 1 and Decimal(getattr(body, component + '_amount')):
                    raise ConflictError('部分贷项跨多个订单组件时需提供明确拆分依据，不能按比例下分。')
            components = {key: exact_sum(Decimal(getattr(body, component + '_amount'))
                for component in ['net', 'tax'] if any(part['invoice_component'] == component
                    and part['order_component'] == key and Decimal(part['amount'])
                    for part in match['component_allocations'])) for key in COMPONENTS}
        if any(components[key] > remaining[key] for key in COMPONENTS):
            raise ConflictError('本次容量组件释放超过该匹配真实剩余占用。')
        return {key: rendered(value) for key, value in components.items()}, refs

    def _correction_basis(self, c, user, body):
        self.base.context(c, user, fact_refs=[(INVOICE_MATCHES, body.match_id)])
        match = self.base.raw(c, user, INVOICE_MATCHES, body.match_id)
        corrections = self.base.rows(c, user, MATCH_REVERSALS, 'match_id', match['id'])
        transfer_events = self.base.rows(c, user, COVERAGE_TRANSFERS, 'match_id', match['id'])
        transfers = self._net_transfers(c, user, match['id'])
        if body.expected_epoch != len(corrections) + len(transfer_events): raise ConflictError('匹配更正版本已变化。')
        remaining = self._match_net(c, user, match)
        release_quantities = {}
        for item in body.transfer_releases:
            release_quantities.setdefault(item.transfer_id, []).append(Decimal(item.quantity))
        for identifier, quantities in release_quantities.items():
            original_transfer = next((row for row in transfers if row['id'] == identifier), None)
            if original_transfer is None or exact_sum(quantities) > Decimal(original_transfer['net_quantity']):
                raise ConflictError('履约覆盖解除须引用该片段实际迁移及其剩余数量。')
        transfer_after = exact_sum([*[Decimal(row['net_quantity']) for row in transfers],
                                   *[Decimal(item.quantity).copy_negate() for item in body.transfer_releases]])
        if Decimal(body.quantity) > exact_sum([remaining['quantity'], transfer_after.copy_negate()]) and body.mode != 'transfer':
            raise ConflictError('已迁到补货的实物覆盖须先明确处置，不能从原退回登记再次解除。')
        for key in ['quantity', 'net_amount', 'tax_amount']:
            if Decimal(getattr(body, key)) > remaining[key]: raise ConflictError('更正超出该实际匹配片段。')
        refs = [(INVOICE_MATCHES, match['id']), (PAYABLES, match['payable_id'])]
        refs.extend((COVERAGE_TRANSFERS, item.transfer_id) for item in body.transfer_releases)
        for item in body.coverage_releases:
            edge = self.base.raw(c, user, COVERAGES, item.coverage_id)
            if edge['payable_id'] != match['payable_id']:
                raise ConflictError('经济覆盖释放不属于本匹配债务。')
            refs.append((COVERAGES, edge['id']))
        red = None
        if body.mode == 'credit':
            red = self.invoice(c, user, body.red_invoice_id)
            if red['direction'] != 'red' or red['original_invoice_id'] != match['invoice_id']:
                raise ConflictError('正式贷项须是本蓝字票的真实红字来源。')
            red_line = next((r for r in self.invoice_state(c, user, red)['lines'] if r['id'] == body.red_invoice_line_id), None)
            if red_line is None: raise ConflictError('红字行不属于真实登记原票。')
            for key in ['quantity', 'net_amount', 'tax_amount']:
                if Decimal(getattr(body, key)) > Decimal(red_line['remaining'][key]): raise ConflictError('累计贷项超出红字票面余额。')
            refs.append((INVOICES, red['id']))
        if body.mode == 'release' and any(Decimal(getattr(body, key)) != remaining[key] for key in ['quantity', 'net_amount', 'tax_amount']):
            raise ConflictError('解除错误匹配须完整处置该片段的债务与数量。')
        if body.mode != 'transfer':
            _, capacity_refs = self._correction_capacity_components(c, user, match, body)
            refs.extend(capacity_refs)
        replacement = None
        if body.mode == 'transfer':
            if Decimal(body.quantity) <= 0: raise ConflictError('换货覆盖须明确正数量。')
            order = match['order_basis']
            replacement, net, new_refs = self._receipt(c, user, body.replacement_receipt, order)
            returned = self.base.sourcing.effects.returned_quantity(c, user, match['purchase_id'], match['receipt_posting_id'])
            if body.transfer_releases or body.coverage_releases:
                raise ConflictError('新增换货迁移不同时解除其他经济覆盖。')
            if (Decimal(body.quantity) > exact_sum([returned, exact_sum(Decimal(r['net_quantity']) for r in transfers).copy_negate()])
                    or exact_sum([self._posting_used(c, user, replacement['id']), Decimal(body.quantity)]) > net):
                raise ConflictError('覆盖迁移须有原实际退回和足额真实补货，不能重复迁移。')
            refs.extend(new_refs)
        return match, refs, replacement

    def _financial_credit_candidate(self, c, user, match, original, prefix):
        deltas = [{'payable_id': match['payable_id'], 'debt_component_id': component,
                   'direction': 'credit', 'amount': getattr(original, component + '_amount')}
                  for component in ['net', 'tax'] if Decimal(getattr(original, component + '_amount'))]
        changes = [{'action': 'release', 'id': stable_id(prefix, 'coverage-release', i),
                    'coverage_id': row.coverage_id, 'payable_id': match['payable_id'], 'amount': row.amount}
                   for i, row in enumerate(original.coverage_releases)]
        self._floor().evaluate(c, user, [match['purchase_id']], debt_deltas=deltas, coverage_changes=changes)
        return deltas, changes

    def create_correction(self, user, request):
        body = request if isinstance(request, CorrectInvoiceMatch) else CorrectInvoiceMatch.model_validate(request)
        with self.store._transaction() as c:
            user = self.base.admit(c, user)
            _, command = self.base.command(c, user, 'invoice_correction_create', body.idempotency_key)
            replay = self.base.replay(c, user, command, stable_id(body.model_dump()))
            if replay: return replay
            match, refs, replacement = self._correction_basis(c, user, body)
            if body.mode != 'transfer': self._financial_credit_candidate(c, user, match, body, stable_id(body.model_dump()))
            purchase = self.base.record(ReadProjection(c), user, match['purchase_id'])
            return self._create(c, user, 'invoice_correction_create', body, 'purchase_settlement_correction_source', purchase,
                {'type': 'invoice_match_correction', 'request': body.model_dump(exclude={'idempotency_key', 'extra_values'}),
                 'match_id': match['id'], 'purchase_id': match['purchase_id']}, refs, [purchase['id']])

    def apply_correction(self, user, source_id, request):
        body = request if isinstance(request, ApplyCommand) else ApplyCommand.model_validate(request)
        fingerprint = stable_id(source_id, body.model_dump())
        with self.store._transaction() as c:
            user = self.base.admit(c, user)
            command_id, command = self.base.command(c, user, 'invoice_correction_apply', body.idempotency_key)
            replay = self.base.replay(c, user, command, fingerprint)
            if replay: return replay
            source = self.base.record(ReadProjection(c), user, source_id)
            data = self.base.approved(c, user, source, 'purchase_settlement_correction_source')
            if data['type'] != 'invoice_match_correction': raise ConflictError('来源不是发票匹配更正。')
            origin = data['purchase_id']
            ids = self.base.context(c, user, record_ids=[source_id], origin_ids=[origin])
            records = self.base.lock(c, user, ids, {source_id, origin}, [origin])
            source = records[source_id]; self.base.version(source, body.version)
            self.base.material(c, user, source, body.material_id)
            original = CorrectInvoiceMatch.model_validate({**data['request'], 'idempotency_key': 'approved-source'})
            match, refs, replacement = self._correction_basis(c, user, original)
            if original.mode == 'transfer':
                result = self.base.fact(c, user, COVERAGE_TRANSFERS, stable_id(user.tenant_id, 'invoice-transfer', source_id), source,
                    {'match_id': match['id'], 'purchase_id': origin, 'quantity': original.quantity,
                     'replacement_posting_id': replacement['id'], 'replacement_receipt_id': replacement['receipt_id'],
                     'original_posting_id': match['receipt_posting_id'], 'payable_id': match['payable_id']},
                    record_ids=[replacement['receipt_id']], fact_refs=refs, origin_ids=[origin])
                kind = COVERAGE_TRANSFERS
            else:
                components, capacity_refs = self._correction_capacity_components(c, user, match, original)
                # A covered debt requires the shared coordinator to release the
                # exact economic edges atomically; no query-time min(C,D).
                _, coverage_changes = self._financial_credit_candidate(c, user, match, original, source_id)
                values = {'match_id': match['id'], 'payable_id': match['payable_id'], 'purchase_id': origin,
                    'quantity': original.quantity, 'net_amount': original.net_amount, 'tax_amount': original.tax_amount,
                    'gross_amount': rendered(exact_sum([Decimal(original.net_amount), Decimal(original.tax_amount)])),
                    'red_invoice_id': original.red_invoice_id, 'red_invoice_line_id': original.red_invoice_line_id,
                    'mode': original.mode}
                result = self.base.fact(c, user, MATCH_REVERSALS, stable_id(user.tenant_id, 'invoice-match-reversal', source_id), source,
                    values, fact_refs=refs, origin_ids=[origin])
                for component in ['net', 'tax']:
                    amount = getattr(original, component + '_amount')
                    if Decimal(amount):
                        self.base.fact(c, user, PAYABLE_ADJUSTMENTS, stable_id(result['id'], component), source,
                            {**values, 'debt_component_id': component, 'direction': 'credit', 'amount': amount},
                            fact_refs=[(MATCH_REVERSALS, result['id']), (PAYABLES, match['payable_id'])], origin_ids=[origin])
                self._floor().commit_coverage_changes_locked(c, user, source, coverage_changes,
                    cause_refs=[(MATCH_REVERSALS, result['id'])])
                for i, item in enumerate(original.transfer_releases):
                    transfer = next(row for row in self._net_transfers(c, user, match['id']) if row['id'] == item.transfer_id)
                    self.base.fact(c, user, COVERAGE_TRANSFERS, stable_id(source_id, 'transfer-release', i), source,
                        {'action': 'release', 'transfer_id': item.transfer_id, 'match_id': match['id'],
                         'purchase_id': origin, 'quantity': item.quantity, 'payable_id': match['payable_id'],
                         'replacement_posting_id': transfer['replacement_posting_id'],
                         'original_posting_id': match['receipt_posting_id']},
                        fact_refs=[(COVERAGE_TRANSFERS, item.transfer_id), (MATCH_REVERSALS, result['id'])], origin_ids=[origin])
                self.base.fact(c, user, CAPACITY_USES, stable_id(result['id'], 'capacity-release'), source,
                    {'economic_line_id': match['economic_line_id'], 'match_id': match['id'], 'direction': 'release',
                     'quantity': original.quantity, 'components': components},
                    fact_refs=[(MATCH_REVERSALS, result['id']), *capacity_refs], origin_ids=[origin])
                kind = MATCH_REVERSALS
                self._floor().evaluate(c, user, [origin])
            return {**self._saved(c, user, command_id, fingerprint, 'invoice_correction_apply', source, kind, result,
                origins=[origin], anchors=[match['id'], match['payable_id'], result['id']]), 'correction': self.base.view(result)}

    def summary(self, user, invoice_id):
        with self.store._read_snapshot() as c:
            user = self.base.admit(c, user)
            c = scope_reads(c)
            invoice = self.invoice(c, user, invoice_id)
            state = self.invoice_state(c, user, invoice)
            source = self.base.record(ReadProjection(c), user, invoice['source_id'])
            matches = self.base.rows(c, user, INVOICE_MATCHES, 'invoice_id', invoice_id)
            self.base.context(c, user, fact_refs=[(INVOICE_MATCHES, row['id']) for row in matches])
            return {'record': self.base.present(c, user, source), 'invoice': state,
                'anchor': {'kind': INVOICES, 'id': invoice_id, 'record_id': source['id']},
                'matches': [{**self.base.view(row),
                    'epoch': len(self.base.rows(c, user, MATCH_REVERSALS, 'match_id', row['id'])) + len(self.base.rows(c, user, COVERAGE_TRANSFERS, 'match_id', row['id'])),
                    'remaining': {k: rendered(v) for k, v in self._match_net(c, user, row).items()},
                    'transfers': [{**transfer, 'remaining_quantity': transfer['net_quantity']} for transfer in self._net_transfers(c, user, row['id'])],
                    'coverages': self.coverage_options(c, user, row['payable_id'])} for row in matches],
                'payables': [self.debt_state(c, user, row['payable_id']) for row in matches], 'boundary': BOUNDARY}

    def coverage_options(self, c, user, payable_id):
        result = []
        for edge in self.base.rows(c, user, COVERAGES, 'payable_id', payable_id):
            releases = self.base.rows(c, user, COVERAGE_RELEASES, 'coverage_id', edge['id'])
            restores = [row for release in releases for row in self.base.rows(c, user, COVERAGE_RESTORES, 'release_id', release['id'])]
            self.base.context(c, user, fact_refs=[(COVERAGES, edge['id'])]
                + [(COVERAGE_RELEASES, row['id']) for row in releases] + [(COVERAGE_RESTORES, row['id']) for row in restores])
            amount = exact_sum([Decimal(edge['amount']), *[Decimal(row['amount']).copy_negate() for row in releases],
                                *[Decimal(row['amount']) for row in restores]])
            if not 0 <= amount <= Decimal(edge['amount']): raise ConflictError('覆盖更正超出原边容量。')
            result.append({**self.base.view(edge), 'active_amount': rendered(amount)})
        return result

    def options(self, user, anchor):
        from hive.enterprise.procurement_sourcing import ISSUES as L_ISSUES
        from hive.enterprise.procurement_allocation_effects import ORDER_ISSUES as M_ISSUES
        from hive.enterprise.project_cost import COSTS
        with self.store._read_snapshot() as c:
            user = self.base.admit(c, user)
            c = scope_reads(c)
            record, resolved = self.base.resolve(c, user, anchor)
            ids = self.base.context(c, user, record_ids=[record['id']])
            origins = {identifier for identifier in ids if self.base.record(ReadProjection(c), user, identifier)['object_key'] == 'purchase_request'}
            if record['object_key'] == 'purchase_receipt': origins.add(record['values']['request_id'])
            buyers, profiles, invoices, orders, receipts, costs, legacy_receipts = [], [], [], [], [], [], []
            available_origins = set(origins)
            def visible_fact(kind, row):
                try:
                    self.base.context(c, user, fact_refs=[(kind, row['id'])])
                    return True
                except AccessError:
                    return False
            for table, target in [(BUYERS, buyers), (SUPPLIER_PROFILES, profiles)]:
                for row in self.base.rows(c, user, table):
                    if visible_fact(table, row):
                        target.append({**self.base.view(row), 'name': row.get('legal_name', row.get('legal_identity', '已批准财务主体'))})
            for row in self.base.rows(c, user, INVOICES):
                if visible_fact(INVOICES, row): invoices.append(self.invoice_state(c, user, self.invoice(c, user, row['id'])))
            for table, kind in [(L_ISSUES, 'legacy'), (M_ISSUES, 'allocated')]:
                for issue in self.base.rows(c, user, table):
                    issue_origins = set(issue.get('origin_ids', [])) | ({issue['purchase_id']} if issue.get('purchase_id') else set())
                    if origins and not issue_origins & origins: continue
                    for line in issue['lines'] if kind == 'allocated' else [issue]:
                        ref = {'kind': kind, 'order_id': issue['order_id'], 'issue_id': issue['id'],
                               'order_line_id': line['id'] if kind == 'allocated' else None}
                        try:
                            basis = self.capacity.order_basis(c, user, ref)
                            self.base.context(c, user, record_ids=basis['record_ids'], fact_refs=basis['fact_refs'], origin_ids=issue_origins)
                            state = self.capacity.state(c, user, basis)
                        except AccessError:
                            continue
                        purchase = self.base.record(ReadProjection(c), user, basis['scope']['purchase_id'])
                        available_origins.add(purchase['id'])
                        orders.append({**state, 'order_ref': ref, 'label': issue['order_number'] + ' · 第' + str(issue['revision']) + '版 · ' + purchase['title'],
                            'purchase_id': purchase['id'], 'purchase_version': purchase['version'],
                            'quantity': basis['quantity_cap'], 'net_amount': basis['component_caps']['net'],
                            'tax_amount': basis['component_caps']['tax'], 'freight_amount': basis['component_caps']['freight']})
                        for posting in self.base.rows(c, user, POSTINGS, 'purchase_id', purchase['id']):
                            bindings = self.base.rows(c, user, RECEIPT_BINDINGS, 'posting_id', posting['id'])
                            links = self.base.rows(c, user, LEGACY_LINKS, 'posting_id', posting['id'])
                            if kind == 'legacy' and not bindings and not any(row['posting_id'] == posting['id'] for row in legacy_receipts):
                                returned = self.base.sourcing.effects.returned_quantity(c, user, purchase['id'], posting['id'])
                                net_quantity = exact_sum([Decimal(posting['accepted_quantity']), returned.copy_negate()])
                                unlinked = exact_sum([net_quantity, exact_sum(Decimal(row['quantity']) for row in links).copy_negate()])
                                if unlinked > 0:
                                    legacy_receipts.append({'posting_id': posting['id'], 'purchase_id': purchase['id'],
                                        'purchase_version': purchase['version'], 'receipt_id': posting['receipt_id'],
                                        'label': purchase['title'] + ' · ' + posting['received_date'],
                                        'net_quantity': rendered(net_quantity), 'remaining_unlinked_quantity': rendered(unlinked), 'unit': basis['unit']})
                            candidates = bindings if kind == 'allocated' else links
                            for binding in candidates:
                                if binding['order_id'] != issue['order_id']:
                                    continue
                                if kind == 'legacy' and binding['issue_id'] != issue['id']:
                                    continue
                                if kind == 'allocated' and binding['allocation_id'] != basis['scope']['allocation_id']:
                                    continue
                                receipt_ref = {'posting_id': posting['id'], 'binding_id': binding['id'] if kind == 'allocated' else None,
                                               'legacy_link_id': binding['id'] if kind == 'legacy' else None}
                                _, net, _ = self._receipt(c, user, receipt_ref, basis)
                                remaining = exact_sum([net, self._posting_used(c, user, posting['id']).copy_negate()])
                                receipts.append({**receipt_ref, 'purchase_id': purchase['id'], 'receipt_id': posting['receipt_id'],
                                    'order_ref': ref, 'label': purchase['title'] + ' · ' + posting['received_date'],
                                    'net_quantity': rendered(net), 'net_remaining': rendered(remaining), 'unit': basis['unit']})
            for row in self.base.rows(c, user, COSTS):
                if origins and row.get('purchase_id') not in origins: continue
                try:
                    self.base.context(c, user, record_ids=[row['source_id']], fact_refs=[(COSTS, row['id'])],
                                      origin_ids=[row['purchase_id']] if row.get('purchase_id') else [])
                    amount = self.base.sourcing.effects.adjusted_cost(c, user, row)
                except AccessError: continue
                costs.append({**self.base.view(row), 'effective_amount': rendered(amount), 'description': '原项目实际批准成本'})
            writable = True
            try: self.base.record(ReadProjection(c), user, record['id'], write=True)
            except AccessError: writable = False
            return {'record': self.base.present(c, user, record), 'anchor': resolved,
                'buyers': buyers, 'supplier_profiles': profiles, 'invoices': invoices, 'orders': orders,
                'receipts': receipts, 'legacy_receipts': legacy_receipts, 'costs': costs,
                'origin_versions': {identifier: self.base.record(ReadProjection(c), user, identifier)['version'] for identifier in available_origins},
                'actions': {'invoice_create': writable, 'invoice_match_create': writable, 'legacy_link_create': writable,
                            'capacity_create': writable, 'invoice_correction_create': writable},
                'boundary': BOUNDARY}

    def source_actions(self, c, user, source):
        names = {'purchase_invoice_source': 'invoice_register', 'purchase_invoice_match_source': 'invoice_match_apply',
            'purchase_legacy_receipt_link': 'legacy_link_apply', 'order_invoice_capacity_change_source': 'capacity_apply',
            'purchase_settlement_correction_source': 'invoice_correction_apply'}
        action = names.get(source['object_key'])
        if action is None: return {'actions': {}, 'reasons': {}}
        try:
            self.base.context(c, user, record_ids=[source['id']])
            self.base.record(ReadProjection(c), user, source['id'], write=True)
            data = self.base.approved(c, user, source)
            self.base.verify_materials(c, user, source)
            if action == 'invoice_register':
                if self.base.rows(c, user, INVOICES, 'source_id', source['id']) or self.base.rows(c, user, INVOICE_CANDIDATES, 'source_id', source['id']):
                    raise ConflictError('原来源已有实际登记或重复候选，请恢复原请求。')
                self._party(c, user, data['buyer_id'], data['supplier_profile_id'])
            elif action == 'invoice_match_apply':
                if self.base.rows(c, user, MATCH_BATCHES, 'source_id', source['id']): raise ConflictError('原匹配已生效。')
                original = CreateInvoiceMatch.model_validate({**data['request'], 'idempotency_key': 'action-projection'})
                self._validate_match(c, user, original, stable_id(user.tenant_id, 'invoice-match-batch-source', source['id']), enforce_versions=False)
            elif action == 'legacy_link_apply':
                request = {k: v for k, v in data.items() if k not in {'basis', 'order_id', 'issue_id', 'receipt_id'}}
                self._legacy_basis(c, user, CreateLegacyLink.model_validate({**request, 'idempotency_key': 'action-projection'}))
            elif action == 'capacity_apply':
                if self.base.rows(c, user, CAPACITIES, 'source_id', source['id']): raise ConflictError('该容量来源已生效。')
                original = ChangeCapacity.model_validate({**data['request'], 'idempotency_key': 'action-projection'})
                basis = self.capacity.order_basis(c, user, original.order_ref)
                state = self.capacity.state(c, user, basis)
                self.base.record(ReadProjection(c), user, basis['scope']['purchase_id'], write=True)
                if state['epoch'] != original.expected_epoch: raise ConflictError('累计容量版本已变化。')
                self.capacity.validate_change(c, user, original)
            else:
                if data.get('type') != 'invoice_match_correction': return {'actions': {}, 'reasons': {}}
                if (self.base.rows(c, user, MATCH_REVERSALS, 'source_id', source['id']) or self.base.rows(c, user, COVERAGE_TRANSFERS, 'source_id', source['id'])):
                    raise ConflictError('该更正来源已生效。')
                original = CorrectInvoiceMatch.model_validate({**data['request'], 'idempotency_key': 'action-projection'})
                match, _, _ = self._correction_basis(c, user, original)
                self.base.record(ReadProjection(c), user, match['purchase_id'], write=True)
                if original.mode != 'transfer': self._financial_credit_candidate(c, user, match, original, source['id'])
            return {'actions': {action: True}, 'reasons': {}}
        except (ValueError, AccessError) as error:
            return {'actions': {action: False}, 'reasons': {action: str(error)}}


def install_procurement_invoice_routes(app, store, principal, materials=None):
    service = ProcurementInvoiceService(store, materials)

    @app.post(PREFIX + '/invoices')
    def invoice_create(body: CreateInvoice, user=Depends(principal)): return service.create_invoice(user, body)

    @app.post(PREFIX + '/invoices/{source_id}/register')
    def invoice_register(source_id: str, body: ApplyCommand, user=Depends(principal)): return service.register_invoice(user, source_id, body)

    @app.get(PREFIX + '/invoices/{invoice_id}/summary')
    def summary(invoice_id: str, user=Depends(principal)): return service.summary(user, invoice_id)

    @app.get(PREFIX + '/invoice-options')
    def options(anchor: str, user=Depends(principal)): return service.options(user, anchor)

    @app.post(PREFIX + '/invoice-matches/preview')
    def preview(body: CreateInvoiceMatch, user=Depends(principal)): return service.preview_match(user, body)

    @app.post(PREFIX + '/invoice-matches')
    def match_create(body: CreateInvoiceMatch, user=Depends(principal)): return service.create_match(user, body)

    @app.post(PREFIX + '/invoice-matches/{source_id}/apply')
    def match_apply(source_id: str, body: ApplyInvoiceMatch, user=Depends(principal)): return service.apply_match(user, source_id, body)

    @app.post(PREFIX + '/legacy-links')
    def legacy_create(body: CreateLegacyLink, user=Depends(principal)): return service.create_legacy_link(user, body)

    @app.post(PREFIX + '/legacy-links/{source_id}/apply')
    def legacy_apply(source_id: str, body: ApplyCommand, user=Depends(principal)): return service.apply_legacy_link(user, source_id, body)

    @app.post(PREFIX + '/invoice-capacities')
    def capacity_create(body: ChangeCapacity, user=Depends(principal)): return service.create_capacity(user, body)

    @app.post(PREFIX + '/invoice-capacities/{source_id}/apply')
    def capacity_apply(source_id: str, body: ApplyCommand, user=Depends(principal)): return service.apply_capacity(user, source_id, body)

    @app.post(PREFIX + '/invoice-corrections')
    def correction_create(body: CorrectInvoiceMatch, user=Depends(principal)): return service.create_correction(user, body)

    @app.post(PREFIX + '/invoice-corrections/{source_id}/apply')
    def correction_apply(source_id: str, body: ApplyCommand, user=Depends(principal)): return service.apply_correction(user, source_id, body)

    return service
