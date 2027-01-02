"""Full deployment only. Wire domain services and their independent maintenance polls.

Core dispatch owns neither the finance scan nor the recovery rules. Existing
service names remain available to full deployments and their route adapters.
"""
import asyncio
import hashlib
import json
import time
from collections import OrderedDict
from datetime import datetime

from hive.store import AccessError, ConflictError, NotFoundError
from hive.supervision import Poll


class _ProcurementSettlementMaintenance:
    """Discover local payables without granting an identity any new authority."""

    def __init__(self, store):
        from hive.enterprise.procurement_payables import ProcurementPayableService

        self.store, self.service = store, ProcurementPayableService(store)
        self._offset = 0
        self._hints = OrderedDict()
        self._clock = time.monotonic

    @staticmethod
    def _today():
        from zoneinfo import ZoneInfo

        return datetime.now(ZoneInfo('Asia/Shanghai')).date().isoformat()

    def _remember_hint(self, key, signature):
        self._hints[key] = (signature, self._clock())
        self._hints.move_to_end(key)
        while len(self._hints) > 512:
            self._hints.popitem(last=False)

    def tick(self, limit=100, *, force=False):
        from hive.enterprise.procurement_finance_contract import PAYABLES
        from hive.enterprise.records import RECORDS

        if type(limit) is not int or not 1 <= limit <= 5000:
            raise ValueError("维护批量大小须为1至5000。")
        if type(force) is not bool:
            raise ValueError('强制巡检标识须为布尔值。')
        snapshots = self.store.query(PAYABLES, limit=limit, offset=self._offset)
        self._offset = self._offset + len(snapshots) if len(snapshots) == limit else 0
        result = {"processed": 0, "payables_checked": 0, "errors": 0}
        grouped = {}
        watermarks = {}
        with self.store._read_snapshot() as connection:
            for snapshot in snapshots:
                try:
                    # This is only discovery metadata, never a grant of access.
                    source = connection.execute('SELECT tenant_id,owner_id,version FROM documents WHERE kind=? AND tenant_id=? AND id=?',
                        (RECORDS, snapshot['tenant_id'], snapshot['source_id'])).fetchone()
                    if source is None:
                        raise NotFoundError('应付的当前实际来源不存在。')
                    identity = (source['tenant_id'], source['owner_id'])
                    grouped.setdefault(identity, []).append((snapshot['id'], snapshot['source_id'], source['version']))
                except (AccessError, NotFoundError, ConflictError, ValueError):
                    result['errors'] += 1
            for tenant_id in {identity[0] for identity in grouped}:
                # _create/_update and lifecycle/policy changes emit these actual
                # events in their own transaction. Count also detects a smaller
                # PostgreSQL event sequence committed after a larger sequence.
                row = connection.execute("SELECT COUNT(*) AS event_count,MAX(id) AS event_id FROM events WHERE tenant_id=? AND "
                    "(source_kind LIKE ? OR source_kind=? OR event_type LIKE ? OR event_type LIKE ?)",
                    (tenant_id, 'enterprise_%', 'member_states', 'enterprise.%', 'identity.%')).fetchone()
                watermarks[tenant_id] = (row['event_count'], row['event_id'])
        today = self._today()
        for identity, selected in grouped.items():
            payable_ids = sorted(row[0] for row in selected)
            batch = hashlib.sha256(json.dumps(payable_ids, separators=(',', ':')).encode()).hexdigest()
            key = (*identity, batch)
            signature = (watermarks[identity[0]], today,
                hashlib.sha256(json.dumps(sorted(selected), separators=(',', ':')).encode()).hexdigest())
            previous = self._hints.get(key)
            if not force and previous and previous[0] == signature and 0 <= self._clock() - previous[1] < 30:
                self._hints.move_to_end(key)
                continue
            try:
                user = self.store.principal(identity[1])
                if user.tenant_id != identity[0]:
                    raise AccessError("原财务责任人已不属于当前团队。")
                # maintain rechecks active membership and complete source ACLs in
                # its own transaction. Never substitute a team administrator.
                maintained = self.service.maintain(user, payable_ids=payable_ids)
                result["payables_checked"] += maintained["payables_checked"]
                result["processed"] += 1
                if maintained['payables_checked'] == len(payable_ids):
                    # Cache only a pre-pass work watermark, not permissions or
                    # results. A write concurrent with this pass triggers again.
                    self._remember_hint(key, signature)
                else:
                    self._hints.pop(key, None)
            except (AccessError, NotFoundError, ConflictError, ValueError):
                self._hints.pop(key, None)
                result["errors"] += 1
            except Exception:
                self._hints.pop(key, None)
                import logging

                logging.getLogger(__name__).exception("Local procurement settlement maintenance failed")
                result["errors"] += 1
        return result


