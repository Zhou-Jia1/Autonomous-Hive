"""Real per-origin receipt drafts and atomic multi-line posting in one connection."""
import math
from decimal import Decimal

from fastapi import Depends

from hive.enterprise.procurement import POSTINGS, number, rendered
from hive.enterprise.procurement_lot_models import PrepareReceiptBatch, PostReceiptBatch
from hive.enterprise.procurement_lot_orders import ProcurementLotService
from hive.enterprise.records import HISTORY, RECORDS, stable_id
from hive.enterprise.revenue_base import ReadProjection
from hive.store import ConflictError, NotFoundError


class ProcurementBatchReceiptService:
    def __init__(self, store, materials=None):
        self.store = store
        self.orders = ProcurementLotService(store, materials)
        self.planning = self.orders.planning
        self.effects = self.orders.effects
        self.sourcing = self.orders.sourcing
        self.materials = self.orders.materials
        self.records = self.orders.records

    @staticmethod
    def _schema_quantity(field, value):
        expected = number(value, '本次验收数量')
        if field['type'] == 'decimal':
            return value
        if field['type'] not in {'number', 'integer'}:
            raise ConflictError('当前原验收数量字段不支持数值，请先正常发布对应Schema。')
        numeric = float(expected)
        if not math.isfinite(numeric) or number(numeric, '旧数量JSON number回读') != expected:
            raise ValueError('旧验收数量类型不能安全表示本次精确数量。')
        result = int(expected) if expected == expected.to_integral_value() else numeric
        if field['type'] == 'integer' and not isinstance(result, int):
            raise ValueError('整数验收字段不能保存小数数量。')
        if number(result, '旧验收数量回读') != expected:
            raise ValueError('旧number验收Schema不能无损表示本次数量，请显式发布decimal数量字段。')
        return result

    def _new_receipt(self, c, user, purchase, schema, values, identifier):
        candidate = {'tenant_id': user.tenant_id, 'owner_id': user.user_id, 'scope': purchase['scope'],
                     'object_key': 'purchase_receipt', '_creating': True, 'schema_snapshot': schema['fields'], 'values': {}}
        self.records.policy.values(ReadProjection(c), user, candidate, values, creating=True)
        self.records._validate(ReadProjection(c), user, schema, values)
        for field in schema['fields']:
            reference = values.get(field['key']) if field.get('reference_key') else None
            if reference:
                target = self.sourcing._record(ReadProjection(c), user, reference)
                self.sourcing.procurement._reference(purchase, target)
        row = self.store._create(c, RECORDS, {
            'object_key': 'purchase_receipt', 'title': '批次验收 · ' + purchase['title'], 'values': values,
            'schema_revision': schema['revision'], 'schema_snapshot': schema['fields'], 'status': 'draft',
            'active_process_id': None,
        }, user, purchase['scope'], None, identifier)
        self.records._revision(c, user, row, 'procurement_batch_receipt_prepared')
        return row

    def _current_order(self, c, user, order_id):
        from hive.enterprise.procurement_allocation_effects import ORDER_HEADS, ORDER_ISSUES
        heads = self.orders._rows(c, user, ORDER_HEADS, 'order_id', order_id)
        if heads:
            if len(heads) != 1: raise ConflictError('批次订单当前版本不唯一。')
            issue = self.orders._raw(c, user, ORDER_ISSUES, heads[0]['issue_id'])
            if issue['order_id'] != order_id or issue['lot_id'] != heads[0]['lot_id']:
                raise ConflictError('批次订单当前头与实际版本关联不一致。')
        else:
            issue = self.orders._raw(c, user, ORDER_ISSUES, order_id)
            heads = self.orders._heads(c, user, issue['lot_id'])
            if not any(head['id'] == issue['id'] for head in heads): raise ConflictError('只能对当前订单版本准备验收。')
        if self.orders._closed(c, user, issue): raise ConflictError('该订单已在本地批准关闭，不能继续登记收货。')
        self.orders.check_issue(c, user, issue)
        return issue

    def _remaining(self, c, user, issue, line):
        state = self.effects.allocation_state(c, user, line['allocation_id'])
        line_remaining = Decimal(line['quantity']) - self.orders._chain_net(c, user, issue['order_id'], line['allocation_id'])
        allocation_remaining = Decimal(state['active_quantity']) - Decimal(state['net_received'])
        if line_remaining < 0 or allocation_remaining < 0: raise ConflictError('订单或份额出现负的净余量，请核对真实收退货。')
        return min(line_remaining, allocation_remaining)

    def prepare(self, user, request):
        from hive.enterprise.procurement_allocation_effects import RECEIPT_BATCHES, PREPARATIONS
        body = request if isinstance(request, PrepareReceiptBatch) else PrepareReceiptBatch.model_validate(request)
        fingerprint = stable_id(body.model_dump())
        with self.store._transaction() as c:
            user = self.sourcing._admit(c, user)
            command_id, command = self.planning._command(c, user, 'receipt_prepare', body.idempotency_key)
            replay = self.planning._replay_command(c, user, command, fingerprint)
            if replay: return self._replay(c, user, command, replay)
            issue = self._current_order(c, user, body.order_id)
            origins = issue['origin_ids']
            ids = self.effects.context(c, user, origin_ids=origins, order_ids=[issue['order_id']])
            # Immutable Schema history remains a valid captured revision if an
            # administrator publishes a newer schema during this transaction.
            schema = self.records._schema(c, user, 'purchase_receipt')
            fields = {field['key']: field for field in schema['fields']}
            if not {'request_id', 'accepted_quantity', 'rejected_quantity', 'received_date', 'evidence'} <= set(fields):
                raise ConflictError('原验收Schema缺少批次办理所需字段，请正常维护定义后重试。')
            records = self.effects.lock(c, user, ids, set(origins), origins)
            issue = self._current_order(c, user, issue['order_id'])
            if issue['version'] != body.version or set(body.origin_versions) != set(origins):
                raise ConflictError('须核对当前批次订单和全部原需求版本。')
            for origin in origins:
                if records[origin]['version'] != body.origin_versions[origin]: raise ConflictError('原需求版本已变化。')
            by_id = {line['id']: line for line in issue['lines']}
            if any(selected.order_line_id not in by_id for selected in body.lines): raise ConflictError('本批验收行不属于当前订单。')
            batch_id = stable_id(user.tenant_id, 'procurement-receipt-batch', command_id)
            receipts, prepared = [], []
            for selected in body.lines:
                line = by_id[selected.order_line_id]
                purchase = records[line['purchase_id']]
                if Decimal(selected.accepted_quantity) > self._remaining(c, user, issue, line):
                    raise ConflictError('本批合格验收超过该订单行或分配的净余量。')
                values = {**selected.extra_values, 'request_id': purchase['id'],
                    'accepted_quantity': self._schema_quantity(fields['accepted_quantity'], selected.accepted_quantity),
                    'rejected_quantity': self._schema_quantity(fields['rejected_quantity'], selected.rejected_quantity),
                    'received_date': selected.received_date, 'evidence': selected.evidence}
                receipt_id = stable_id(user.tenant_id, 'procurement-batch-original-receipt', batch_id, line['id'])
                receipt = self._new_receipt(c, user, purchase, schema, values, receipt_id)
                revisions = [row for row in self.effects.rows(c, user, HISTORY, 'record_id', receipt_id)
                             if row.get('record_version') == 1]
                if (len(revisions) != 1 or revisions[0].get('action') != 'procurement_batch_receipt_prepared'
                        or revisions[0].get('schema_revision') != schema['revision']
                        or stable_id(revisions[0].get('values')) != stable_id(values)):
                    raise ConflictError('原验收准备须具有唯一真实首次版本。')
                receipts.append(receipt)
                preparation_id = stable_id(user.tenant_id, 'procurement-receipt-preparation', receipt_id)
                preparation = self.sourcing._create(c, user, receipt, PREPARATIONS, preparation_id, {
                    'source_id': receipt_id, 'batch_id': batch_id, 'order_id': issue['order_id'], 'issue_id': issue['id'],
                    'order_source_id': issue['source_id'], 'lot_id': issue['lot_id'], 'origin_ids': origins,
                    'receipt_id': receipt_id, 'allocation_id': line['allocation_id'], 'order_line_id': line['id'],
                    'purchase_id': purchase['id'], 'accepted_quantity': selected.accepted_quantity,
                    'rejected_quantity': selected.rejected_quantity, 'received_date': selected.received_date, 'evidence': selected.evidence,
                    'receipt_values_digest': stable_id(values), 'receipt_access': self.sourcing._mask(receipt),
                    'receipt_revision_id': revisions[0]['id'],
                    'schema_revision': schema['revision']})
                prepared.append({key: preparation[key] for key in ('receipt_id', 'allocation_id', 'order_line_id', 'purchase_id',
                    'accepted_quantity', 'rejected_quantity', 'received_date', 'evidence')})
            source = records[issue['source_id']]
            batch = self.sourcing._create(c, user, source, RECEIPT_BATCHES, batch_id, {
                'source_id': source['id'], 'order_id': issue['order_id'], 'issue_id': issue['id'], 'lot_id': issue['lot_id'],
                'origin_ids': origins, 'lines': prepared, 'reference_ids': sorted({*origins, source['id'], *(row['id'] for row in receipts)}),
                'status': 'prepared', 'boundary': '真实原验收草稿分别完成标准审批后，一次事务登记全部实际收货。'})
            self.planning._save_command(c, user, source, command_id, fingerprint, 'receipt_prepare', RECEIPT_BATCHES, batch_id, origins, [issue['id'], issue['order_id'], issue['lot_id'], batch_id])
            return {'batch': self.orders.view(batch), 'receipts': [self.sourcing._present(c, user, receipt) for receipt in receipts],
                    'summary': self.planning._summary(c, user, batch_id), 'replayed': False}

    def _replay(self, c, user, command, replay):
        from hive.enterprise.procurement_allocation_effects import RECEIPT_BATCHES, RECEIPT_POSTS, RECEIPT_BINDINGS
        if command['action'] == 'receipt_prepare':
            batch = self.orders._raw(c, user, RECEIPT_BATCHES, command['result_id'])
            receipts = [self.sourcing._record(ReadProjection(c), user, line['receipt_id']) for line in batch['lines']]
            return {**replay, 'batch': self.orders.view(batch), 'receipts': [self.sourcing._present(c, user, row) for row in receipts]}
        posted = self.orders._raw(c, user, RECEIPT_POSTS, command['result_id'])
        postings = [self.orders._raw(c, user, POSTINGS, identifier) for identifier in posted['posting_ids']]
        bindings = [self.orders._raw(c, user, RECEIPT_BINDINGS, identifier) for identifier in posted['binding_ids']]
        receipts = [self.sourcing._record(ReadProjection(c), user, posting['receipt_id']) for posting in postings]
        return {**replay, 'posting_batch': self.orders.view(posted), 'postings': postings, 'bindings': bindings,
                'receipts': [self.sourcing._present(c, user, row) for row in receipts]}

    def verify_receipt_materials(self, c, user, receipt):
        """Check every attachment; only a nonempty original establishes evidence.

        A correctly stored empty appendix is allowed alongside the real original,
        while its own permissions and physical byte digest are still checked.
        """
        materials = []
        for identifier in receipt.get('material_ids', []):
            material = self.materials.get_locked(ReadProjection(c), user, identifier)
            if material['record_id'] != receipt['id']:
                raise ConflictError('原验收附件不属于当前真实验收记录。')
            self.materials._verify_bytes(material, self.materials._path(material))
            materials.append(material)
        if not any(material.get('bytes', 0) > 0 for material in materials):
            raise ConflictError('每个原验收须有至少一份审批前上传的实际非空原件。')
        return materials

    def validate_postable(self, c, user, batch, *, require_domain=True):
        """Read current batch readiness inside a caller-owned transaction.

        It performs no writes or new connections. The execution caller must
        acquire the globally sorted locks and recheck versions before using it.
        The summary caller may separately decide domain actions, without turning
        a lack of write authority into loss of otherwise legal read access.
        """
        from hive.enterprise.procurement_allocation_effects import PREPARATIONS, RECEIPT_POSTS
        self.effects.context(c, user, origin_ids=batch['origin_ids'], receipt_batch_ids=[batch['id']])
        if self.orders._rows(c, user, RECEIPT_POSTS, 'receipt_batch_id', batch['id']):
            raise ConflictError('该批次已经登记，不能再次执行；请查看原回执。')
        issue = self._current_order(c, user, batch['order_id'])
        if issue['id'] != batch['issue_id']:
            raise ConflictError('订单版本已变化，须按当前订单重新准备原验收。')
        order_lines = {line['id']: line for line in issue['lines']}
        lines = batch.get('lines', [])
        if (not lines or len({line['receipt_id'] for line in lines}) != len(lines)
                or len({line['order_line_id'] for line in lines}) != len(lines)):
            raise ConflictError('批次须包含不重复的真实原验收与订单行。')
        if require_domain:
            for identifier in batch['origin_ids']:
                self.effects.record(ReadProjection(c), user, identifier, write=True)
        receipts = {}
        for selected in lines:
            line = order_lines.get(selected['order_line_id'])
            if (not line or line['allocation_id'] != selected['allocation_id']
                    or line['purchase_id'] != selected['purchase_id']):
                raise ConflictError('原验收行与当前订单份额关联不一致。')
            receipt = self.effects.record(ReadProjection(c), user, selected['receipt_id'], write=require_domain)
            self.sourcing.operations._source(c, user, receipt['id'], 'purchase_receipt')
            prepared = self.orders._rows(c, user, PREPARATIONS, 'receipt_id', receipt['id'])
            if (len(prepared) != 1 or prepared[0]['batch_id'] != batch['id']
                    or stable_id(receipt['values']) != prepared[0]['receipt_values_digest']
                    or any(prepared[0].get(key) != selected.get(key) for key in (
                        'allocation_id', 'order_line_id', 'purchase_id', 'accepted_quantity',
                        'rejected_quantity', 'received_date', 'evidence'))):
                raise ConflictError('原验收固定内容与批次准备资料不一致，请重新准备。')
            if receipt.get('domain_locks', {}).get('receipt_posting'):
                raise ConflictError('本批原验收已有登记，须核对原回执后处理，不能重复计数。')
            if receipt['values'].get('request_id') != selected['purchase_id']:
                raise ConflictError('原验收已关联其他原需求。')
            self.verify_receipt_materials(c, user, receipt)
            if Decimal(selected['accepted_quantity']) > self._remaining(c, user, issue, line):
                raise ConflictError('原验收超过当前订单或分配净余量，整批不登记。')
            receipts[receipt['id']] = receipt
        return {'issue': issue, 'order_lines': order_lines, 'receipts': receipts}

    def check_binding(self, c, user, binding):
        """Verify immutable original receipt evidence without opening a transaction."""
        from hive.enterprise.procurement_allocation_effects import PREPARATIONS, ORDER_ISSUES
        receipt = self.sourcing.operations._source(c, user, binding['receipt_id'], 'purchase_receipt')
        prepared = self.orders._rows(c, user, PREPARATIONS, 'receipt_id', receipt['id'])
        if (len(prepared) != 1 or prepared[0]['batch_id'] != binding['batch_id']
                or prepared[0]['allocation_id'] != binding['allocation_id']
                or prepared[0]['order_line_id'] != binding['order_line_id']
                or stable_id(receipt['values']) != prepared[0]['receipt_values_digest']
                or self.effects.content(receipt) != binding.get('receipt_content')):
            raise ConflictError('已登记批次的原验收内容或分配关联已变化。')
        posting = self.orders._raw(c, user, POSTINGS, binding['posting_id'])
        if (posting['receipt_id'] != receipt['id'] or posting['purchase_id'] != binding['purchase_id']
                or receipt['values']['request_id'] != binding['purchase_id']
                or number(receipt['values']['accepted_quantity'], '原合格量') != Decimal(posting['accepted_quantity'])
                or number(receipt['values'].get('rejected_quantity', 0), '原拒收量') != Decimal(posting['rejected_quantity'])
                or any(posting.get(key) != receipt['values'].get(key) for key in ('received_date', 'evidence'))):
            raise ConflictError('批次绑定与原实际验收登记不一致。')
        self.verify_receipt_materials(c, user, receipt)
        issue = self.orders._raw(c, user, ORDER_ISSUES, binding['issue_id'])
        if (issue['order_id'] != binding['order_id']
                or not any(line['id'] == binding['order_line_id'] and line['allocation_id'] == binding['allocation_id']
                           and line['purchase_id'] == binding['purchase_id'] for line in issue['lines'])):
            raise ConflictError('实际验收的原订单行已不一致。')
        self.orders.check_issue(c, user, issue)
        return posting

    def post(self, user, batch_id, request):
        from hive.enterprise.procurement_allocation_effects import RECEIPT_BATCHES, PREPARATIONS, RECEIPT_BINDINGS, RECEIPT_POSTS
        body = request if isinstance(request, PostReceiptBatch) else PostReceiptBatch.model_validate(request)
        fingerprint = stable_id(batch_id, body.model_dump())
        with self.store._transaction() as c:
            user = self.sourcing._admit(c, user)
            command_id, command = self.planning._command(c, user, 'receipt_post', body.idempotency_key)
            batch = self.orders._raw(c, user, RECEIPT_BATCHES, batch_id)
            ids = self.effects.context(c, user, origin_ids=batch['origin_ids'], receipt_batch_ids=[batch_id])
            replay = self.planning._replay_command(c, user, command, fingerprint)
            if replay: return self._replay(c, user, command, replay)
            receipt_ids = {line['receipt_id'] for line in batch['lines']}
            records = self.effects.lock(c, user, ids | receipt_ids, set(batch['origin_ids']) | receipt_ids, batch['origin_ids'])
            batch = self.orders._raw(c, user, RECEIPT_BATCHES, batch_id)
            if batch['version'] != body.version or set(body.receipt_versions) != receipt_ids:
                raise ConflictError('须提供本批次全部原验收当前版本，不能只登记部分行。')
            # Version checks and all current readiness checks precede the first
            # posting. The same pure validator also drives action availability.
            for selected in batch['lines']:
                receipt = records[selected['receipt_id']]
                if receipt['version'] != body.receipt_versions[receipt['id']]: raise ConflictError('原验收版本已变化。')
            readiness = self.validate_postable(c, user, batch)
            issue = readiness['issue']
            postings, bindings = [], []
            for selected in batch['lines']:
                receipt = records[selected['receipt_id']]
                posting = self.sourcing.procurement._post_receipt_locked(c, user, receipt, records[selected['purchase_id']],
                    locked_records=records, allocation_context={'batch_id': batch_id, 'allocation_id': selected['allocation_id'],
                                                               'order_line_id': selected['order_line_id']})
                postings.append(posting)
                identifier = stable_id(user.tenant_id, 'procurement-allocation-posting-binding', posting['id'])
                binding = self.sourcing._create(c, user, receipt, RECEIPT_BINDINGS, identifier, {
                    'source_id': receipt['id'], 'batch_id': batch_id, 'order_id': issue['order_id'], 'issue_id': issue['id'],
                    'order_source_id': issue['source_id'], 'lot_id': issue['lot_id'], 'origin_ids': batch['origin_ids'],
                    'allocation_id': selected['allocation_id'], 'order_line_id': selected['order_line_id'],
                    'purchase_id': selected['purchase_id'], 'receipt_id': receipt['id'], 'posting_id': posting['id'],
                    'receipt_content': self.effects.content(receipt)})
                bindings.append(binding)
            source = records[issue['source_id']]
            identifier = stable_id(user.tenant_id, 'procurement-receipt-batch-posted', batch_id)
            result = self.sourcing._create(c, user, source, RECEIPT_POSTS, identifier, {
                'source_id': source['id'], 'receipt_batch_id': batch_id, 'order_id': issue['order_id'], 'issue_id': issue['id'],
                'lot_id': issue['lot_id'], 'origin_ids': batch['origin_ids'], 'posting_ids': [row['id'] for row in postings],
                'binding_ids': [row['id'] for row in bindings], 'receipt_ids': [row['receipt_id'] for row in postings], 'status': 'posted'})
            self.planning._save_command(c, user, source, command_id, fingerprint, 'receipt_post', RECEIPT_POSTS, identifier,
                                        batch['origin_ids'], [batch_id, issue['lot_id'], issue['order_id']])
            return {'posting_batch': self.orders.view(result), 'receipts': [self.sourcing._present(c, user, records[key]) for key in sorted(receipt_ids)],
                    'postings': postings, 'bindings': bindings, 'summary': self.planning._summary(c, user, batch_id), 'replayed': False}


def install_procurement_batch_receipt_routes(app, store, principal, materials=None):
    service = ProcurementBatchReceiptService(store, materials)
    prefix = '/api/enterprise/procurement-planning'

    @app.post(prefix + '/receipt-batches')
    def prepare(body: PrepareReceiptBatch, user=Depends(principal)):
        return service.prepare(user, body)

    @app.post(prefix + '/receipt-batches/{batch_id}/post')
    def post(batch_id: str, body: PostReceiptBatch, user=Depends(principal)):
        return service.post(user, batch_id, body)

    return service
