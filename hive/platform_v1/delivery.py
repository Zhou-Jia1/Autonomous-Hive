"""Local transactional consumers. Receipts never imply external broker delivery."""
from collections import Counter
from datetime import UTC, datetime, timedelta
import json
import time

from .catalog import definitions
from .contracts import PlatformError, now_iso

CONSUMER = "platform.activity.v1"
ORG_EVENTS = frozenset("""
company_created position_created department_created department_updated assignment_created
assignment_ended role_created role_granted role_revoked delegation_created delegation_revoked
field_rules_updated policy_updated
""".split())
DUE = "o.state IN ('pending','retry') AND o.updated_at<=?"


class InvalidEvent(Exception):
    """Quarantine a contract error without exporting the event body."""


class EventDelivery:
    """Each savepoint contains one receipt and its projections, within the outbox transaction."""

    def __init__(self, repo):
        self.repo = repo
        self.entities = frozenset(item["key"] for item in definitions())

    def _links(self, event):
        topic = event["topic"]
        payload = json.loads(event["payload"])
        if not isinstance(payload, dict):
            raise InvalidEvent
        if topic in ORG_EVENTS or topic.startswith(("platform.organization.", "platform.notification.")):
            return set()
        if topic == "platform.records.output":
            if (payload.get("entity") not in self.entities or payload.get("action") not in {"print", "export"}
                    or type(payload.get("count")) is not int or payload["count"] < 0
                    or event["resource_id"] != payload.get("manifest_id")):
                raise InvalidEvent
            return set()
        if topic in {"finance.sales_rule.published", "finance.purchase_rule.published", "finance.cost_rule.published"}:
            if (set(payload) != {"version", "enabled"} or type(payload["version"]) is not int
                    or payload["version"] < 1 or type(payload["enabled"]) is not bool):
                raise InvalidEvent
            return set()  # A company configuration change has no document timeline.
        workflow = topic.startswith("platform.workflow.")
        if workflow and topic not in ("platform.workflow.started", "platform.workflow.completed"):
            return set()
        entity, record = payload.get("entity"), payload.get("record_id")
        if (not isinstance(entity, str) or entity not in self.entities
                or not isinstance(record, str) or not record):
            raise InvalidEvent
        links = {(entity, record)}
        if topic == "erp.inventory.moved":
            if event["resource_id"] != payload.get("move_id"):
                raise InvalidEvent
            if entity in {"erp.sales_order", "erp.delivery", "erp.sales_return"}:
                order = payload.get("sales_order_id")
                shipment = payload.get("delivery_id")
                if (not isinstance(order, str) or not order or (entity == "erp.sales_order" and record != order)
                        or (entity == "erp.delivery" and shipment is not None and shipment != record)):
                    raise InvalidEvent
                links.add(("erp.sales_order", order))
                if shipment is not None:
                    if not isinstance(shipment, str) or not shipment:
                        raise InvalidEvent
                    links.add(("erp.delivery", shipment))
                return links
            receipt = payload.get("receipt_id")
            if (entity not in ("erp.receipt", "mes.inspection") or not isinstance(receipt, str)
                    or not receipt or (entity == "erp.receipt" and record != receipt)):
                raise InvalidEvent
            links.add(("erp.receipt", receipt))
        elif not workflow and (not topic.startswith(entity + ".") or record != event["resource_id"]):
            raise InvalidEvent
        return links

    def _project(self, c, event):
        for entity, record_id in self._links(event):
            c.execute("""INSERT INTO platform_activity
                (tenant_id,event_id,entity,record_id,topic,created_at) VALUES(?,?,?,?,?,?)""",
                      (event["tenant_id"], event["event_id"], entity, record_id,
                       event["topic"], event["created_at"]))

    def _apply(self, c, row, now):
        key = (row["tenant_id"], row["event_id"])
        attempts = row["attempts"] + 1
        stamp = now.isoformat(timespec="microseconds")
        c.execute("SAVEPOINT consume_event")
        try:
            fresh = c.execute("""INSERT INTO platform_event_receipts
                (tenant_id,event_id,consumer,processed_at) VALUES(?,?,?,?) ON CONFLICT DO NOTHING""",
                              (*key, CONSUMER, stamp)).rowcount == 1
            if fresh:
                self._project(c, row)
            state, code = "delivered", None
        except Exception as error:
            c.execute("ROLLBACK TO SAVEPOINT consume_event")
            fresh = False
            permanent = isinstance(error, (InvalidEvent, json.JSONDecodeError))
            state = "dead" if permanent or attempts >= 5 else "retry"
            code = "INVALID_CONTRACT" if permanent else "PROJECTION_FAILED"
            if state == "retry":
                # In retry state updated_at is the next eligible UTC time.
                stamp = (now + timedelta(seconds=2 ** attempts)).isoformat(timespec="microseconds")
        finally:
            c.execute("RELEASE SAVEPOINT consume_event")
        c.execute("""UPDATE platform_outbox SET state=?,attempts=?,last_error_code=?,updated_at=?
                     WHERE tenant_id=? AND event_id=?""", (state, attempts, code, stamp, *key))
        return fresh

    def pump(self, batch=64):
        if type(batch) is not int or not 1 <= batch <= 500:
            raise ValueError("Invalid delivery batch")
        with self.repo.read() as c:
            if c.execute("SELECT 1 FROM platform_outbox o WHERE " + DUE + " LIMIT 1",
                         (now_iso(),)).fetchone() is None:
                return 0
        sql = """SELECT e.tenant_id,e.event_id,e.resource_id,e.topic,e.payload,e.created_at,o.attempts
                 FROM platform_outbox o JOIN platform_events e
                 ON e.tenant_id=o.tenant_id AND e.event_id=o.event_id WHERE """ + DUE + """
                 ORDER BY o.updated_at,o.tenant_id,o.event_id LIMIT ?"""
        if hasattr(self.repo.store, "pool"):
            sql += " FOR UPDATE OF o SKIP LOCKED"
        totals, processed = Counter(), 0
        with self.repo.transaction() as c:
            deadline = time.monotonic() + 0.1
            now = datetime.now(UTC)
            for row in c.execute(sql, (now.isoformat(timespec="microseconds"), batch)).fetchall():
                if self._apply(c, row, now):
                    totals[row["tenant_id"], row["topic"]] += 1
                processed += 1
                if time.monotonic() >= deadline:
                    break
            # Lock counters in one order even with multiple PostgreSQL consumers.
            for (tenant, topic), count in sorted(totals.items()):
                c.execute("""INSERT INTO platform_event_totals(tenant_id,topic,total) VALUES(?,?,?)
                    ON CONFLICT(tenant_id,topic) DO UPDATE SET total=platform_event_totals.total+excluded.total""",
                          (tenant, topic, count))
        return processed

    @staticmethod
    def redrive(c, ctx, event_id, updated_at):
        # Replays can only rebuild local projections, never invoke a business command.
        changed = c.execute("""UPDATE platform_outbox SET state='pending',updated_at=?,attempts=0,last_error_code=NULL
            WHERE tenant_id=? AND event_id=? AND state='dead' AND updated_at=?
            AND EXISTS(SELECT 1 FROM platform_events e WHERE e.tenant_id=platform_outbox.tenant_id
            AND e.event_id=platform_outbox.event_id AND e.company_id=? AND e.dept_id=?)""",
            (now_iso(), ctx.tenant_id, event_id, updated_at, ctx.company_id, ctx.dept_id))
        if changed.rowcount != 1:
            raise PlatformError(409, "REPLAY_CONFLICT", "事件不可重投或状态已变化")
        return {"id": event_id, "state": "pending"}