class _EnterpriseOperationRecovery:
    """Normal Worker compensation for confirmed, same-generation prior effects."""

    def __init__(self, runtime):
        self.runtime, self.cursor = runtime, ""

    def tick(self, limit=100):
        if type(limit) is not int or not 1 <= limit <= 5000:
            raise ValueError("企业回执补偿批次须为1至5000。")
        runtime, store = self.runtime, self.runtime.store
        with store._read_snapshot() as c:
            rows = list(c.execute("SELECT tenant_id,owner_id,id FROM documents WHERE kind=? AND id>? AND "
                + store._json_text_field("status") + "=? AND " + store._json_text_field("blocked_reason")
                + "=? ORDER BY id LIMIT ?", ("tasks", self.cursor, "blocked", "external_write", limit)))
        self.cursor = rows[-1]["id"] if len(rows) == limit else ""
        result = {"checked": 0, "resumed": 0, "errors": 0}
        for row in rows:
            result["checked"] += 1
            try:
                user = store.principal(row["owner_id"])
                if user.tenant_id != row["tenant_id"]:
                    raise AccessError("原任务的团队身份已经变化。")
                task = store.get("tasks", row["id"], user)
                result["resumed"] += int(runtime.recover_enterprise_stall(user, task))
            except (AccessError, ConflictError, NotFoundError, ValueError):
                result["errors"] += 1
            except Exception:  # noqa: BLE001 - isolate one universe's storage failure, never claim success
                # A single damaged universe must not abort other roots, even
                # when its storage/proof adapter is temporarily unavailable.
                result["errors"] += 1
        return result


def attach(runtime):
    store = runtime.store
    from hive.enterprise.processes import ProcessService

    runtime.enterprise_processes = ProcessService(store, runtime)
    from hive.enterprise.fulfillment import FulfillmentService

    runtime.enterprise_fulfillment = FulfillmentService(store, runtime)
    from hive.enterprise.reconciliation import ReconciliationService

    runtime.enterprise_reconciliation = ReconciliationService(store)
    from hive.enterprise.work_items import WorkItemService

    runtime.enterprise_work_items = WorkItemService(store, runtime)
    from hive.enterprise.work_views import WorkViewService

    runtime.enterprise_work_views = WorkViewService(store, runtime, work_items=runtime.enterprise_work_items)
    from hive.enterprise.workforce_privacy import WorkforcePrivacyService

    runtime.enterprise_workforce_privacy = WorkforcePrivacyService(store, runtime)
    runtime.enterprise_procurement_settlement = _ProcurementSettlementMaintenance(store)
    from hive.enterprise.supplier_governance_maintenance import SupplierGovernanceWorker

    runtime.enterprise_supplier_governance = SupplierGovernanceWorker(store)
    from hive.enterprise.tool_review_waits import EnterpriseReviewWaits

    runtime.enterprise_review_waits = EnterpriseReviewWaits(store)
    runtime.enterprise_operation_recovery = _EnterpriseOperationRecovery(runtime)
    from hive.enterprise.proposal_worker import ProposalWorker

    runtime.enterprise_proposals = ProposalWorker(store, runtime.tools)


def start(runtime):
    # Retain the order of interdependent maintenance operations. Independent
    # backoff prevents one failing domain from throttling the other eight.
    services = (
        ("process", runtime.enterprise_processes),
        ("fulfillment", runtime.enterprise_fulfillment),
        ("reconciliation", runtime.enterprise_reconciliation),
        ("work_items", runtime.enterprise_work_items),
        ("work_views", runtime.enterprise_work_views),
        ("procurement_settlement", runtime.enterprise_procurement_settlement),
        ("supplier_governance", runtime.enterprise_supplier_governance),
        ("review_waits", runtime.enterprise_review_waits),
        ("enterprise_operation_recovery", runtime.enterprise_operation_recovery),
    )
    return runtime.supervisor.start(*(
        Poll(f"enterprise.{name}", lambda svc=service: asyncio.to_thread(svc.tick))
        for name, service in services
    ))
