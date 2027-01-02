"""Shared transactional authority for purchasing finance, separate from AR.

All discovery uses read projections. Project and financial-origin locks precede
business row locks; sources keep actual first revisions rather than histories.
"""
import json
import re

from hive.enterprise.procurement_allocation_effects import AllocationEffects
from hive.enterprise.procurement_finance_contract import (
    COMMANDS,
    FINANCE_SECRETS,
    PROTOCOL,
)
from hive.enterprise.procurement_finance_contract import (
    DISCOVERY_KINDS as CORE_DISCOVERY_KINDS,
)
from hive.enterprise.procurement_finance_contract import (
    FACT_KINDS as CORE_FACT_KINDS,
)
from hive.enterprise.procurement_finance_contract import (
    SOURCE_KEYS as CORE_SOURCE_KEYS,
)
from hive.enterprise.procurement_purpose_contract import (
    FACT_KINDS as PURPOSE_FACT_KINDS,
)
from hive.enterprise.procurement_purpose_contract import (
    PAYLOAD_TYPE as PURPOSE_PAYLOAD_TYPE,
)
from hive.enterprise.procurement_purpose_contract import (
    SOURCE_KEYS as PURPOSE_SOURCE_KEYS,
)
from hive.enterprise.procurement_sourcing import ProcurementSourcingService
from hive.enterprise.read_scope import actor_key, scope_reads, scoped_value
from hive.enterprise.records import HISTORY, RECORDS, SCHEMA_HISTORY, current_user, lock_key, stable_id
from hive.enterprise.revenue_base import ReadProjection
from hive.identity import membership_guard
from hive.store import ConflictError, NotFoundError, utc_now

# Extension vocabulary is composed here, leaving the original capability's
# fixed vocabulary of sources and facts and its release checks unchanged.
SOURCE_KEYS = CORE_SOURCE_KEYS | PURPOSE_SOURCE_KEYS
FACT_KINDS = CORE_FACT_KINDS | PURPOSE_FACT_KINDS
DISCOVERY_KINDS = CORE_DISCOVERY_KINDS | PURPOSE_FACT_KINDS


