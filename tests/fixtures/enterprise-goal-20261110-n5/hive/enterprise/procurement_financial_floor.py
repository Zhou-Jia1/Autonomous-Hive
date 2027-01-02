"""Component-bound economic exposure, evaluated before a financial transition.

Costs and debt are independent. Only explicit, approved coverage edges establish
their overlap; queries never infer it from equal amounts or clamp a broken edge.
"""
from decimal import Decimal
from contextlib import contextmanager
from contextvars import ContextVar

from hive.enterprise.procurement import POSTINGS, exact_sum, number, rendered
from hive.enterprise.procurement_allocation_effects import RECEIPT_BINDINGS
from hive.enterprise.procurement_finance_contract import (
    ADVANCES, COVERAGES, COVERAGE_RELEASES, COVERAGE_RESTORES,
    PAYABLES, PAYABLE_ADJUSTMENTS,
)
from hive.enterprise.records import stable_id
from hive.enterprise.revenue_base import ReadProjection
from hive.enterprise.read_scope import scope_reads
from hive.store import ConflictError

_COORDINATING = ContextVar('procurement_finance_coordinating', default=False)


@contextmanager
def coordinated_transition():
    """Internal connection-bound coordinator scope, never a client boolean."""
    token = _COORDINATING.set(True)
    try:
        yield
    finally:
        _COORDINATING.reset(token)


def evaluate_components(costs, debts, edges, advances, ceilings):
    """Pure complete-candidate validation. Input amounts are Decimals, no IO."""
    cost_used, debt_used = {}, {}
    scope_totals = {key: {'C': Decimal(0), 'D': Decimal(0), 'A': Decimal(0), 'X': Decimal(0)} for key in ceilings}
    for identifier, row in costs.items():
        if row['amount'] < 0:
            raise ConflictError('实际成本净额不能为负。')
        scope_totals[row['scope']]['C'] = exact_sum([scope_totals[row['scope']]['C'], row['amount']])
    for identifier, row in debts.items():
        if row['amount'] < 0:
            raise ConflictError('债务组件净额不能为负。')
        scope_totals[row['scope']]['D'] = exact_sum([scope_totals[row['scope']]['D'], row['amount']])
    for row in advances:
        if row['amount'] < 0:
            raise ConflictError('未核转预付款不能为负。')
        scope_totals[row['scope']]['A'] = exact_sum([scope_totals[row['scope']]['A'], row['amount']])
    for edge in edges:
        cost, debt = costs.get(edge['cost_entry_id']), debts.get((edge['payable_id'], edge['debt_component_id']))
        if cost is None or debt is None or cost['scope'] != debt['scope'] or cost['currency'] != debt['currency']:
            raise ConflictError('经济覆盖两端须是真实同资金范围和币种的成本与债务组件。')
        amount = edge['amount']
        if amount < 0:
            raise ConflictError('经济覆盖有效余额不能为负。')
        cost_used[edge['cost_entry_id']] = exact_sum([cost_used.get(edge['cost_entry_id'], Decimal(0)), amount])
        debt_key = (edge['payable_id'], edge['debt_component_id'])
        debt_used[debt_key] = exact_sum([debt_used.get(debt_key, Decimal(0)), amount])
        scope_totals[cost['scope']]['X'] = exact_sum([scope_totals[cost['scope']]['X'], amount])
    if any(amount > costs[key]['amount'] for key, amount in cost_used.items()):
        raise ConflictError('经济覆盖超过对应真实净成本，须显式批准释放或更正。')
    if any(amount > debts[key]['amount'] for key, amount in debt_used.items()):
        raise ConflictError('经济覆盖超过对应真实净债务组件，须显式批准释放或更正。')
    for scope, values in scope_totals.items():
        values['F'] = exact_sum([values['C'], values['D'], values['A'], values['X'].copy_negate()])
        values['cap'] = ceilings[scope]
        if values['F'] > ceilings[scope]:
            raise ConflictError('成本、债务及未核转预付款的金融下限超过原采购或份额批准上限。')
    return scope_totals


