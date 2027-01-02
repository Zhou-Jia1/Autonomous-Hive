"""Order-scoped actual delivery metrics and append-only internal opinions."""
from decimal import Decimal, localcontext

from hive.enterprise.procurement import POSTINGS, exact_sum, number, rendered
from hive.enterprise.procurement_allocation_effects import ORDER_ISSUES, RECEIPT_BINDINGS
from hive.enterprise.procurement_effects import RETURNS, ProcurementEffects
from hive.enterprise.procurement_time import local_day, validate_as_of
from hive.enterprise.records import current_user, stable_id
from hive.enterprise.revenue_base import ReadProjection
from hive.enterprise.supplier_governance_contract import PERFORMANCE_REVIEWS, PERFORMANCES
from hive.enterprise.supplier_identity import audience, prepared
from hive.enterprise.supplier_state import current, today
from hive.store import AccessError, ConflictError, Principal


def ratio(numerator, denominator):
    if not denominator:
        return None
    with localcontext() as context:
        context.prec = 100
        return rendered((numerator / denominator).quantize(Decimal('0.000001')))


def recorded(row, at):
    return local_day({'recorded_at': row.get('recorded_at') or row.get('posted_at') or row.get('created_at')}) <= at


class SupplierPerformanceService:
    def __init__(self, state):
        self.state, self.base = state, state.base

    def _reviewers(self, c, user, identifiers):
        if not identifiers or len(set(identifiers)) != len(identifiers):
            raise ValueError('须明确不重复的实际内部评审人。')
        for identifier in identifiers:
            try:
                current_user(self.base.store, ReadProjection(c), Principal(identifier, user.tenant_id, '', ''))
            except AccessError:
                raise AccessError('评审人须为当前团队有效成员。') from None

    def _lineage(self, c, user, kind, issue, selected, at):
        lineage, refs, cursor, seen = [], [], issue, set()
        while cursor:
            if cursor['id'] in seen:
                raise ConflictError('订单历史存在环路。')
            seen.add(cursor['id'])
            self.base.context(c, user, fact_refs=[(kind, cursor['id'])])
            refs.append((kind, cursor['id']))
            if kind != ORDER_ISSUES:
                from hive.enterprise.procurement_sourcing import ORDER_FIELDS
                source = self.base.record(c, user, cursor['source_id'])
                keys = (*ORDER_FIELDS, 'purchase_id', 'supplier_id', 'selected_quote_id', 'previous_issue_id')
                if (any(cursor.get(key) != source['values'].get(key) for key in keys)
                        or cursor['order_id'] != stable_id(user.tenant_id, 'purchase-order', source['values']['purchase_id'])):
                    raise ConflictError('单笔订单发行事实与实际批准原来源不一致。')
            if cursor['order_id'] != issue['order_id']:
                raise ConflictError('正式订单历史不能跨订单。')
            if cursor['supplier_id'] != issue['supplier_id']:
                break
            line = cursor
            if kind == ORDER_ISSUES:
                matches = [row for row in cursor['lines'] if row['allocation_id'] == selected['allocation_id']]
                if len(matches) != 1:
                    raise ConflictError('历史订单缺少唯一稳定份额行。')
                line = matches[0]
            if any(line[key] != selected[key] for key in ('purchase_id', 'unit', 'currency')):
                raise ConflictError('同一履约评价不能跨原需求、数量单位或币种。')
            if not recorded(cursor, at) or cursor['issue_date'] > at:
                raise ConflictError('评价日尚无该实际订单版次，不能借后来的记录回填。')
            lineage.append((cursor, line))
            previous = cursor.get('previous_issue_id')
            cursor = self.base.raw(c, user, kind, previous) if previous else None
        return lineage, refs

    def _posting(self, c, user, posting):
        from hive.enterprise.procurement_sourcing import ProcurementSourcingService
        self.base.context(c, user, fact_refs=[(POSTINGS, posting['id'])])
        receipt = ProcurementSourcingService(self.base.store, self.base.materials).operations._source(
            c, user, posting['receipt_id'], 'purchase_receipt')
        values = receipt['values']
        if (values['request_id'] != posting['purchase_id']
                or number(values['accepted_quantity'], '原合格量') != Decimal(posting['accepted_quantity'])
                or number(values.get('rejected_quantity', 0), '原拒收量') != Decimal(posting['rejected_quantity'])
                or any(values.get(key) != posting.get(key) for key in ('received_date', 'evidence'))):
            raise ConflictError('实际验收登记与原批准资料不一致。')
        return receipt

    def metrics(self, c, user, order_kind, issue_id, order_line_id=None, at=None):
        """Kernel receives an already admitted connection; it never creates a cache.

        The facade admits before an optional write-free scope. Writers pass their
        uncached transaction. Current and first references remain authoritative.
        """
        from hive.enterprise.procurement_finance_contract import LEGACY_LINKS
        from hive.enterprise.procurement_settlement_base import SettlementBase
        from hive.enterprise.procurement_sourcing import ISSUES
        at = today() if at is None else at
        validate_as_of(at)
        if at > today():
            raise ValueError('不能把未来履约当作已发生事实。')
        if order_kind not in {'legacy', 'allocated'} or (order_kind == 'allocated') != bool(order_line_id):
            raise ValueError('须明确单笔订单版次，或批次订单版次及其实际行。')
        kind = ISSUES if order_kind == 'legacy' else ORDER_ISSUES
        issue = self.base.raw(c, user, kind, issue_id)
        self.base.context(c, user, fact_refs=[(kind, issue_id)])
        selected = issue
        if order_kind == 'allocated':
            lines = [row for row in issue['lines'] if row['id'] == order_line_id]
            if len(lines) != 1:
                raise ValueError('请选择该实际发行订单中的真实行。')
            selected = lines[0]
        lineage, refs = self._lineage(c, user, kind, issue, selected, at)
        by_issue = {row['id']: (row, line) for row, line in lineage}
        records = {row['source_id'] for row, _ in lineage}
        purchase_id, unit = selected['purchase_id'], selected['unit']
        records.update((purchase_id, issue['supplier_id']))
        quantity = Decimal(selected['quantity'])
        original_deadline, deadline = lineage[-1][1]['delivery_date'], selected['delivery_date']
        receipt_rows, unknown = {}, []

        def add(posting, accepted, rejected, reference):
            if posting['purchase_id'] != purchase_id or posting.get('unit') != unit:
                raise ConflictError('验收须属于原需求和同一数量单位。')
            self._posting(c, user, posting)
            if not recorded(posting, at) or posting['received_date'] > at:
                return
            row = receipt_rows.setdefault(posting['id'], {'posting': posting, 'accepted': [], 'rejected': []})
            row['accepted'].append(accepted)
            row['rejected'].append(rejected)
            records.add(posting['receipt_id'])
            refs.extend((reference, (POSTINGS, posting['id'])))

        if order_kind == 'allocated':
            from hive.enterprise.procurement_batch_receipts import ProcurementBatchReceiptService
            receipts = ProcurementBatchReceiptService(self.base.store, self.base.materials)
            for binding in self.base.rows(c, user, RECEIPT_BINDINGS, 'order_id', issue['order_id']):
                if binding['allocation_id'] != selected['allocation_id'] or binding['issue_id'] not in by_issue:
                    continue
                old_line = by_issue[binding['issue_id']][1]
                if binding['order_line_id'] != old_line['id'] or binding['purchase_id'] != purchase_id:
                    raise ConflictError('验收绑定不是该正式订单版次的稳定份额行。')
                posting = receipts.check_binding(c, user, binding)
                add(posting, Decimal(posting['accepted_quantity']), Decimal(posting['rejected_quantity']),
                    (RECEIPT_BINDINGS, binding['id']))
        else:
            finance = SettlementBase(self.base.store, self.base.materials)
            def validate_link(link):
                finance.context(c, user, fact_refs=[(LEGACY_LINKS, link['id'])])
                source = finance.record(ReadProjection(c), user, link['source_id'])
                approved = finance.approved(c, user, source, 'purchase_legacy_receipt_link')
                if any(link.get(key) != value for key, value in approved.items()):
                    raise ConflictError('旧验收正式关联与原人工批准内容不一致。')
            for link in self.base.rows(c, user, LEGACY_LINKS, 'order_id', issue['order_id']):
                if link['issue_id'] not in by_issue or not recorded(link, at):
                    continue
                validate_link(link)
                if link['purchase_id'] != purchase_id or link['unit'] != unit:
                    raise ConflictError('旧履约关联与正式订单原需求或单位不一致。')
                posting = self.base.raw(c, user, POSTINGS, link['posting_id'])
                add(posting, Decimal(link['quantity']), Decimal(0), (LEGACY_LINKS, link['id']))
            for posting in self.base.rows(c, user, POSTINGS, 'purchase_id', purchase_id):
                if not recorded(posting, at) or posting['received_date'] > at:
                    continue
                self._posting(c, user, posting)
                explicit = [row for row in self.base.rows(c, user, LEGACY_LINKS, 'posting_id', posting['id'])
                            if recorded(row, at)]
                for link in explicit:
                    validate_link(link)
                bindings = self.base.rows(c, user, RECEIPT_BINDINGS, 'posting_id', posting['id'])
                for binding in bindings:
                    self.base.context(c, user, fact_refs=[(RECEIPT_BINDINGS, binding['id'])])
                if not bindings and (not explicit or exact_sum(Decimal(r['quantity']) for r in explicit)
                                     < Decimal(posting['accepted_quantity'])):
                    unknown.append(posting['id'])
                    records.add(posting['receipt_id'])
                    refs.append((POSTINGS, posting['id']))

        effects = ProcurementEffects(self.base.store, self.base.materials)
        all_returns = effects.validated_facts(c, user, purchase_id)[RETURNS]
        totals = {key: [] for key in ('accepted', 'rejected', 'returned', 'net', 'timely', 'gross_timely', 'revised')}
        events, unassigned_returns, partial_inspections = [], [], []
        for row in receipt_rows.values():
            posting = row['posting']
            accepted, original_accepted = exact_sum(row['accepted']), Decimal(posting['accepted_quantity'])
            if accepted > original_accepted:
                raise ConflictError('订单关联数量超过原实际合格验收，不能重复计量。')
            returned = [r for r in all_returns if r['posting_id'] == posting['id']
                        and recorded(r, at) and r['returned_date'] <= at]
            for fact in returned:
                self.base.context(c, user, fact_refs=[(RETURNS, fact['id'])])
                source = self.base.record(c, user, fact['source_id'])
                if fact['unit'] != unit or Decimal(source['values']['quantity']) != Decimal(fact['quantity']):
                    raise ConflictError('确认退货与原批准数量或计量单位不一致。')
            returned_total = exact_sum(Decimal(r['quantity']) for r in returned)
            if returned_total > original_accepted:
                raise ConflictError('确认退货超过原合格验收，不允许截断掩盖。')
            ambiguous = order_kind == 'legacy' and accepted != original_accepted and bool(returned)
            if ambiguous:
                unassigned_returns.extend(r['id'] for r in returned)
            actual_return = Decimal(0) if ambiguous else returned_total
            deducted = returned_total if ambiguous else actual_return
            net = exact_sum([accepted, deducted.copy_negate()])
            if ambiguous:
                net = max(Decimal(0), net)
            bad = exact_sum(row['rejected'])
            if order_kind == 'legacy':
                if accepted == original_accepted:
                    bad = Decimal(posting['rejected_quantity'])
                elif Decimal(posting['rejected_quantity']):
                    partial_inspections.append(posting['id'])
            for name, value in (('accepted', accepted), ('rejected', bad), ('returned', actual_return), ('net', net)):
                totals[name].append(value)
            if posting['received_date'] <= original_deadline:
                totals['timely'].append(net)
                totals['gross_timely'].append(accepted)
            if posting['received_date'] <= deadline:
                totals['revised'].append(net)
            events.append({'posting_id': posting['id'], 'receipt_id': posting['receipt_id'],
                'received_date': posting['received_date'], 'accepted_quantity': rendered(accepted),
                'rejected_quantity': rendered(bad), 'confirmed_return_quantity': None if ambiguous else rendered(actual_return),
                'net_accepted_quantity': rendered(net), 'net_is_lower_bound': ambiguous,
                'return_ids': [r['id'] for r in returned]})
            refs.extend((RETURNS, r['id']) for r in returned)
        sums = {key: exact_sum(values) for key, values in totals.items()}
        if quantity <= 0 or sums['net'] > quantity:
            raise ConflictError('实际净验收超过所选正式订单数量，不能用截断掩盖。')
        complete = not (unknown or unassigned_returns or partial_inspections)
        inspected = exact_sum([sums['accepted'], sums['rejected']])
        coverage = {'status': 'complete_explicit' if complete else 'insufficient_unattributed',
            'basis': 'actual_binding_or_formal_legacy_link_only', 'unattributed_posting_ids': sorted(unknown),
            'unattributed_return_ids': sorted(unassigned_returns), 'partial_inspection_posting_ids': sorted(partial_inspections),
            'meaning': '仅已记录、可核验且明确归属于所选订单历史的本地数量，不推断供应商全局实物状态。'}
        return {'supplier_id': issue['supplier_id'], 'order_id': issue['order_id'], 'issue_id': issue_id,
            'order_kind': order_kind, 'order_line_id': order_line_id,
            'stable_order_line_id': selected.get('allocation_id'), 'purchase_id': purchase_id,
            'ordered_quantity': rendered(quantity), 'unit': unit, 'currency': selected['currency'],
            'original_delivery_date': original_deadline, 'evaluated_delivery_date': deadline,
            'gross_accepted_quantity': rendered(sums['accepted']), 'rejected_quantity': rendered(sums['rejected']),
            'confirmed_return_quantity': rendered(sums['returned']), 'net_accepted_quantity': rendered(sums['net']),
            'on_time_accepted_quantity': rendered(sums['timely']),
            'gross_on_time_accepted_quantity': rendered(sums['gross_timely']),
            'formally_revised_on_time_quantity': rendered(sums['revised']),
            'remaining_quantity': rendered(max(Decimal(0), exact_sum([quantity, sums['net'].copy_negate()]))),
            'remaining_quantity_is_upper_bound': not complete, 'net_accepted_quantity_is_lower_bound': bool(unassigned_returns),
            'on_time_order_ratio': ratio(min(sums['timely'], quantity), quantity) if complete else None,
            'rejection_inspection_ratio': ratio(sums['rejected'], inspected) if complete else None,
            'return_accepted_ratio': ratio(sums['returned'], sums['accepted']) if complete else None,
            'denominators': {'on_time_order_ratio': rendered(quantity), 'rejection_inspection_ratio': rendered(inspected),
                             'return_accepted_ratio': rendered(sums['accepted'])},
            'measurement': {'timely': 'retained_net_units_by_original_promise',
                'inspection': 'all_attributed_inspection_attempt_units', 'amounts_aggregated': False},
            'rule_version': 'actual_delivery_v1', 'rate_decimal_places': 6,
            'coverage': coverage, 'coverage_basis': coverage['basis'], 'events': events,
            'order_revision_ids': [r['id'] for r, _ in lineage],
            'delivery_requirements': [{'issue_id': r['id'], 'delivery_date': line['delivery_date'],
                'ordered_quantity': line['quantity'], 'recorded_at': r['recorded_at']} for r, line in reversed(lineage)],
            'as_of': at, 'business_timezone': 'Asia/Shanghai',
            'boundary': {'supplier_acceptance': 'not_connected', 'bank': 'not_connected', 'accounting': 'not_connected'},
            '_record_ids': records, '_fact_refs': sorted(set(refs))}

    def prepare(self, c, user, data, scope):
        self._reviewers(c, user, data.reviewer_user_ids)
        if data.operation == 'performance_review':
            original = self.state.basis(c, user, PERFORMANCES, data.performance_id)
            supplier = self.state.supplier(c, user, original['supplier_id'])
            audience(scope, [supplier])
            if data.dimension != original['dimension']:
                raise ConflictError('异议或更正须明确原评价维度，其他维度应另建评价。')
            head = current(self.state.events(c, user, PERFORMANCE_REVIEWS, 'performance_id', original['id']), 'previous_review_id')
            self.state.require_predecessor(head, data.previous_review_id, '评价复核')
            if data.score is not None and not 0 <= Decimal(data.score) <= 100:
                raise ValueError('复核评分范围为0至100。')
            refs = [(PERFORMANCES, original['id'])] + ([(PERFORMANCE_REVIEWS, head['id'])] if head else [])
            return prepared([supplier['id']], refs, [supplier['id']],
                {'supplier_name': supplier['values'].get('company_name', supplier['title']),
                 'review_type': data.review_type, 'original_opinion': original['opinion'],
                 'submission': '内部人员实际意见；未冒认外部供应商认证'},
                {'supplier_id': supplier['id'], 'original_rule_version': original['rule_version'],
                 'original_metrics_unchanged': True})
        supplier = self.state.supplier(c, user, data.supplier_id)
        audience(scope, [supplier])
        result = self.metrics(c, user, data.order_kind, data.issue_id, data.order_line_id, data.evaluation_date)
        if result['supplier_id'] != supplier['id']:
            raise ConflictError('评价供应商须与实际发行订单保持一致。')
        records, refs = result.pop('_record_ids'), result.pop('_fact_refs')
        records.add(supplier['id'])
        issue_kind = ORDER_ISSUES if data.order_kind == 'allocated' else 'enterprise_purchase_order_issues'
        return prepared(records, refs, [supplier['id']],
            {'supplier_name': supplier['values'].get('company_name', supplier['title']),
             'order_number': self.base.raw(c, user, issue_kind, data.issue_id)['order_number'],
             'original_delivery_date': result['original_delivery_date'], 'metrics': result,
             'opinion_separate_from_metrics': True}, {'metrics': result, 'supplier_id': supplier['id']})

    def apply(self, c, user, source, data, ready, material):
        kind = PERFORMANCES if data.operation == 'performance' else PERFORMANCE_REVIEWS
        _, actors = self.base.approved(c, user, source)
        original = self.base.first(c, user, source)
        subjective = {'rule_version': 'manual_dimension_score_v1', 'dimension': data.dimension,
            'score': data.score, 'opinion': data.opinion, 'actual_reviewers': actors,
            'weight_version': 'not_aggregated', 'weight': None, 'aggregate_score_applied': False}
        result = self.base.fact(c, user, kind, stable_id(source['id'], data.operation), source,
            {**data.model_dump(), **ready['computed'], 'actual_reviewers': actors,
             'subjective_assessment': subjective,
             'opinion_submitted_by': original['owner_id'], 'external_supplier_authentication': 'not_connected',
             'display': ready['display']}, ready['record_ids'], ready['fact_refs'], material)
        return kind, result
