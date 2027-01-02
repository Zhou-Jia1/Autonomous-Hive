"""Approved, connection-bound cost and economic-coverage corrections."""
from decimal import Decimal
from typing import Literal

from fastapi import Depends
from pydantic import Field, StrictStr, model_validator

from hive.enterprise.procurement_finance_contract import COMMANDS, COVERAGES, COVERAGE_RELEASES, PREFIX
from hive.enterprise.procurement import exact_sum
from hive.enterprise.procurement_financial_floor import FinancialFloor, coordinated_transition
from hive.enterprise.procurement_invoice_models import ApplyCommand, CreateCommand, Amount, Identifier
from hive.enterprise.procurement_operations_models import ApplyCostAdjustment, ReverseCostAdjustment
from hive.enterprise.procurement_operations import ProcurementOperationsService
from hive.enterprise.project_cost import COSTS, ProjectCostService
from hive.enterprise.project_cost_models import ReverseCost
from hive.enterprise.procurement_effects import ADJUSTMENTS
from hive.enterprise.procurement_settlement_base import SettlementBase
from hive.enterprise.records import Contract, RECORDS, stable_id
from hive.enterprise.revenue_base import ReadProjection
from hive.enterprise.read_scope import scope_reads
from hive.store import AccessError, ConflictError


class CoverageChange(Contract):
    action: Literal['release', 'restore']
    coverage_id: Identifier | None = None
    release_id: Identifier | None = None
    amount: Amount

    @model_validator(mode='after')
    def reference(self):
        if (self.action == 'release' and (not self.coverage_id or self.release_id)
                or self.action == 'restore' and (not self.release_id or self.coverage_id)):
            raise ValueError('覆盖释放或恢复须指向对应真实原事实。')
        return self


class CreateEconomicTransition(CreateCommand):
    anchor_id: Identifier
    operation: Literal['cost_credit', 'cost_credit_reverse', 'cost_reverse', 'coverage_only']
    target_id: Identifier
    kernel_request: dict = Field(default_factory=dict)
    coverage_changes: list[CoverageChange] = Field(default_factory=list, max_length=200)

    @model_validator(mode='after')
    def kernel(self):
        if self.operation == 'coverage_only':
            if self.kernel_request or not self.coverage_changes:
                raise ValueError('仅覆盖更正须明确变化且不包含成本操作。')
        else:
            model = {'cost_credit': ApplyCostAdjustment, 'cost_credit_reverse': ReverseCostAdjustment,
                     'cost_reverse': ReverseCost}[self.operation]
            self.kernel_request = model.model_validate(self.kernel_request).model_dump()
        return self


