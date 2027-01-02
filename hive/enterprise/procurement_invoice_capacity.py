"""Stable order economic lines and cumulative component capacity across editions."""
from decimal import Decimal

from hive.enterprise.procurement import exact_sum, rendered
from hive.enterprise.procurement_allocation_effects import ORDER_ISSUES, AllocationEffects
from hive.enterprise.procurement_finance_contract import CAPACITIES, CAPACITY_HEADS, CAPACITY_USES, ECONOMIC_LINES
from hive.enterprise.procurement_lot_orders import ProcurementLotService
from hive.enterprise.procurement_sourcing import ISSUES, ProcurementSourcingService
from hive.enterprise.records import stable_id
from hive.enterprise.revenue_base import ReadProjection
from hive.enterprise.read_scope import scope_reads
from hive.store import ConflictError

COMPONENTS = ('net', 'tax', 'freight')


class InvoiceCapacity:
    def __init__(self, base):
        self.base = base
        self.sourcing = ProcurementSourcingService(base.store, base.materials)
        self.lots = ProcurementLotService(base.store, base.materials)
        self.allocations = AllocationEffects(base.store, base.materials)

    def order_basis(self, c, user, reference):
        c = scope_reads(c)
        data = reference.model_dump() if hasattr(reference, 'model_dump') else reference
        kind = data['kind']
        issue_kind = ORDER_ISSUES if kind == 'allocated' else ISSUES
        issue = self.base.raw(c, user, issue_kind, data['issue_id'])
        if issue['order_id'] != data['order_id']:
            raise ConflictError('订单发行版本不属于所选稳定订单。')
        if kind == 'allocated':
            self.lots.check_issue(c, user, issue)
            rows = [line for line in issue['lines'] if line['id'] == data.get('order_line_id')]
            if len(rows) != 1:
                raise ConflictError('须选择该发行版本中的真实订单行。')
            line = rows[0]
            purchase_id, allocation_id = line['purchase_id'], line['allocation_id']
            stable_line = allocation_id
        else:
            self.sourcing._check_fact(c, user, issue, ISSUES)
            if data.get('order_line_id') not in (None, issue['purchase_id']):
                raise ConflictError('旧L整单没有伪造的多物料行身份。')
            line = issue
            purchase_id, allocation_id = issue['purchase_id'], None
            stable_line = purchase_id
        purchase = self.base.record(ReadProjection(c), user, purchase_id)
        _, funding = self.sourcing._basis(c, user, purchase, funded=True)
        economic_id = stable_id(user.tenant_id, 'invoice-economic-line', kind, issue['order_id'], stable_line)
        head = self.allocations.head(c, user, purchase_id)
        scope = {'purchase_id': purchase_id, 'allocation_id': allocation_id,
            'coverage_kind': 'allocated' if allocation_id else 'legacy_retained' if head else 'legacy_unmanaged',
            'currency': line['currency'], 'reservation_id': funding.get('reservation_id'),
            'budget_id': funding['budget_id'], 'project_id': funding.get('parent_project_id'),
            'baseline_id': funding.get('baseline_source_id')}
        records = {purchase_id, issue['source_id'], line['supplier_id'], funding['budget_id']}
        records.update(funding[key] for key in ['parent_project_id', 'baseline_source_id'] if funding.get(key))
        return {'economic_line_id': economic_id, 'order_kind': kind, 'order_id': issue['order_id'],
            'issue_id': issue['id'], 'order_line_id': line.get('id') if kind == 'allocated' else None,
            'issue_kind': issue_kind, 'source_id': issue['source_id'], 'supplier_id': line['supplier_id'],
            'quantity_cap': line['quantity'], 'unit': line['unit'], 'currency': line['currency'],
            'component_caps': {key: line[key + '_amount'] for key in COMPONENTS},
            'scope': scope, 'record_ids': sorted(records), 'fact_refs': [{'kind': issue_kind, 'id': issue['id']}],
            'revision': issue['revision']}

    def _first_basis(self, c, user, basis):
        candidates = self.base.rows(c, user, basis['issue_kind'], 'order_id', basis['order_id'])
        if not candidates or min(row['revision'] for row in candidates) != 1:
            raise ConflictError('稳定经济行缺少真实首次订单发行依据。')
        first = min(candidates, key=lambda row: row['revision'])
        ref = {'kind': basis['order_kind'], 'order_id': basis['order_id'], 'issue_id': first['id']}
        if basis['order_kind'] == 'allocated':
            lines = [line for line in first['lines'] if line['allocation_id'] == basis['scope']['allocation_id']]
            if len(lines) != 1:
                raise ConflictError('订单修订改变了原稳定经济行集合。')
            ref['order_line_id'] = lines[0]['id']
        return self.order_basis(c, user, ref)

    def state(self, c, user, basis, additions=()):
        c = scope_reads(c)
        identifier = basis['economic_line_id']
        heads = self.base.rows(c, user, CAPACITY_HEADS, 'economic_line_id', identifier)
        if len(heads) > 1:
            raise ConflictError('订单累计开票授权头不唯一。')
        if heads:
            capacity = self.base.raw(c, user, CAPACITIES, heads[0]['capacity_id'])
            self.base.context(c, user, fact_refs=[(CAPACITIES, capacity['id'])])
            if capacity['economic_line_id'] != identifier or heads[0]['epoch'] != capacity['epoch']:
                raise ConflictError('订单累计开票授权版本不一致。')
        else:
            first = self._first_basis(c, user, basis)
            capacity = {'quantity_cap': first['quantity_cap'], 'component_caps': first['component_caps'],
                        'epoch': 0, 'source_issue_id': first['issue_id'], 'implicit_first_issue': True}
        uses = self.base.rows(c, user, CAPACITY_USES, 'economic_line_id', identifier)
        self.base.context(c, user, fact_refs=[(CAPACITY_USES, row['id']) for row in uses])
        uses.extend(row for row in additions if row['economic_line_id'] == identifier)
        quantity = exact_sum(Decimal(row.get('quantity') or '0').copy_negate() if row.get('direction') == 'release' else Decimal(row.get('quantity') or '0') for row in uses)
        amounts = {key: exact_sum(Decimal(row['components'].get(key, '0')).copy_negate() if row.get('direction') == 'release' else Decimal(row['components'].get(key, '0'))
                                 for row in uses) for key in COMPONENTS}
        if quantity < 0 or any(value < 0 for value in amounts.values()):
            raise ConflictError('订单累计开票消费存在无依据的过量释放。')
        remaining = {key: exact_sum([Decimal(capacity['component_caps'][key]), amounts[key].copy_negate()]) for key in COMPONENTS}
        qremaining = exact_sum([Decimal(capacity['quantity_cap']), quantity.copy_negate()])
        if qremaining < 0 or any(value < 0 for value in remaining.values()):
            raise ConflictError('累计开票数量或净税运费组成超过真实订单授权，须先批准差异。')
        return {**basis, 'epoch': capacity['epoch'], 'quantity_cap': capacity['quantity_cap'],
            'component_caps': capacity['component_caps'], 'quantity_used': rendered(quantity),
            'quantity_remaining': rendered(qremaining), 'component_used': {k: rendered(v) for k, v in amounts.items()},
            'component_remaining': {k: rendered(v) for k, v in remaining.items()}, 'capacity_id': capacity.get('id')}

    def ensure_locked(self, c, user, source, basis):
        current = self.base.rows(c, user, ECONOMIC_LINES, 'economic_line_id', basis['economic_line_id'])
        if current:
            if len(current) != 1 or any(current[0].get(key) != basis[key] for key in ['order_id', 'order_kind', 'currency', 'unit']):
                raise ConflictError('稳定订单经济行身份或单位币种不一致。')
            return current[0]
        first = self._first_basis(c, user, basis)
        return self.base.fact(c, user, ECONOMIC_LINES, basis['economic_line_id'], source,
            {'economic_line_id': basis['economic_line_id'], 'order_id': basis['order_id'], 'order_kind': basis['order_kind'],
             'currency': basis['currency'], 'unit': basis['unit'], 'purchase_id': basis['scope']['purchase_id'],
             'allocation_id': basis['scope']['allocation_id'], 'first_issue_id': first['issue_id'],
             'first_component_caps': first['component_caps'], 'first_quantity_cap': first['quantity_cap']},
            record_ids=first['record_ids'], fact_refs=first['fact_refs'], origin_ids=[basis['scope']['purchase_id']])

    def validate_change(self, c, user, body):
        basis = self.order_basis(c, user, body.order_ref)
        state = self.state(c, user, basis)
        if state['epoch'] != body.expected_epoch:
            raise ConflictError('累计开票授权版本已变化。')
        caps = {key: getattr(body, key + '_cap') for key in COMPONENTS}
        if Decimal(body.quantity_cap) < Decimal(state['quantity_used']) or Decimal(body.quantity_cap) > max(Decimal(state['quantity_used']), Decimal(basis['quantity_cap'])):
            raise ConflictError('新数量容量须保留已用且不能超真实批准订单依据。')
        for key in COMPONENTS:
            if not Decimal(state['component_used'][key]) <= Decimal(caps[key]) <= max(Decimal(state['component_used'][key]), Decimal(basis['component_caps'][key])):
                raise ConflictError('新金额组件容量须保留已用且不超真实订单依据。')
        return basis, state, caps

    def change_locked(self, c, user, source, body):
        basis, state, caps = self.validate_change(c, user, body)
        self.ensure_locked(c, user, source, basis)
        capacity = self.base.fact(c, user, CAPACITIES, stable_id(user.tenant_id, 'invoice-capacity', source['id']), source,
            {'economic_line_id': basis['economic_line_id'], 'epoch': state['epoch'] + 1,
             'previous_capacity_id': state['capacity_id'], 'source_issue_id': basis['issue_id'],
             'quantity_cap': body.quantity_cap, 'component_caps': caps},
            record_ids=basis['record_ids'], fact_refs=basis['fact_refs'], origin_ids=[basis['scope']['purchase_id']])
        heads = self.base.rows(c, user, CAPACITY_HEADS, 'economic_line_id', basis['economic_line_id'])
        values = {'economic_line_id': basis['economic_line_id'], 'capacity_id': capacity['id'], 'epoch': capacity['epoch']}
        if heads:
            self.base.store._update(c, heads[0], user, values, heads[0]['version'])
        else:
            self.base.fact(c, user, CAPACITY_HEADS, stable_id(user.tenant_id, 'invoice-capacity-head', basis['economic_line_id']), source,
                values, record_ids=basis['record_ids'], fact_refs=[{'kind': CAPACITIES, 'id': capacity['id']}],
                origin_ids=[basis['scope']['purchase_id']])
        return capacity
