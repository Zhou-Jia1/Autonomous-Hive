"""Allocation-aware, locally issued purchase orders with immutable editions."""
import json
from datetime import date
from decimal import Decimal

from fastapi import Depends

from hive.enterprise.procurement import POSTINGS, exact_sum, rendered
from hive.enterprise.procurement_lot_models import CreateLotOrder, IssueLotOrder
from hive.enterprise.procurement_sourcing import ISSUES as LEGACY_ISSUES
from hive.enterprise.procurement_sourcing import QUOTE_FIELDS, ProcurementSourcingService
from hive.enterprise.records import RECORDS, lock_key, stable_id
from hive.enterprise.revenue_base import ReadProjection
from hive.store import ConflictError

BOUNDARY = '多原需求本地批次订单；原责任和资金各自保留，不代表供应商收单、外部取消、库存或付款。'


class ProcurementLotService:
    def __init__(self, store, materials=None):
        from hive.enterprise.procurement_allocation_effects import AllocationEffects
        from hive.enterprise.procurement_planning import ProcurementPlanningService
        self.store = store
        self.planning = ProcurementPlanningService(store, materials)
        self.effects = AllocationEffects(store, materials)
        self.sourcing = ProcurementSourcingService(store, materials)
        self.materials = self.sourcing.materials
        self.records = self.sourcing.records

    def _raw(self, c, u, kind, identifier):
        return self.sourcing._raw(c, u, kind, identifier)

    def _rows(self, c, u, kind, field=None, value=None):
        return self.sourcing._rows(c, u, kind, field, value)

    def _origin_ids(self, c, u, lot_id):
        from hive.enterprise.procurement_allocation_effects import ALLOCATIONS, LOTS
        lot = self._raw(c, u, LOTS, lot_id)
        lines = self._rows(c, u, ALLOCATIONS, 'lot_id', lot_id)
        origins = sorted({line['purchase_id'] for line in lines})
        if not origins:
            raise ConflictError('执行批次缺少已批准的原需求份额。')
        return lot, lines, origins

    @staticmethod
    def _selected_origins(allocations, selected_lines):
        by_id = {line['id']: line for line in allocations}
        if any(line.allocation_id not in by_id for line in selected_lines):
            raise ConflictError('订单只能使用本执行批次已批准的分配行。')
        return sorted({by_id[line.allocation_id]['purchase_id'] for line in selected_lines})

    def _heads(self, c, u, lot_id):
        from hive.enterprise.procurement_allocation_effects import ORDER_HEADS, ORDER_ISSUES
        issues = []
        for head in self._rows(c, u, ORDER_HEADS, 'lot_id', lot_id):
            issue = self._raw(c, u, ORDER_ISSUES, head['issue_id'])
            if issue['lot_id'] != lot_id or head['order_id'] != issue['order_id']:
                raise ConflictError('批次订单当前头与固定版本不一致。')
            issues.append(issue)
        if len({issue['order_id'] for issue in issues}) != len(issues):
            raise ConflictError('同一批次订单存在多个当前头。')
        return issues

    def _closed(self, c, u, issue):
        from hive.enterprise.procurement_allocation_effects import ORDER_CLOSES
        return any(row.get('issue_id') == issue['id'] for row in self._rows(c, u, ORDER_CLOSES, 'order_id', issue['order_id']))

    def _chain_net(self, c, u, order_id, allocation_id):
        from hive.enterprise.procurement_allocation_effects import RECEIPT_BINDINGS
        total = []
        for bind in self._rows(c, u, RECEIPT_BINDINGS, 'order_id', order_id):
            if bind['allocation_id'] != allocation_id:
                continue
            posting = self._raw(c, u, POSTINGS, bind['posting_id'])
            returned = self.sourcing.effects.returned_quantity(c, u, posting['purchase_id'], posting['id'])
            total.extend([Decimal(posting['accepted_quantity']), -returned])
        return exact_sum(total)

    def _chain_cost(self, c, u, order_id, allocation_id, purchase_id):
        from hive.enterprise.procurement_allocation_effects import RECEIPT_BINDINGS
        from hive.enterprise.project_cost import COSTS
        receipts = {bind['receipt_id'] for bind in self._rows(c, u, RECEIPT_BINDINGS, 'order_id', order_id)
                    if bind['allocation_id'] == allocation_id}
        return exact_sum(self.sourcing.effects.adjusted_cost(c, u, entry)
                         for entry in self._rows(c, u, COSTS, 'purchase_id', purchase_id)
                         if entry.get('purchase_receipt_id') in receipts)

    def _line_basis(self, c, u, allocation, previous=None):
        state = self.effects.allocation_state(c, u, allocation['id'])
        active = Decimal(state['active_quantity'])
        received = Decimal(state['net_received'])
        own_net = self._chain_net(c, u, previous['order_id'], allocation['id']) if previous else Decimal(0)
        own_cost = self._chain_cost(c, u, previous['order_id'], allocation['id'], allocation['purchase_id']) if previous else Decimal(0)
        other_open = []
        for issue in self._heads(c, u, allocation['lot_id']):
            if self._closed(c, u, issue) or previous and issue['order_id'] == previous['order_id']:
                continue
            for line in issue['lines']:
                if line['allocation_id'] == allocation['id']:
                    other_open.append(max(Decimal(0), Decimal(line['quantity']) - self._chain_net(c, u, issue['order_id'], allocation['id'])))
        available = exact_sum([active, -(received - own_net), -exact_sum(other_open)])
        cap = exact_sum([Decimal(state['active_amount_cap']), -(Decimal(state.get('current_cost', '0')) - own_cost)])
        return state, max(Decimal(0), available), max(Decimal(0), cap), own_net, own_cost

    def _quote(self, c, u, allocation, quote_id, previous=None):
        purchase = self.sourcing._record(ReadProjection(c), u, allocation['purchase_id'])
        quote, snapshot = self.sourcing._quote(c, u, purchase, quote_id)
        state, available, cap, own_net, own_cost = self._line_basis(c, u, allocation, previous)
        issues = []
        today = self.sourcing._today()
        if not date.fromisoformat(quote['valid_from']) <= today <= date.fromisoformat(quote['valid_until']):
            issues.append('报价尚未生效或已经过期。')
        if available <= 0 or Decimal(quote['quantity']) != available:
            issues.append('报价数量须等于该份额当前可覆盖的数量。')
        if quote['unit'] != allocation['unit'] or quote['currency'] != allocation['currency']:
            issues.append('报价单位和币种须与原分配一致。')
        if Decimal(quote['total_amount']) > cap or Decimal(quote['total_amount']) < own_cost:
            issues.append('报价总额超出份额可用金额，或低于本订单已认可净成本。')
        effective, _ = self.sourcing._basis(c, u, purchase, funded=True)
        if effective.get('state') != 'active':
            issues.append('原采购已经终止。')
        return {**quote, 'eligible': not issues, 'issues': issues}, snapshot, state

    def quote_options(self, user, lot_id, previous_issue_id=None):
        from hive.enterprise.procurement_allocation_effects import ORDER_ISSUES
        with self.store._transaction() as c:
            user = self.sourcing._admit(c, user)
            lot, allocations, origins = self._origin_ids(c, user, lot_id)
            self.effects.context(c, user, origin_ids=origins, lot_ids=[lot_id])
            previous = self._raw(c, user, ORDER_ISSUES, previous_issue_id) if previous_issue_id else None
            if previous and previous['lot_id'] != lot_id:
                raise ConflictError('原订单不属于本执行批次。')
            options = []
            for allocation in allocations:
                state, quantity, cap, _, _ = self._line_basis(c, user, allocation, previous)
                quote_rows = []
                purchase = self.sourcing._record(ReadProjection(c), user, allocation['purchase_id'])
                for candidate in self.sourcing._candidates(c, user, purchase):
                    row, _, _ = self._quote(c, user, allocation, candidate['id'], previous)
                    quote_rows.append(row)
                options.append({**state, 'quantity_to_order': rendered(quantity), 'remaining_cap': rendered(cap), 'quotes': quote_rows})
            orders = self._heads(c, user, lot_id)
            return {'lot_id': lot_id, 'version': lot['version'], 'allocations': options,
                    'current_orders': [self.view(order) for order in orders], 'orders': [self.view(order) for order in orders], 'boundary': BOUNDARY}

    @staticmethod
    def _decode(source):
        try:
            data = json.loads(source['values']['order_data'])
        except (ValueError, KeyError, TypeError) as error:
            raise ConflictError('批次订单固定来源不完整。') from error
        if not isinstance(data, dict) or data.get('format_version') != 1 or not data.get('lines') or not data.get('origin_ids'):
            raise ConflictError('批次订单固定来源结构无效。')
        return data

    def _find_previous(self, c, u, lot_id, previous_id, allocations):
        from hive.enterprise.procurement_allocation_effects import ORDER_ISSUES
        previous = self._raw(c, u, ORDER_ISSUES, previous_id) if previous_id else None
        if previous and (previous['lot_id'] != lot_id or {line['allocation_id'] for line in previous['lines']} != set(allocations)):
            raise ConflictError('修订必须保留原批次和完整分配行集合。')
        order_id = stable_id(u.tenant_id, 'procurement-lot-order', lot_id, sorted(allocations))
        head = next((entry for entry in self._heads(c, u, lot_id) if entry['order_id'] == order_id), None)
        if (head['id'] if head else None) != previous_id:
            raise ConflictError('批次订单版本已变化，须明确当前版本后重新生成。')
        return previous, order_id

    def _build_data(self, c, u, body, lot, allocations, origins):
        by_id = {a['id']: a for a in allocations}
        if any(line.allocation_id not in by_id for line in body.lines):
            raise ConflictError('订单只能使用本执行批次已批准的分配行。')
        previous, order_id = self._find_previous(c, u, lot['id'], body.previous_issue_id, [line.allocation_id for line in body.lines])
        lines, refs, masks = [], set(origins), []
        supplier_ids, currencies = set(), set()
        for selected in body.lines:
            allocation = by_id[selected.allocation_id]
            quote, snapshot, state = self._quote(c, u, allocation, selected.quote_id, previous)
            if not quote['eligible']:
                raise ConflictError('份额报价不能用于此订单：' + '；'.join(quote['issues']))
            supplier_ids.add(quote['supplier']['id']); currencies.add(quote['currency'])
            refs.update([selected.quote_id, quote['supplier']['id']])
            masks.extend([snapshot['quote_access'], snapshot['supplier_access']])
            purchase = self.sourcing._record(ReadProjection(c), u, allocation['purchase_id'])
            effective, funding = self.sourcing._basis(c, u, purchase, funded=True)
            masks.append(self.sourcing._mask(purchase)); refs.update([funding['budget_id']])
            if funding.get('parent_project_id'): refs.add(funding['parent_project_id'])
            if funding.get('baseline_source_id'): refs.add(funding['baseline_source_id'])
            lines.append({'allocation_id': allocation['id'], 'purchase_id': allocation['purchase_id'], 'quote_id': quote['id'],
                          **{key: quote[key] for key in QUOTE_FIELDS}, 'supplier_id': quote['supplier']['id'],
                          'supplier_name': quote['supplier']['company_name'] or quote['supplier']['title'],
                          'allocation_basis': {key: state[key] for key in ('active_quantity', 'active_amount_cap')},
                          'effective_purchase': effective, 'funding_snapshot': funding, 'quote_snapshot': snapshot})
        if len(supplier_ids) != 1 or len(currencies) != 1:
            raise ConflictError('同一正式订单须为同一供应商和同一币种，请分别生成订单。')
        if not body.single_source_reason.strip():
            raise ValueError('须明确本次逐行报价及供应商选择依据，填写单一来源或供应商比较说明。')
        return {'format_version': 1, 'lot_id': lot['id'], 'order_id': order_id, 'origin_ids': origins,
                'previous_issue_id': body.previous_issue_id, 'lines': lines, 'reference_ids': sorted(refs),
                'access_masks': masks, 'selection_reason': body.selection_reason, 'single_source_reason': body.single_source_reason}

    def create_order(self, user, request):
        from hive.enterprise.procurement_allocation_effects import LOTS
        body = request if isinstance(request, CreateLotOrder) else CreateLotOrder.model_validate(request)
        fingerprint = stable_id(body.model_dump())
        with self.store._transaction() as c:
            user = self.sourcing._admit(c, user)
            command_id, command = self.planning._command(c, user, 'lot_order_create', body.idempotency_key)
            lot, allocations, lot_origins = self._origin_ids(c, user, body.lot_id)
            # The lot remains an indivisible read/lock context. Only the origins
            # actually ordered need mutation authority and fixed PO versions.
            ids = self.effects.context(c, user, origin_ids=lot_origins, lot_ids=[body.lot_id], source_ids=[line.quote_id for line in body.lines])
            replay = self.planning._replay_command(c, user, command, fingerprint)
            if replay: return replay
            supplier_ids = {self.sourcing._quoted_supplier(c, user, line.quote_id) for line in body.lines}
            self.sourcing.supplier_governance.lock_new_business(c, user, supplier_ids)
            origins = self._selected_origins(allocations, body.lines)
            records = self.effects.lock(c, user, ids, set(origins), origins)
            lot = self._raw(c, user, LOTS, body.lot_id)
            if lot['version'] != body.version: raise ConflictError('执行批次版本已变化。')
            data = self._build_data(c, user, body, lot, allocations, origins)
            supplier_id = data['lines'][0]['supplier_id']
            if supplier_ids != {supplier_id}:
                raise ConflictError('所选报价的实际供应商已变化，请重新核验后办理。')
            previous = self._find_previous(c, user, data['lot_id'], data['previous_issue_id'], [line['allocation_id'] for line in data['lines']])[0]
            self.sourcing._supplier_gate(c, user, supplier_id, origins, 'order_create',
                [self.sourcing._quote_commitment(line['purchase_id'], line) for line in data['lines']], previous)
            encoded = json.dumps(data, ensure_ascii=False, sort_keys=True, separators=(',', ':'))
            if len(encoded) > 100000: raise ValueError('本次固定订单超过单来源容量，请分批生成。')
            values = {'lot_id': lot['id'], 'order_data': encoded, 'selection_reason': body.selection_reason,
                      'single_source_reason': body.single_source_reason, 'request_digest': fingerprint}
            source = self.planning._new_source(c, user, records[origins[0]], 'procurement_lot_order_source', values, command_id)
            self.planning._save_command(c, user, source, command_id, fingerprint, 'lot_order_create', RECORDS, source['id'], origins, [lot['id']])
            return {'record': self.sourcing._present(c, user, source), 'replayed': False}

    def check_issue(self, c, user, issue):
        from hive.enterprise.procurement_allocation_effects import ORDER_ISSUES
        self.sourcing.supplier_governance.state.authorize_issue_basis(c, user, issue)
        source = self.sourcing._record(ReadProjection(c), user, issue['source_id'])
        self.effects.require_record_refs(c, user, source)
        self.planning._generated(c, user, source)
        self.sourcing.operations._source(c, user, source['id'], 'procurement_lot_order_source')
        data = self._decode(source)
        if stable_id(data) != issue.get('data_digest'):
            raise ConflictError('批次订单原固定来源已变化。')
        expected_lines = [{**line, 'id': stable_id(issue['id'], line['allocation_id'])} for line in data['lines']]
        expected = {'source_id': source['id'], 'lot_id': data['lot_id'], 'origin_ids': data['origin_ids'],
                    'order_id': data['order_id'], 'previous_issue_id': data['previous_issue_id'],
                    'lines': expected_lines, 'currency': expected_lines[0]['currency'],
                    'supplier_id': expected_lines[0]['supplier_id'], 'supplier_name': expected_lines[0]['supplier_name'],
                    'total_amount': rendered(exact_sum(Decimal(line['total_amount']) for line in expected_lines)),
                    'selection_reason': source['values']['selection_reason'],
                    'single_source_reason': source['values']['single_source_reason']}
        if any(issue.get(key) != value for key, value in expected.items()):
            raise ConflictError('批次订单固定金额、行或原来源关联不一致。')
        previous = self._raw(c, user, ORDER_ISSUES, data['previous_issue_id']) if data['previous_issue_id'] else None
        if issue.get('revision') != (previous['revision'] + 1 if previous else 1) or previous and previous['order_id'] != issue['order_id']:
            raise ConflictError('批次订单版次与原订单链不一致。')
        material = self.sourcing._material(c, user, source, issue['material_id'])
        if any(material[key] != issue['material_' + key] for key in ('sha256', 'bytes', 'version')):
            raise ConflictError('批次订单固定实际原件已变化。')
        for original in data['lines']:
            purchase = self.sourcing._record(ReadProjection(c), user, original['purchase_id'])
            _, snapshot = self.sourcing._quote(c, user, purchase, original['quote_id'])
            if snapshot != original['quote_snapshot']:
                raise ConflictError('批次订单固定的报价或供应商原件已变化。')
        return data

    def issue_order(self, user, source_id, request):
        from hive.enterprise.procurement_allocation_effects import ALLOCATIONS, ORDER_HEADS, ORDER_ISSUES
        body = request if isinstance(request, IssueLotOrder) else IssueLotOrder.model_validate(request)
        fingerprint = stable_id(source_id, body.model_dump())
        with self.store._transaction() as c:
            user = self.sourcing._admit(c, user)
            command_id, command = self.planning._command(c, user, 'lot_order_issue', body.idempotency_key)
            replay = self.planning._replay_command(c, user, command, fingerprint)
            if replay: return replay
            source = self.sourcing._record(ReadProjection(c), user, source_id)
            data = self._decode(source)
            supplier_ids = {line['supplier_id'] for line in data['lines']}
            self.sourcing.supplier_governance.lock_new_business(c, user, supplier_ids)
            ids = self.effects.context(c, user, origin_ids=data['origin_ids'], source_ids=[source_id], lot_ids=[data['lot_id']])
            lock_key(self.store, c, stable_id(user.tenant_id, 'purchase-order-number', body.order_number))
            records = self.effects.lock(c, user, ids, {source_id, *data['origin_ids']}, data['origin_ids'])
            source = records[source_id]
            if source['version'] != body.version or set(body.origin_versions) != set(data['origin_ids']):
                raise ConflictError('须核对本订单来源和全部原需求版本。')
            for origin in data['origin_ids']:
                if records[origin]['version'] != body.origin_versions[origin]: raise ConflictError('原需求版本已变化。')
            self.sourcing.operations._source(c, user, source_id, 'procurement_lot_order_source')
            self.planning._generated(c, user, source)
            previous, order_id = self._find_previous(c, user, data['lot_id'], data['previous_issue_id'], [line['allocation_id'] for line in data['lines']])
            if previous and previous['order_number'] != body.order_number: raise ConflictError('订单修订须保留原正式编号。')
            if any(row.get('order_id') != order_id for row in self._rows(c, user, ORDER_ISSUES, 'order_number', body.order_number)) or self._rows(c, user, LEGACY_ISSUES, 'order_number', body.order_number):
                raise ConflictError('正式订单编号已属于其他批次或原采购订单。')
            for original in data['lines']:
                allocation = self._raw(c, user, ALLOCATIONS, original['allocation_id'])
                quote, snapshot, state = self._quote(c, user, allocation, original['quote_id'], previous)
                purchase = records[allocation['purchase_id']]
                effective, funding = self.sourcing._basis(c, user, purchase, funded=True)
                if (not quote['eligible'] or snapshot != original['quote_snapshot'] or effective != original['effective_purchase']
                        or funding != original['funding_snapshot'] or any(state[key] != original['allocation_basis'][key] for key in original['allocation_basis'])):
                    raise ConflictError('分配、报价或原资金口径已变化，请重新生成并审批订单。')
                issued = date.fromisoformat(body.issue_date)
                if issued > self.sourcing._today() or not date.fromisoformat(quote['valid_from']) <= issued <= date.fromisoformat(quote['valid_until']):
                    raise ConflictError('发行日须为实际日期且处于当前有效报价期限。')
            if self._rows(c, user, ORDER_ISSUES, 'source_id', source_id): raise ConflictError('该来源已发行，须恢复原命令或新建修订。')
            supplier_id = data['lines'][0]['supplier_id']
            if supplier_ids != {supplier_id}:
                raise ConflictError('同一正式订单须选择同一实际供应商。')
            gate = self.sourcing._supplier_gate(c, user, supplier_id, data['origin_ids'], 'order_issue',
                [self.sourcing._quote_commitment(line['purchase_id'], line) for line in data['lines']], previous)
            material = self.sourcing._material(c, user, source, body.material_id)
            issue_id = stable_id(user.tenant_id, 'procurement-lot-order-issue', source_id)
            lines = [{**line, 'id': stable_id(issue_id, line['allocation_id'])} for line in data['lines']]
            issue = self.sourcing._create(c, user, source, ORDER_ISSUES, issue_id, {
                'source_id': source_id, 'lot_id': data['lot_id'], 'origin_ids': data['origin_ids'], 'order_id': order_id,
                'order_number': body.order_number, 'revision': previous['revision'] + 1 if previous else 1,
                'previous_issue_id': previous['id'] if previous else None, 'lines': lines,
                'currency': lines[0]['currency'], 'supplier_id': lines[0]['supplier_id'], 'supplier_name': lines[0]['supplier_name'],
                'total_amount': rendered(exact_sum(Decimal(line['total_amount']) for line in lines)),
                'selection_reason': source['values']['selection_reason'], 'single_source_reason': source['values']['single_source_reason'],
                'issue_date': body.issue_date, 'material_id': material['id'],
                **{'material_' + key: material[key] for key in ('sha256', 'bytes', 'version')},
                'data_digest': stable_id(data), 'status': 'issued_local', 'external_sent': False,
                'supplier_governance_basis': gate['issue_basis']})
            head_id = stable_id(user.tenant_id, 'procurement-lot-order-head', order_id)
            heads = self._rows(c, user, ORDER_HEADS, 'order_id', order_id)
            fields = {'lot_id': data['lot_id'], 'order_id': order_id, 'issue_id': issue_id, 'origin_ids': data['origin_ids'], 'source_id': source_id}
            if heads: self.store._update(c, heads[0], user, fields, heads[0]['version'])
            else: self.sourcing._create(c, user, source, ORDER_HEADS, head_id, fields)
            touched = {source_id, *data['origin_ids']}
            for line in data['lines']: touched.update([line['quote_id'], line['supplier_id']])
            self.sourcing._touch(c, user, records, touched, 'lot_order_issued', issue)
            self.planning._save_command(c, user, records[source_id], command_id, fingerprint, 'lot_order_issue', ORDER_ISSUES, issue_id, data['origin_ids'], [data['lot_id'], order_id, issue_id])
            return {'order': self.view(issue), 'record': self.sourcing._present(c, user, records[source_id]),
                    'summary': self.planning._summary(c, user, source_id), 'replayed': False}

    @staticmethod
    def view(row):
        return {key: value for key, value in row.items() if key not in {'tenant_id', 'owner_id', 'task_id', 'scope'}}


def install_procurement_lot_routes(app, store, principal, materials=None):
    service = ProcurementLotService(store, materials)
    prefix = '/api/enterprise/procurement-planning'

    @app.get(prefix + '/lots/{lot_id}/quote-options')
    def options(lot_id: str, previous_issue_id: str | None = None, user=Depends(principal)):
        return service.quote_options(user, lot_id, previous_issue_id)

    @app.post(prefix + '/lot-orders')
    def create(body: CreateLotOrder, user=Depends(principal)):
        return service.create_order(user, body)

    @app.post(prefix + '/lot-orders/{source_id}/issue')
    def issue(source_id: str, body: IssueLotOrder, user=Depends(principal)):
        return service.issue_order(user, source_id, body)

    return service
