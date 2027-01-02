"""Purchasing finance navigation and original-command query endpoints."""
from fastapi import Depends

from hive.enterprise.procurement_finance_contract import COMMANDS, PREFIX
from hive.enterprise.procurement_financial_floor import FinancialFloor
from hive.enterprise.procurement_settlement_base import SettlementBase
from hive.enterprise.records import stable_id
from hive.enterprise.revenue_base import ReadProjection
from hive.enterprise.read_scope import scope_reads


def install_procurement_settlement_routes(app, store, principal, materials=None):
    from hive.enterprise.procurement_finance_profiles import ProcurementFinanceProfiles
    from hive.enterprise.procurement_invoices import ProcurementInvoiceService
    from hive.enterprise.procurement_payables import ProcurementPayableService
    from hive.enterprise.procurement_economic_transitions import ProcurementEconomicTransitions
    from hive.enterprise.procurement_purpose_corrections import ProcurementPurposeCorrectionService

    base = SettlementBase(store, materials)
    services = [ProcurementFinanceProfiles(store, materials), ProcurementInvoiceService(store, materials),
                ProcurementPayableService(store, materials), ProcurementEconomicTransitions(store, materials),
                ProcurementPurposeCorrectionService(store, materials)]

    @app.get(PREFIX + '/command-status')
    def command_status(action: str, idempotency_key: str, anchor: str | None = None,
                       record_id: str | None = None, user=Depends(principal)):
        if not anchor and not record_id:
            raise ValueError('须明确原命令的真实来源锚点。')
        if anchor and record_id and anchor != record_id:
            raise ValueError('原命令锚点不一致。')
        anchor = anchor or record_id
        with store._read_snapshot() as c:
            user = base.admit(c, user)
            c = scope_reads(c)
            record, resolved = base.resolve(c, user, anchor)
            base.context(c, user, record_ids=[record['id']])
            identifier = stable_id(user.tenant_id, 'procurement-settlement-command', action, idempotency_key)
            rows = base.rows(c, user, COMMANDS, 'command_id', identifier)
            command = rows[0] if rows else None
            ProcurementPurposeCorrectionService(store, materials).validate_replay(c, user, command)
            result = base.replay(c, user, command, anchor=anchor)
            if result is None:
                return {'found': False, 'status': 'not_found', 'result': None, 'anchor': resolved}
            return {**result, 'status': 'completed', 'result': result}

    @app.get(PREFIX + '/summary')
    def summary(anchor: str | None = None, record_id: str | None = None, user=Depends(principal)):
        if not anchor and not record_id:
            raise ValueError('须选择真实采购财务来源。')
        with store._read_snapshot() as c:
            user = base.admit(c, user)
            c = scope_reads(c)
            record, resolved = base.resolve(c, user, anchor or record_id)
            ids = base.context(c, user, record_ids=[record['id']])
            origins = [identifier for identifier in sorted(ids)
                       if base.record(ReadProjection(c), user, identifier)['object_key'] == 'purchase_request']
            actions, reasons = {}, {}
            for service in services:
                result = service.source_actions(c, user, record)
                actions.update(result.get('actions', {})); reasons.update(result.get('action_reasons', result.get('reasons', {})))
            floor = FinancialFloor(base).evaluate(c, user, origins) if origins else {'scopes': [], 'valid': True}
            return {'record': base.present(c, user, record), 'anchor': resolved,
                    'origin_ids': origins, 'financial_floor': floor, 'actions': actions, 'action_reasons': reasons,
                    'bank_status': 'not_connected', 'accounting_status': 'not_connected',
                    'boundary': '本地批准资料与实际来源核对；银行、税务和财务最终结果分别以真实连接观察为准。'}
    return base