class ProcurementEconomicTransitions:
    def __init__(self, store, materials=None):
        self.store, self.base = store, SettlementBase(store, materials)
        self.floor = FinancialFloor(self.base)
        self.operations = ProcurementOperationsService(store, self.base.materials)
        self.costs = ProjectCostService(store, self.base.materials)

    def _basis(self, c, user, operation, target):
        refs, records = [], set()
        if operation == 'cost_credit':
            source = self.operations._source(c, user, target, 'purchase_cost_adjustment')
            cost = self.base.raw(c, user, COSTS, source['values']['cost_entry_id'])
            records.add(source['id']); delta = Decimal(source['values']['amount']).copy_negate()
        elif operation == 'cost_credit_reverse':
            adjustment = self.base.raw(c, user, ADJUSTMENTS, target)
            refs.append((ADJUSTMENTS, target))
            cost = self.base.raw(c, user, COSTS, adjustment['cost_entry_id'])
            delta = Decimal(adjustment['amount'])
        elif operation == 'cost_reverse':
            cost = self.base.raw(c, user, COSTS, target); delta = None
        else:
            coverage = self.base.raw(c, user, COVERAGES, target)
            refs.append((COVERAGES, target))
            cost = self.base.raw(c, user, COSTS, coverage['cost_entry_id']); delta = Decimal(0)
        self.costs._check_fact(c, user, cost)
        current = self.costs._effective_cost(c, user, cost)
        if not self.costs._active(c, user, cost):
            raise ConflictError('实际成本已冲销，不能再次执行经济更正。')
        refs.append((COSTS, cost['id'])); records.update(cost['snapshots'])
        after = Decimal(0) if delta is None else exact_sum([current, delta])
        if after < 0 or after > Decimal(cost['amount']):
            raise ConflictError('成本候选超出原真实成本与有效贷项范围。')
        return cost, current, after, refs, records

    def _changes(self, c, user, source_id, changes):
        output, refs = [], []
        for index, raw in enumerate(changes):
            value = raw.model_dump() if hasattr(raw, 'model_dump') else raw
            if value['action'] == 'release':
                coverage = self.base.raw(c, user, COVERAGES, value['coverage_id'])
            else:
                release = self.base.raw(c, user, COVERAGE_RELEASES, value['release_id'])
                refs.append((COVERAGE_RELEASES, release['id']))
                coverage = self.base.raw(c, user, COVERAGES, release['coverage_id'])
            refs.append((COVERAGES, coverage['id']))
            output.append({**value, 'id': stable_id(source_id, 'coverage-' + value['action'], index),
                           'coverage_id': coverage['id'], 'payable_id': coverage['payable_id']})
        return output, refs

    def _kernel_state(self, c, user, data, cost):
        """The action preview and apply share current write/version checks."""
        project = self.base.record(ReadProjection(c), user, cost['project_id'], write=True)
        purchase = self.base.record(ReadProjection(c), user, cost['purchase_id'], write=True)
        operation, kernel = data['operation'], data['kernel_request']
        if operation == 'cost_credit':
            target = self.base.record(ReadProjection(c), user, data['target_id'], write=True)
            self.base.version(target, kernel['version'])
            self.base.version(project, kernel['project_version'])
            self.base.version(purchase, kernel['purchase_version'])
        elif operation == 'cost_credit_reverse':
            self.base.version(project, kernel['version'])
            self.base.version(purchase, kernel['purchase_version'])
        elif operation == 'cost_reverse':
            self.base.version(project, kernel['version'])

    def create(self, user, request):
        body = CreateEconomicTransition.model_validate(request)
        fingerprint = stable_id(body.model_dump())
        with self.store._transaction() as c:
            user = self.base.admit(c, user)
            command_id, old = self.base.command(c, user, 'economic_transition_create', body.idempotency_key)
            replay = self.base.replay(c, user, old, fingerprint)
            if replay: return replay
            source_id = stable_id(user.tenant_id, 'procurement-finance-source', command_id)
            cost, current, after, refs, records = self._basis(c, user, body.operation, body.target_id)
            changes, change_refs = self._changes(c, user, source_id, body.coverage_changes)
            origins = [cost['purchase_id']]
            ids = self.base.context(c, user, record_ids={body.anchor_id, *records}, fact_refs=[*refs, *change_refs], origin_ids=origins)
            locked = self.base.lock(c, user, ids, {body.anchor_id, *origins}, origins)
            self.floor.evaluate(c, user, origins, cost_overrides={cost['id']: after}, coverage_changes=changes)
            data = {**body.model_dump(exclude={'reason', 'idempotency_key', 'extra_values'}),
                    'net_cost_at_create': str(current), 'cost_entry_id': cost['id'], 'purchase_id': cost['purchase_id']}
            data['kernel_request'] = {**data['kernel_request'], 'idempotency_key': stable_id(source_id, 'nested-cost-command')} if body.operation != 'coverage_only' else {}
            source = self.base.make_source(c, user, 'purchase_economic_coverage_source', locked[body.anchor_id],
                data, body.reason, command_id, record_ids=records | set(origins), fact_refs=[*refs, *change_refs],
                fingerprint=fingerprint, extra_values=body.extra_values)
            self.base.save_command(c, user, command_id, fingerprint, 'economic_transition_create', source,
                RECORDS, source['id'], record_ids=records, fact_refs=[*refs, *change_refs], origin_ids=origins,
                anchor_ids=[body.anchor_id, body.target_id], generated=True)
            return {'record': self.base.present(c, user, source), 'result': self.base.present(c, user, source), 'replayed': False}

    def apply(self, user, source_id, request):
        body = ApplyCommand.model_validate(request); fingerprint = stable_id(source_id, body.model_dump())
        with self.store._transaction() as c:
            user = self.base.admit(c, user)
            command_id, old = self.base.command(c, user, 'economic_transition_apply', body.idempotency_key)
            replay = self.base.replay(c, user, old, fingerprint)
            if replay: return replay
            source = self.base.record(ReadProjection(c), user, source_id)
            data = self.base.approved(c, user, source, 'purchase_economic_coverage_source')
            self.base.material(c, user, source, body.material_id)
            cost, current, after, refs, records = self._basis(c, user, data['operation'], data['target_id'])
            if str(current) != data['net_cost_at_create']:
                raise ConflictError('实际成本净额已变化，须重新生成并批准经济更正。')
            kernel = data['kernel_request']
            if data['operation'] in {'cost_credit', 'cost_credit_reverse'}:
                action = 'adjustment_apply' if data['operation'] == 'cost_credit' else 'adjustment_reverse'
                self.operations._command(c, user, action, kernel['idempotency_key'])
            elif data['operation'] == 'cost_reverse':
                nested_fingerprint = stable_id(data['target_id'], ReverseCost.model_validate(kernel).model_dump())
                self.costs._command(c, user, 'reverse', kernel['idempotency_key'], nested_fingerprint)
            changes, change_refs = self._changes(c, user, source_id, data['coverage_changes'])
            origins = [cost['purchase_id']]
            ids = self.base.context(c, user, record_ids={source_id, *records}, fact_refs=[*refs, *change_refs], origin_ids=origins)
            locked = self.base.lock(c, user, ids, {source_id, *origins, cost['project_id']}, origins)
            source = locked[source_id]
            self.base.version(source, body.version)
            if any(r.get('action') == 'economic_transition_apply'
                   for r in self.base.rows(c, user, COMMANDS, 'source_id', source_id)):
                raise ConflictError('该经济更正已生效，请恢复原请求。')
            self._kernel_state(c, user, data, cost)
            self.floor.evaluate(c, user, origins, cost_overrides={cost['id']: after}, coverage_changes=changes)
            with coordinated_transition():
                if data['operation'] == 'cost_credit':
                    result = self.operations.apply_cost_adjustment_locked(c, user, data['target_id'], kernel)
                elif data['operation'] == 'cost_credit_reverse':
                    result = self.operations.reverse_cost_adjustment_locked(c, user, data['target_id'], kernel)
                elif data['operation'] == 'cost_reverse':
                    result = self.costs.reverse_locked(c, user, data['target_id'], kernel)
                else:
                    result = None
            label = {'cost_credit': 'adjustment', 'cost_credit_reverse': 'reversal', 'cost_reverse': 'reversal'}.get(data['operation'])
            operation_kind = {'cost_credit': ADJUSTMENTS, 'cost_credit_reverse': 'enterprise_procurement_adjustment_reversals',
                              'cost_reverse': 'enterprise_project_cost_reversals'}.get(data['operation'])
            cause_refs = [(operation_kind, result[label]['id'])] if result is not None else []
            changed = self.floor.commit_coverage_changes_locked(c, user, source, changes, cause_refs)
            self.floor.evaluate(c, user, origins)
            # The result pointer is an immutable correction edge, or the actual
            # legacy result when an approved uncovered restoration has no edge.
            if changed:
                result_kind, result_id = changed[0]['kind'], changed[0]['id']
            else:
                result_kind = operation_kind
                result_id = result[label]['id']
            self.base.mark_effective(c, user, source)
            self.base.save_command(c, user, command_id, fingerprint, 'economic_transition_apply', source,
                result_kind, result_id, record_ids=records, fact_refs=refs, origin_ids=origins, anchor_ids=[data['target_id']])
            result_fact = self.base.view(self.base.raw(c, user, result_kind, result_id))
            return {'record': self.base.present(c, user, source), 'result': result_fact, 'result_kind': result_kind,
                    'operation_result': result, 'coverage_changes': [self.base.view(r) for r in changed],
                    'financial_floor': self.floor.evaluate(c, user, origins), 'replayed': False}

    def source_actions(self, c, user, source):
        if source.get('object_key') != 'purchase_economic_coverage_source': return {'actions': {}}
        allowed, reason = False, ''
        try:
            self.base.record(ReadProjection(c), user, source['id'], write=True)
            data = self.base.approved(c, user, source)
            self.base.verify_materials(c, user, source)
            cost, current, after, _, _ = self._basis(c, user, data['operation'], data['target_id'])
            if str(current) != data['net_cost_at_create']:
                raise ConflictError('实际成本净额已变化，须重新生成并批准经济更正。')
            self._kernel_state(c, user, data, cost)
            changes, _ = self._changes(c, user, source['id'], data['coverage_changes'])
            self.floor.evaluate(c, user, [cost['purchase_id']], cost_overrides={cost['id']: after}, coverage_changes=changes)
            allowed = not any(r.get('action') == 'economic_transition_apply' for r in self.base.rows(c, user, COMMANDS, 'source_id', source['id']))
        except (ValueError, AccessError) as error: reason = str(error)
        return {'actions': {'economic_transition_apply': allowed}, 'action_reasons': {'economic_transition_apply': reason}}

    def options(self, user, anchor):
        with self.store._read_snapshot() as c:
            user = self.base.admit(c, user)
            c = scope_reads(c)
            record, resolved = self.base.resolve(c, user, anchor)
            ids = self.base.context(c, user, record_ids=[record['id']])
            records = [self.base.record(ReadProjection(c), user, identifier) for identifier in sorted(ids)]
            origins = {r['id'] for r in records if r['object_key'] == 'purchase_request'}
            def facts(kind):
                result = []
                for row in self.base.rows(c, user, kind):
                    if row.get('purchase_id') not in origins: continue
                    self.base.context(c, user, fact_refs=[(kind, row['id'])])
                    result.append(self.base.view(row))
                return result
            costs = []
            for row in self.base.rows(c, user, COSTS):
                if row.get('purchase_id') not in origins: continue
                self.costs._check_fact(c, user, row)
                costs.append({**self.base.view(row), 'current_amount': str(self.costs._effective_cost(c, user, row))})
            writable = False
            for identifier in origins:
                try:
                    self.base.record(ReadProjection(c), user, identifier, write=True)
                    writable = True
                except AccessError: pass
            return {'record': self.base.present(c, user, record), 'anchor': resolved,
                'records': [{key: r[key] for key in ['id', 'version', 'title', 'object_key']} for r in records],
                'costs': costs, 'adjustments': facts(ADJUSTMENTS), 'coverages': facts(COVERAGES),
                'coverage_releases': facts(COVERAGE_RELEASES),
                'actions': {'economic_transition_create': writable},
                'action_reasons': {} if writable else {'economic_transition_create': '当前没有原需求办理权限。'}}


def install_procurement_economic_transition_routes(app, store, principal, materials=None):
    service = ProcurementEconomicTransitions(store, materials)
    @app.get(PREFIX + '/economic-options')
    def options(anchor: str, user=Depends(principal)): return service.options(user, anchor)
    @app.post(PREFIX + '/economic-transitions')
    def create(body: CreateEconomicTransition, user=Depends(principal)): return service.create(user, body)
    @app.post(PREFIX + '/economic-transitions/{source_id}/apply')
    def apply(source_id: str, body: ApplyCommand, user=Depends(principal)): return service.apply(user, source_id, body)
    return service