class FinancialFloor:
    def __init__(self, base):
        self.base, self.store = base, base.store

    @staticmethod
    def scope_key(purchase_id, allocation_id=None):
        return (purchase_id, allocation_id)

    def has_finance(self, c, user, origins):
        from hive.enterprise.procurement_finance_contract import DISCOVERY_KINDS
        kinds = ','.join("'" + kind + "'" for kind in sorted(DISCOVERY_KINDS))
        if c.execute('SELECT 1 FROM documents WHERE tenant_id=? AND kind IN (' + kinds + ') LIMIT 1', (user.tenant_id,)).fetchone() is None:
            return False
        return any(set(row.get('origin_ids', [])) & set(origins)
                   for kind in DISCOVERY_KINDS for row in self.base.rows(c, user, kind))

    def validate_existing_transition(self, c, user, origins):
        if not _COORDINATING.get() and self.has_finance(c, user, origins):
            return self.evaluate(c, user, origins)

    def scope_for_posting(self, c, user, posting_id):
        posting = self.base.raw(c, user, POSTINGS, posting_id)
        purchase = self.base.record(ReadProjection(c), user, posting['purchase_id'])
        receipt = self.base.record(ReadProjection(c), user, posting['receipt_id'])
        if receipt['values'].get('request_id') != purchase['id']:
            raise ConflictError('实际收货和原采购关联不一致。')
        _, funding = self.base.sourcing._basis(c, user, purchase, funded=True)
        bindings = self.base.rows(c, user, RECEIPT_BINDINGS, 'posting_id', posting_id)
        if len(bindings) > 1:
            raise ConflictError('实际收货的分配绑定不唯一。')
        allocation_id = bindings[0]['allocation_id'] if bindings else None
        head = self.base.allocation.head(c, user, purchase['id'])
        return {'purchase_id': purchase['id'], 'allocation_id': allocation_id,
            'coverage_kind': 'allocated' if allocation_id else 'legacy_retained' if head else 'legacy_unmanaged',
            'currency': self.base.sourcing.procurement._currency(purchase),
            'receipt_posting_id': posting_id, 'purchase_receipt_id': receipt['id'],
            'binding_id': bindings[0]['id'] if bindings else None,
            'reservation_id': funding.get('reservation_id'), 'budget_id': funding['budget_id'],
            'project_id': funding.get('parent_project_id'), 'baseline_id': funding.get('baseline_source_id')}

    def _ceilings(self, c, user, origins):
        ceilings, currencies = {}, {}
        for purchase_id in origins:
            purchase = self.base.record(ReadProjection(c), user, purchase_id)
            state = self.base.allocation.origin_state(c, user, purchase)
            head = self.base.allocation.head(c, user, purchase_id)
            key = self.scope_key(purchase_id)
            ceilings[key] = Decimal(state['balance']['retained_amount'] if head else state['effective']['budget'])
            currencies[key] = state['effective']['currency']
            for allocation_id in state['allocation_ids']:
                allocation = self.base.allocation.allocation_state(c, user, allocation_id)
                key = self.scope_key(purchase_id, allocation_id)
                ceilings[key] = Decimal(allocation['active_amount_cap']); currencies[key] = allocation['currency']
        return ceilings, currencies

    def evaluate(self, c, user, origin_ids, extra_debts=(), coverage_grants=(), cost_overrides=None,
                 advance_deltas=(), cap_overrides=None, debt_deltas=(), coverage_changes=(), extra_costs=(), purchase_caps=None):
        from hive.enterprise.project_cost import COSTS, ProjectCostService

        c = scope_reads(c)
        origins = set(origin_ids)
        self.base.context(c, user, origin_ids=origins)
        ceilings, currencies = self._ceilings(c, user, origins)
        for key, amount in (cap_overrides or {}).items():
            if key not in ceilings:
                raise ConflictError('候选资金上限不是原真实采购范围。')
            ceilings[key] = Decimal(amount)
        costs = {}
        service = ProjectCostService(self.store, self.base.materials)
        for purchase_id in origins:
            for cost in self.base.rows(c, user, COSTS, 'purchase_id', purchase_id):
                service._check_fact(c, user, cost)
                roots = self.scope_for_posting(c, user, cost['receipt_posting_id'])
                scope = self.scope_key(purchase_id, roots['allocation_id'])
                amount = service._effective_cost(c, user, cost)
                costs[cost['id']] = {'scope': scope, 'amount': Decimal((cost_overrides or {}).get(cost['id'], amount)),
                                     'currency': cost['currency']}
        for cost in extra_costs:
            scope = self.scope_key(cost['purchase_id'], cost.get('allocation_id'))
            if cost['id'] in costs or scope not in ceilings:
                raise ConflictError('候选成本重复或资金范围无效。')
            costs[cost['id']] = {'scope': scope, 'amount': Decimal(cost['amount']), 'currency': cost['currency']}
        payables = {row['id']: row for row in self.base.rows(c, user, PAYABLES) if row.get('purchase_id') in origins}
        for row in extra_debts:
            identifier = row.get('payable_id', row.get('id'))
            if not identifier or identifier in payables:
                raise ConflictError('候选债务身份重复或缺失。')
            payables[identifier] = row
        debts = {}
        for identifier, payable in payables.items():
            scope = self.scope_key(payable['purchase_id'], payable.get('allocation_id'))
            components = payable.get('components')
            if not isinstance(components, list) or not components:
                raise ConflictError('真实债务缺少明确净额、税额或费用组件。')
            if exact_sum(Decimal(row['amount']) for row in components) != Decimal(payable['amount']):
                raise ConflictError('债务组件之和与真实债务金额不一致。')
            for component in components:
                key = (identifier, component['id'])
                if key in debts or scope not in ceilings or payable['currency'] != currencies[scope]:
                    raise ConflictError('债务组件重复或原币种/资金范围不一致。')
                debts[key] = {'scope': scope, 'amount': Decimal(component['amount']), 'currency': payable['currency']}
        adjustments = [*self.base.rows(c, user, PAYABLE_ADJUSTMENTS), *debt_deltas]
        for row in adjustments:
            if row.get('payable_id') not in payables:
                continue
            key = (row['payable_id'], row['debt_component_id'])
            if key not in debts or row.get('direction') not in {'credit', 'debit'}:
                raise ConflictError('正式债务调整缺少对应真实组件或明确方向。')
            amount = Decimal(row['amount'])
            if amount < 0:
                raise ConflictError('调整金额须非负，方向单独声明。')
            debts[key]['amount'] = exact_sum([debts[key]['amount'], amount if row['direction'] == 'debit' else amount.copy_negate()])
        edges = []
        release_rows = [*self.base.rows(c, user, COVERAGE_RELEASES), *[r for r in coverage_changes if r['action'] == 'release']]
        restore_rows = [*self.base.rows(c, user, COVERAGE_RESTORES), *[r for r in coverage_changes if r['action'] == 'restore']]
        grants = [*self.base.rows(c, user, COVERAGES), *coverage_grants]
        relevant_grants = {g['id'] for g in grants if g.get('id') and g.get('payable_id') in payables}
        if any(r.get('payable_id') in payables and r.get('coverage_id') not in relevant_grants for r in release_rows):
            raise ConflictError('经济覆盖释放缺少对应真实覆盖边。')
        release_ids = {r['id']: r for r in release_rows if r.get('id')}
        for grant in grants:
            if grant.get('payable_id') not in payables:
                continue
            grant_id = grant.get('id')
            released = [r for r in release_rows if r.get('coverage_id') == grant_id] if grant_id else []
            restored = [r for r in restore_rows if r.get('release_id') in {x.get('id') for x in released}]
            for row in released:
                restores = exact_sum(Decimal(r['amount']) for r in restored if r.get('release_id') == row.get('id'))
                if restores < 0 or restores > Decimal(row['amount']):
                    raise ConflictError('经济覆盖恢复超过指定释放未恢复余额。')
            released_total = exact_sum(Decimal(r['amount']) for r in released)
            restored_total = exact_sum(Decimal(r['amount']) for r in restored)
            amount = exact_sum([Decimal(grant['amount']), released_total.copy_negate(), restored_total])
            if amount < 0 or amount > Decimal(grant['amount']):
                raise ConflictError('经济覆盖释放/恢复超过原覆盖容量。')
            edges.append({**grant, 'amount': amount})
        for row in restore_rows:
            if row.get('payable_id') in payables and row.get('release_id') not in release_ids:
                raise ConflictError('经济覆盖恢复缺少真实释放依据。')
        advance_state = {}
        from hive.enterprise.procurement_purpose_state import PurposeState
        purpose_state = PurposeState(self.base)
        for row in self.base.rows(c, user, ADVANCES):
            if row.get('purchase_id') in origins:
                advance_state[row['id']] = {'scope': self.scope_key(row['purchase_id'], row.get('allocation_id')),
                                            'amount': purpose_state.advance_remaining(c, user, row)}
        for row in advance_deltas:
            scope = self.scope_key(row['purchase_id'], row.get('allocation_id'))
            identifier = row.get('advance_id', row.get('id'))
            amount = Decimal(row['amount'])
            if not identifier or scope not in ceilings:
                raise ConflictError('预付款候选须绑定真实或明确新建的义务。')
            if identifier in advance_state:
                current = advance_state[identifier]
                if current['scope'] != scope or exact_sum([current['amount'], amount]) < 0:
                    raise ConflictError('预付核转超过该真实义务未核转余额。')
                current['amount'] = exact_sum([current['amount'], amount])
            elif amount < 0:
                raise ConflictError('未知预付款义务不能扣减金融暴露。')
            else:
                advance_state[identifier] = {'scope': scope, 'amount': amount}
        totals = evaluate_components(costs, debts, edges, list(advance_state.values()), ceilings)
        for purchase_id in origins:
            total = exact_sum(row['F'] for scope, row in totals.items() if scope[0] == purchase_id)
            effective = self.base.sourcing.effects.effective_purchase(c, user,
                self.base.record(ReadProjection(c), user, purchase_id))
            if total > Decimal((purchase_caps or {}).get(purchase_id, effective['budget'])):
                raise ConflictError('全部金融范围的下限超过原需求批准预算。')
        return {'scopes': [{'purchase_id': key[0], 'allocation_id': key[1],
                           **{name: rendered(value) for name, value in values.items()}}
                          for key, values in totals.items()], 'valid': True}

    def commit_coverages_locked(self, c, user, source, grants):
        if not grants:
            return []
        payable_rows = {g['payable_id']: self.base.raw(c, user, PAYABLES, g['payable_id']) for g in grants}
        origins = {row['purchase_id'] for row in payable_rows.values()}
        self.evaluate(c, user, origins, coverage_grants=grants)
        result = []
        for index, grant in enumerate(grants):
            payable = payable_rows[grant['payable_id']]
            identifier = stable_id(user.tenant_id, 'economic-cost-coverage', source['id'], index)
            result.append(self.base.fact(c, user, COVERAGES, identifier, source, {
                **grant, 'purchase_id': payable['purchase_id'], 'allocation_id': payable.get('allocation_id'),
                'currency': payable['currency'], 'cost_component_id': 'whole_entry',
            }, fact_refs=[(PAYABLES, payable['id']), ('enterprise_project_cost_entries', grant['cost_entry_id'])],
                origin_ids=[payable['purchase_id']]))
        return result

    def commit_coverage_changes_locked(self, c, user, source, changes, cause_refs=()):
        normalized, origins = [], set()
        for index, change in enumerate(changes):
            action = change.get('action')
            if action == 'release':
                original = self.base.raw(c, user, COVERAGES, change['coverage_id'])
            elif action == 'restore':
                release = self.base.raw(c, user, COVERAGE_RELEASES, change['release_id'])
                original = self.base.raw(c, user, COVERAGES, release['coverage_id'])
            else:
                raise ConflictError('覆盖更正须明确释放或恢复。')
            origins.add(original['purchase_id'])
            normalized.append({**change, 'id': change.get('id') or stable_id(source['id'], 'coverage-' + action, index),
                'payable_id': original['payable_id'], 'coverage_id': original['id'],
                'cost_entry_id': original['cost_entry_id'], 'purchase_id': original['purchase_id'],
                'allocation_id': original.get('allocation_id'), 'currency': original['currency']})
        self.evaluate(c, user, origins, coverage_changes=normalized)
        result = []
        for change in normalized:
            kind = COVERAGE_RELEASES if change['action'] == 'release' else COVERAGE_RESTORES
            refs = [(COVERAGES, change['coverage_id']), *cause_refs]
            if change['action'] == 'restore': refs.append((COVERAGE_RELEASES, change['release_id']))
            values = {key: value for key, value in change.items() if key != 'id'}
            result.append(self.base.fact(c, user, kind, change['id'], source, values,
                fact_refs=refs, origin_ids=[change['purchase_id']]))
        return result
