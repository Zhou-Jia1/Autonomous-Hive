"""Read-only adapters. Source services remain the only business state machines."""
from datetime import UTC, datetime

from hive.enterprise.read_scope import scope_reads
from hive.enterprise.records import stable_id
from hive.enterprise.revenue_base import COLUMNS
from hive.identity import active_principal
from hive.store import AccessError, NotFoundError

KINDS = {"process": "enterprise_processes", "fulfillment": "enterprise_fulfillment_plans",
         "reconciliation": "enterprise_reconciliation_cases", "task": "tasks"}
SOURCE_BY_KIND = {value: key for key, value in KINDS.items()}


class WorkItemSources:
    def __init__(self, store, runtime=None):
        from hive.enterprise.fulfillment import FulfillmentService
        from hive.enterprise.processes import ProcessService
        from hive.enterprise.reconciliation import ReconciliationService

        self.store = store
        self.processes = getattr(runtime, "enterprise_processes", None) or ProcessService(store, runtime)
        self.fulfillment = getattr(runtime, "enterprise_fulfillment", None) or FulfillmentService(store, runtime)
        self.reconciliation = getattr(runtime, "enterprise_reconciliation", None) or ReconciliationService(store)

    def raw(self, c, tenant, source, identifier):
        row = c.execute(f"SELECT {COLUMNS} FROM documents WHERE kind=? AND id=? AND tenant_id=?",
                        (KINDS[source], identifier, tenant)).fetchone()
        if row is None:
            raise NotFoundError("事项来源不存在。")
        return self.store._document(row)

    def recipients(self, row):
        kind = SOURCE_BY_KIND[row["kind"]]
        if kind == "process":
            return sorted({row["owner_id"], *row.get("assignee_ids", [])}) if row["status"] == "waiting_approval" else []
        if kind in {"fulfillment", "reconciliation"}:
            return sorted({row["owner_id"], row["assignee_id"]})
        return [row["owner_id"]] if not row.get("parent_id") else []

    def read(self, c, user, source, identifier):
        c = scope_reads(c)
        user = active_principal(self.store, c, user)
        row = self.raw(c, user.tenant_id, source, identifier)
        task_id, due, zone = None, None, "Asia/Shanghai"
        if source == "process":
            self.processes._access(c, row, user)
            view = self.processes._public(row, c, user)
            if view.get("restricted"):
                raise AccessError("当前无权完整读取事项来源。")
            active = row["status"] == "waiting_approval" and user.user_id in row["assignee_ids"]
            active = active and user.user_id not in row.get("approvals", {}).get(row.get("current_node"), [])
            source_open = row["status"] == "waiting_approval"
            transitions = [(h.get("at"), h.get("action"), h.get("node_id")) for h in row.get("history", [])
                           if h.get("action") in {"transfer", "retry"}]
            stage = stable_id(row.get("current_node"), transitions, row.get("assignee_ids"))
            title, status = row.get("record_title", "业务审批"), row["status"]
            actions = ["approve", "reject", "transfer"] if active else []
            endpoint = f"/api/enterprise/processes/{identifier}/actions"
            record_id = row["record_id"]
            responsible = [identifier for identifier in row["assignee_ids"]
                           if identifier not in row.get("approvals", {}).get(row.get("current_node"), [])]
        elif source == "fulfillment":
            view = self.fulfillment._public(c, user, row)
            active = row["state"] not in {"completed", "cancelled"} and user.user_id in self.recipients(row)
            source_open = row["state"] not in {"completed", "cancelled"}
            invalidations = [h["at"] for h in row.get("history", [])
                             if h.get("action") == "completion_invalidated" and h.get("generation") == row["generation"]]
            stage = (stable_id(row["generation"], "completion_invalidated", invalidations)
                     if invalidations else stable_id(row["generation"]))
            title, status = row["title"], row["state"]
            due, zone = row.get("deadline_at"), row.get("timezone", zone)
            actions = [key for key, allowed in view["actions"].items() if allowed]
            endpoint = f"/api/enterprise/fulfillment/plans/{identifier}/actions"
            record_id = row["record_id"]
            responsible = [row["assignee_id"]]
        elif source == "reconciliation":
            view = self.reconciliation._public(c, user, row)
            active = view["state"] != "resolved" and user.user_id in self.recipients(row)
            source_open = view["state"] != "resolved"
            transitions = [h for h in row.get("history", []) if h.get("action") in {"reopen", "reopened_by_facts", "assign"}]
            stage = stable_id([(h.get("at"), h.get("action")) for h in transitions], row["assignee_id"])
            title, status = row.get("title", "业务对账核查"), view["state"]
            zone = row.get("origin", {}).get("timezone", zone)
            if row.get("current", {}).get("due_date"):
                from zoneinfo import ZoneInfo
                due = datetime.fromisoformat(row["current"]["due_date"] + "T23:59:59").replace(
                    tzinfo=ZoneInfo(zone)).astimezone(UTC).isoformat()
            actions = ["start", "comment", "assign", "resolve"] if active and view["can_manage"] else []
            endpoint = f"/api/enterprise/reconciliation/cases/{identifier}/actions"
            record_id = row["record_id"]
            responsible = [row["assignee_id"]]
        else:
            row = self.store._get(c, "tasks", identifier, user)
            if user.user_id != row["owner_id"] or row.get("parent_id"):
                raise AccessError("任务事项仅属于实际根任务所有者。")
            status = row["status"]
            active = status in {"waiting_input", "intervention_required", "needs_attention"}
            help_request = row.get("help_request")
            active = active or (status == "blocked" and isinstance(help_request, dict)
                                and help_request.get("resolution") == "human_required"
                                and bool(help_request.get("summary")))
            if row.get("enterprise_proposal_state") == "approved_handover" and status != "completed":
                from hive.enterprise.proposal_handover_acceptance import HandoverAcceptanceService
                active = bool(HandoverAcceptanceService(self.store)._view(c, user, identifier).get("available"))
            source_open = active
            stage = stable_id(status, row.get("enterprise_proposal_state"), row.get("lease_epoch", 0))
            title, task_id = row.get("title", "任务待处理"), identifier
            record_id = row.get("enterprise_record_id")
            actions, endpoint = [], None
            responsible = [row["owner_id"]]
        return {"source": source, "source_id": identifier, "source_version": row["version"],
                "source_owner_id": row["owner_id"], "record_id": record_id, "task_id": task_id,
                "stage": stage, "title": title, "source_status": status, "active": active,
                "source_open": source_open,
                "responsible_user_ids": sorted(set(responsible)),
                "due_at": due, "timezone": zone, "actions": actions, "action_endpoint": endpoint,
                "href": f"/legacy/?task={identifier}" if source == "task" else f"/legacy/enterprise.html?record={record_id}",
                "source_updated_at": row["updated_at"]}