class SettlementBase:
    def __init__(self, store, materials=None):
        self.store = store
        self.sourcing = ProcurementSourcingService(store, materials)
        self.materials, self.records = self.sourcing.materials, self.sourcing.records
        self.allocation = AllocationEffects(store, self.materials)

    def admit(self, c, user):
        membership_guard(self.store, c, user.tenant_id)
        return current_user(self.store, c, user)

    def rows(self, c, user, kind, field=None, value=None):
        return self.allocation.rows(ReadProjection(c), user, kind, field, value)

    def raw(self, c, user, kind, identifier):
        return self.allocation.raw(ReadProjection(c), user, kind, identifier)

    def record(self, c, user, identifier, write=False):
        return self.allocation.record(c, user, identifier, write=write)

    def present(self, c, user, record):
        return self.sourcing._present(c, user, record)

    @staticmethod
    def view(row):
        return {key: value for key, value in row.items() if key not in {
            'kind', 'tenant_id', 'owner_id', 'scope', 'task_id', 'access_masks',
            'source_access', 'source_values_digest', 'source_revision_id', 'sealed',
        }}

    @staticmethod
    def version(row, version):
        if type(version) is not int or row['version'] != version:
            raise ConflictError('资料版本已变化，请保留输入并重新核对。')

    @staticmethod
    def refs(values):
        refs = []
        for value in values:
            if isinstance(value, dict) and set(value) == {'kind', 'id'}:
                kind, identifier = value['kind'], value['id']
            elif isinstance(value, (tuple, list)) and len(value) == 2:
                kind, identifier = value
            else:
                raise ConflictError('财务事实引用须明确类型与真实标识。')
            if not isinstance(kind, str) or not kind.startswith('enterprise_') or not isinstance(identifier, str) or not identifier:
                raise ConflictError('财务事实引用格式无效。')
            refs.append((kind, identifier))
        return sorted(set(refs))

    @classmethod
    def payload(cls, value):
        try:
            payload = json.loads(value) if isinstance(value, str) else value
        except (ValueError, TypeError) as error:
            raise ConflictError('财务来源不是有效结构化资料。') from error
        if (not isinstance(payload, dict) or set(payload) != {
                'format_version', 'protocol', 'record_ids', 'fact_refs', 'data'}
                or type(payload['format_version']) is not int or payload['format_version'] != 1
                or payload['protocol'] != PROTOCOL or not isinstance(payload['data'], dict)
                or not isinstance(payload['record_ids'], list) or not isinstance(payload['fact_refs'], list)
                or any(not isinstance(identifier, str) or not identifier for identifier in payload['record_ids'])
                or len(set(payload['record_ids'])) != len(payload['record_ids'])):
            raise ConflictError('财务来源协议或直接引用不完整。')
        cls.refs(payload['fact_refs'])
        return payload

    def _first_revision(self, c, user, source):
        rows = [row for row in self.rows(c, user, HISTORY, 'record_id', source['id']) if row.get('record_version') == 1]
        if len(rows) != 1:
            raise ConflictError('财务来源缺少唯一真实首次版本。')
        return rows[0]

    @classmethod
    def _source_payload(cls, kind, value):
        payload = cls.payload(value)
        purpose = payload['data'].get('payload_type') == PURPOSE_PAYLOAD_TYPE
        if (kind in PURPOSE_SOURCE_KEYS) != purpose:
            raise ConflictError('用途更正须使用独立来源与完整指定类型，不能沿用旧财务更正授权。')
        return payload

    def _revision_refs(self, c, user, record, revision):
        if revision.get('record_id') != record['id']:
            raise ConflictError('财务来源首次版本指针不一致。')
        schema = self.raw(c, user, SCHEMA_HISTORY, stable_id(
            user.tenant_id, 'schema-revision', record['object_key'], revision['schema_revision']))
        if schema.get('schema_key') != record['object_key'] or schema.get('revision') != revision['schema_revision']:
            raise ConflictError('财务原始定义不一致。')
        historical = {**record, 'values': revision['values'], 'schema_snapshot': schema['fields']}
        self.records.policy.require(ReadProjection(c), user, historical, 'read', full=True)
        return self._record_refs(historical)

    def _record_refs(self, record, values=None):
        values = record.get('values', {}) if values is None else values
        ids = {values[field['key']] for field in record.get('schema_snapshot', [])
               if field.get('reference_key') and values.get(field['key'])}
        facts = []
        if record.get('object_key') in SOURCE_KEYS:
            payload = self._source_payload(record['object_key'], values.get('finance_data'))
            ids.update(payload['record_ids']); facts.extend(self.refs(payload['fact_refs']))
        return ids, facts

    def _fact_refs(self, c, user, row):
        ids = set(row.get('record_ids', []))
        facts = self.refs(row.get('fact_refs', []))
        if row.get('kind') == FINANCE_SECRETS:
            return ids, facts
        if row.get('source_id'):
            source = self.allocation.frozen_access(c, user, row.get('source_access'))
            if source['id'] != row['source_id']:
                raise ConflictError('财务事实来源与权限指针不一致。')
            revision = self.raw(c, user, HISTORY, row['source_revision_id'])
            if (revision.get('record_id') != source['id']
                    or stable_id(revision.get('values')) != row.get('source_values_digest')):
                raise ConflictError('财务来源首次版本与固定摘要不一致。')
            old_ids, old_facts = self._revision_refs(c, user, source, revision)
            ids.update(old_ids); facts.extend(old_facts); ids.add(source['id'])
        return ids, facts

    def context(self, c, user, record_ids=(), fact_refs=(), origin_ids=()):
        c = scope_reads(c)
        records, facts, origins = sorted(set(record_ids)), self.refs(fact_refs), sorted(set(origin_ids))
        key = ('financial-context', actor_key(self.store, user), tuple(records), tuple(facts), tuple(origins))
        return scoped_value(c, key, lambda: self._context(c, user, records, facts, origins))

    def _context(self, c, user, record_ids, fact_refs, origin_ids):
        ids, pending = set(record_ids) | set(origin_ids), set(self.refs(fact_refs))
        seen_records, seen_facts, old_expanded = set(), set(), set()
        origins = set(origin_ids)
        discover = [row for kind in sorted(DISCOVERY_KINDS) for row in self.rows(c, user, kind)]
        while True:
            old = (len(ids), len(pending), len(seen_records), len(seen_facts))
            for identifier in sorted(ids - seen_records):
                record = self.record(ReadProjection(c), user, identifier)
                seen_records.add(identifier)
                extra, refs = self._record_refs(record)
                ids.update(extra); pending.update(refs)
                if record['object_key'] == 'purchase_request':
                    origins.add(identifier)
                if record['object_key'] in SOURCE_KEYS:
                    extra, refs = self._revision_refs(c, user, record, self._first_revision(c, user, record))
                    ids.update(extra); pending.update(refs)
            for kind, identifier in sorted(pending - seen_facts):
                row = self.raw(c, user, kind, identifier)
                seen_facts.add((kind, identifier))
                if kind in FACT_KINDS:
                    extra, refs = self._fact_refs(c, user, row)
                    ids.update(extra); pending.update(refs); origins.update(row.get('origin_ids', []))
                else:
                    ids.update(row.get('snapshots', {}).keys())
                    for field in ['source_id', 'purchase_id', 'receipt_id', 'purchase_receipt_id', 'project_id', 'budget_id']:
                        if row.get(field): ids.add(row[field])
            for row in discover:
                if row.get('domain_active', True) and set(row.get('origin_ids', [])) & origins:
                    pending.add((row['kind'], row['id']))
            fresh_origins = origins - old_expanded
            if fresh_origins:
                ids.update(self.allocation.context(c, user, origin_ids=fresh_origins))
                old_expanded.update(fresh_origins)
            ids.update(origins)
            if old == (len(ids), len(pending), len(seen_records), len(seen_facts)):
                return ids

    def require_record_refs(self, c, user, record, values_override=None):
        ids, refs = self._record_refs(record, values_override)
        if record.get('id'):
            ids.add(record['id'])
        return self.context(c, user, record_ids=ids, fact_refs=refs)

    def lock_projects(self, c, user, ids, origin_ids=()):
        projects = self.allocation.lock_projects(c, user, ids, origin_ids)
        origins = set(origin_ids)
        for identifier in ids:
            record = self.record(ReadProjection(c), user, identifier)
            if record['object_key'] == 'purchase_request': origins.add(identifier)
        for identifier in sorted(origins):
            lock_key(self.store, c, stable_id(user.tenant_id, 'procurement-financial-origin', identifier))
        return projects

    def lock(self, c, user, ids, writable, origin_ids=()):
        self.lock_projects(c, user, ids, origin_ids)
        return {identifier: self.record(c, user, identifier, write=identifier in set(writable)) for identifier in sorted(set(ids))}

    def command(self, c, user, action, key):
        identifier = stable_id(user.tenant_id, 'procurement-settlement-command', action, key)
        lock_key(self.store, c, identifier)
        rows = self.rows(c, user, COMMANDS, 'command_id', identifier)
        return identifier, rows[0] if rows else None

    @staticmethod
    def _source_title(schema, kind, data, reason):
        """A bounded source label; never copy a preceding source's title."""
        detail = reason
        if kind in {'buyer_finance_profile', 'supplier_finance_profile'}:
            detail = data.get('legal_name') or reason
        elif kind == 'purchase_invoice_source':
            detail = data.get('official_identity') or reason
        detail = str(detail)

        def private_values(value):
            if isinstance(value, dict):
                for key, item in value.items():
                    if isinstance(item, str) and len(item) >= 8 and (
                        key == 'id' or key.endswith(('_id', '_ref')) or key in {
                            'account_number', 'account_holder', 'bank_name', 'sealed',
                        }
                    ):
                        yield item
                    yield from private_values(item)
            elif isinstance(value, list):
                for item in value:
                    yield from private_values(item)

        for value in private_values(data):
            detail = detail.replace(value, '')
        detail = re.sub(r'(?i)(?<![0-9a-f])(?:[0-9a-f]{32,64}|[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12})(?![0-9a-f])', '', detail)
        detail = re.sub(r'\s+', ' ', detail).strip(' ·，,;；:：')[:80]
        label = re.sub(r'\s+', ' ', schema['name']).strip()[:40]
        return (label + ' · ' + (detail or '本次人工核对'))[:124]

    def make_source(self, c, user, kind, anchor, data, reason, command_id,
                    record_ids=(), fact_refs=(), extra_values=None, fingerprint=None):
        if kind not in SOURCE_KEYS:
            raise ValueError('未知财务来源类型。')
        ids = set(record_ids) | {anchor['id']}
        self.context(c, user, record_ids=ids, fact_refs=fact_refs)
        schema = self.records._schema(ReadProjection(c), user, kind)
        envelope = {'format_version': 1, 'protocol': PROTOCOL, 'record_ids': sorted(ids),
                    'fact_refs': [{'kind': k, 'id': i} for k, i in self.refs(fact_refs)], 'data': data}
        self._source_payload(kind, envelope)
        extra = dict(extra_values or {})
        if {'finance_data', 'reason', 'request_digest'} & set(extra):
            raise ValueError('自定义字段不能改写固定财务来源。')
        values = {**extra, 'finance_data': json.dumps(envelope, ensure_ascii=False, sort_keys=True, separators=(',', ':')),
                  'reason': reason, 'request_digest': fingerprint or stable_id(data, reason)}
        candidate = {'tenant_id': user.tenant_id, 'owner_id': user.user_id, 'scope': anchor['scope'],
                     'object_key': kind, '_creating': True, 'schema_snapshot': schema['fields'], 'values': {}}
        self.records.policy.values(ReadProjection(c), user, candidate, values, creating=True)
        self.records._validate(ReadProjection(c), user, schema, values)
        source = self.store._create(c, RECORDS, {'object_key': kind, 'title': self._source_title(schema, kind, data, reason),
            'values': values, 'schema_revision': schema['revision'], 'schema_snapshot': schema['fields'],
            'status': 'draft', 'active_process_id': None}, user, anchor['scope'], None,
            stable_id(user.tenant_id, 'procurement-finance-source', command_id))
        self.records._revision(c, user, source, 'procurement_finance_created')
        return source

    def approved(self, c, user, source, kind=None):
        self.context(c, user, record_ids=[source['id']])
        self.sourcing._approved(c, user, source, kind or source['object_key'])
        first = self._first_revision(c, user, source)
        created = [row for row in self.rows(c, user, COMMANDS, 'source_id', source['id']) if row.get('generated')]
        if (len(created) != 1 or stable_id(first['values']) != created[0].get('source_values_digest')
                or stable_id(source['values']) != created[0].get('source_values_digest')
                or source['values'].get('request_digest') != created[0]['fingerprint']):
            raise ConflictError('财务来源须由服务生成，改写后不能沿用原生成依据。')
        return self._source_payload(source['object_key'], source['values']['finance_data'])['data']

    def material(self, c, user, source, material_id):
        self.context(c, user, record_ids=[source['id']])
        return self.sourcing._material(c, user, source, material_id)

    def _proof(self, c, user, source):
        revision = self._first_revision(c, user, source)
        return {'source_id': source['id'], 'source_revision_id': revision['id'],
                'source_values_digest': stable_id(revision['values']), 'source_access': self.allocation.mask(source)}

    def verify_materials(self, c, user, source):
        materials = []
        for identifier in source.get('material_ids', []):
            material = self.materials.get_locked(ReadProjection(c), user, identifier)
            if material['record_id'] != source['id']:
                raise ConflictError('财务附件不属于当前来源。')
            self.materials._verify_bytes(material, self.materials._path(material))
            materials.append(material)
        if not any(material.get('bytes', 0) > 0 for material in materials):
            raise ConflictError('生效财务事实须有真实批准的非空原件。')
        return materials

    def fact(self, c, user, kind, identifier, source, values, record_ids=(), fact_refs=(), origin_ids=(), active=True):
        if kind not in FACT_KINDS:
            raise ValueError('未知采购财务事实。')
        if kind in PURPOSE_FACT_KINDS and source.get('object_key') not in PURPOSE_SOURCE_KEYS:
            raise ConflictError('用途恢复事实须有独立的用途更正来源。')
        if source.get('object_key') in SOURCE_KEYS:
            self._source_payload(source['object_key'], source['values'].get('finance_data'))
        if kind != COMMANDS:
            self.sourcing._approved(c, user, source, source['object_key'])
            self.verify_materials(c, user, source)
            self.mark_effective(c, user, source)
        return self.store._create(c, kind, {**values, **self._proof(c, user, source),
            'record_ids': sorted(set(record_ids) | {source['id'], *origin_ids}),
            'fact_refs': [{'kind': k, 'id': i} for k, i in self.refs(fact_refs)],
            'origin_ids': sorted(set(origin_ids)), 'domain_active': active,
            'actor_id': user.user_id, 'recorded_at': utc_now()}, user, source['scope'], None, identifier)

    def mark_effective(self, c, user, source):
        """Also protect approved coordinators whose result is an older fact kind."""
        if source.get('object_key') in SOURCE_KEYS:
            current = self.record(c, user, source['id'])
            wanted = {'procurement_settlement': True}
            if current['object_key'] in PURPOSE_SOURCE_KEYS:
                wanted['procurement_purpose_corrections'] = True
            if any(current.get('domain_locks', {}).get(key) is not value for key, value in wanted.items()):
                current = self.store._update(c, current, user, {'domain_locks': {
                    **current.get('domain_locks', {}), **wanted}}, current['version'])
                self.records._revision(c, user, current, 'procurement_finance_effective')
            source.update(current)

    def save_command(self, c, user, command_id, fingerprint, action, source, result_kind, result_id,
                     record_ids=(), fact_refs=(), origin_ids=(), anchor_ids=(), generated=False):
        if generated and source['values'].get('request_digest') != fingerprint:
            raise ConflictError('生成来源与完整原请求摘要不一致。')
        return self.fact(c, user, COMMANDS, command_id, source, {
            'command_id': command_id, 'fingerprint': fingerprint, 'action': action,
            'result_kind': result_kind, 'result_id': result_id, 'generated': generated,
            'anchor_ids': sorted(set(anchor_ids) | {source['id'], *origin_ids, *record_ids})},
            record_ids=record_ids, fact_refs=fact_refs, origin_ids=origin_ids, active=False)

    def resolve(self, c, user, anchor):
        try:
            record = self.record(ReadProjection(c), user, anchor)
            return record, {'kind': 'record', 'id': anchor, 'record_id': record['id']}
        except NotFoundError:
            pass
        for kind in sorted(FACT_KINDS - {FINANCE_SECRETS}):
            try:
                fact = self.raw(c, user, kind, anchor)
            except NotFoundError:
                continue
            record = self.record(ReadProjection(c), user, fact['source_id'])
            return record, {'kind': kind, 'id': anchor, 'record_id': record['id']}
        from hive.enterprise.procurement_planning import ProcurementPlanningService
        try:
            record, _, kind = ProcurementPlanningService(self.store, self.materials)._resolve(c, user, anchor)
            return record, {'kind': kind, 'id': anchor, 'record_id': record['id']}
        except NotFoundError:
            pass
        from hive.enterprise.procurement import POSTINGS
        from hive.enterprise.procurement_sourcing import ISSUES
        from hive.enterprise.project_cost import COSTS
        for kind in (ISSUES, POSTINGS, COSTS):
            try:
                fact = self.raw(c, user, kind, anchor)
            except NotFoundError:
                continue
            identifier = fact.get('source_id') or fact.get('receipt_id')
            record = self.record(ReadProjection(c), user, identifier)
            return record, {'kind': kind, 'id': anchor, 'record_id': record['id']}
        raise NotFoundError('采购财务来源不存在。')

    def replay(self, c, user, command, fingerprint=None, anchor=None):
        if command is None:
            return None
        self.context(c, user, fact_refs=[(COMMANDS, command['id'])], origin_ids=command['origin_ids'])
        if anchor is not None and anchor not in command['anchor_ids']:
            raise ConflictError('原请求属于其他财务来源。')
        if fingerprint is not None and command['fingerprint'] != fingerprint:
            raise ConflictError('原请求标识已用于不同完整请求。')
        source = self.record(ReadProjection(c), user, command['source_id'])
        if command['result_kind'] == RECORDS:
            result = self.present(c, user, self.record(ReadProjection(c), user, command['result_id']))
        else:
            self.context(c, user, fact_refs=[(command['result_kind'], command['result_id'])])
            result = self.view(self.raw(c, user, command['result_kind'], command['result_id']))
        return {'found': True, 'record': self.present(c, user, source), 'result': result,
                'result_kind': command['result_kind'], 'replayed': True,
                'anchor': {'kind': 'record', 'id': anchor or source['id'], 'record_id': source['id']}}
