"""Approved project impacts and evidence-bound operational handover.

Parent records remain historical originals. This module changes independent
execution facts, never the parent's scope, dates or approval state.
"""
from __future__ import annotations

import json
from datetime import date
from decimal import Decimal, localcontext

from fastapi import Depends

from hive.enterprise.apps import CURRENCY
from hive.enterprise.decimal_values import decimal_value
from hive.enterprise.materials import RecordMaterials
from hive.enterprise.procurement import rendered
from hive.enterprise.project_cost import ProjectCostService
from hive.enterprise.project_governance_models import (
    AcceptHandoff,
    CloseProject,
    CreateChange,
    CreateCloseout,
    CreateIssue,
    HandoffAction,
    IssueAction,
)
from hive.enterprise.records import RECORDS, RecordService, current_user, lock_key, stable_id
from hive.enterprise.revenue import RevenueService
from hive.enterprise.revenue_base import ACCEPTANCES, COLUMNS, ReadProjection
from hive.identity import active_principal, membership_guard
from hive.store import AccessError, ConflictError, NotFoundError, Principal, utc_now

ISSUES = "enterprise_project_issues"
CHANGES = "enterprise_project_change_applications"
CLOSEOUTS = "enterprise_project_closeouts"
HANDOFFS = "enterprise_project_closeout_handoffs"
COMMANDS = "enterprise_project_governance_commands"
BOUNDARY = "项目执行与本地成果交接；不代表专业会计关账、客户独立签署或自动接管外部系统。"
CREATE_ACTIONS = {"create_change": "project_change", "create_closeout": "project_closeout"}
ACTIONS = {"issue_create", "issue_action", "create_change", "create_closeout", "handoff_accept", "close", "handoff_complete"}


def _json(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _date(value):
    if not isinstance(value, str) or date.fromisoformat(value).isoformat() != value:
        raise ValueError("日期须使用YYYY-MM-DD。")
    return value


def _money(value, currency):
    if currency not in CURRENCY["options"]:
        raise ValueError("请选择支持的明确币种，不隐式换汇。")
    amount = decimal_value(value)
    with localcontext() as context:
        context.prec = 200
        if amount != amount.quantize(Decimal(1) if currency == "JPY" else Decimal("0.01")):
            raise ValueError("费用影响超出币种分位，不能静默舍入。")
    return amount


class ProjectGovernanceService:
    def __init__(self, store, execution, materials=None):
        self.store, self.execution = store, execution
        self.records = RecordService(store)
        self.materials = materials or RecordMaterials(store)
        self.revenue = RevenueService(store, self.materials)
        self.costs = ProjectCostService(store, self.materials)
        self.reviews = None
        execution.governance = self

    def _admit(self, connection, user):
        membership_guard(self.store, connection, user.tenant_id)
        return current_user(self.store, connection, user)

    def _rows(self, connection, user, kind, field=None, value=None):
        sql, args = f"SELECT {COLUMNS} FROM documents WHERE tenant_id=? AND kind=?", [user.tenant_id, kind]
        if field:
            sql += " AND " + self.store._json_field(field) + "=?"
            args.append(self.store._query_argument(value, True))
        return [self.store._document(row) for row in connection.execute(sql + " ORDER BY created_at,id", args)]

    def _raw(self, connection, user, kind, identifier):
        row = connection.execute(f"SELECT {COLUMNS} FROM documents WHERE kind=? AND id=? AND tenant_id=?", (kind, identifier, user.tenant_id)).fetchone()
        if row is None:
            raise NotFoundError("项目治理资料不存在。")
        return self.store._document(row)

    def _record(self, connection, user, identifier, *, write=False):
        record = self.store._get(connection, RECORDS, identifier, user)
        self.records.policy.require(connection, user, record, "domain" if write else "read", full=True)
        return record

    def _locked(self, connection, user, identifiers, *, write=False):
        return {identifier: self._record(connection, user, identifier, write=write) for identifier in sorted(set(identifiers))}

    @staticmethod
    def _content(record):
        return stable_id({key: record.get(key) for key in ("title", "values", "schema_revision", "schema_snapshot", "object_key", "status", "scope", "owner_id", "material_ids", "active_process_id")})

    def _source(self, connection, user, kind, identifier, *, approved=True):
        record = self._record(connection, user, identifier)
        review_closeout = (kind == "project_closeout" and self.reviews is not None
                           and record["object_key"] == "project_review" and self.reviews.is_closeout_source(record))
        if (record["object_key"] != kind and not review_closeout) or (approved and (record["status"] != "approved" or record.get("active_process_id"))):
            raise ConflictError("请使用已完成审批的对应业务来源。")
        return record

    @staticmethod
    def _same_scope(records):
        records = list(records)
        if len({r["scope"] for r in records}) != 1 or records[0]["scope"] == "private" and len({r["owner_id"] for r in records}) != 1:
            raise AccessError("项目治理全链须保持相同范围，私有来源须属于同一所有者。")

    def _project(self, connection, user, identifier, *, write=False):
        record = self._record(connection, user, identifier, write=write)
        if record["object_key"] != "project" or record["status"] != "approved" or record.get("active_process_id"):
            raise ConflictError("项目须完成审批且没有活动流程。")
        return record

    @staticmethod
    def _version(document, expected):
        if document["version"] != expected:
            raise ConflictError("当前版本已改变，请先核对原结果再刷新处理。")

    def _head(self, connection, user, project_id):
        from hive.enterprise.project_execution import HEADS
        rows = self._rows(connection, user, HEADS, "project_id", project_id)
        return rows[0] if rows else None

    def _plan(self, connection, user, identifier):
        from hive.enterprise.project_execution import PLANS
        return self._raw(connection, user, PLANS, identifier)

    def _current(self, connection, user, project, *, open_only=True):
        head = self._head(connection, user, project["id"])
        if not head or open_only and head["state"] != "active":
            raise ConflictError("请先发布有效执行计划，已结项项目不能新建执行。")
        return head, self._plan(connection, user, head["current_plan_id"])

    def _authorize_plan(self, connection, user, plan, *, write=False):
        records = self.execution._check_plan(ReadProjection(connection), user, plan, write=write)
        self._same_scope(records.values())
        return records

    def _assignee(self, connection, user, identifier, records):
        target = active_principal(self.store, connection, Principal(identifier, user.tenant_id, "", ""))
        for record in records:
            self.records.policy.require(ReadProjection(connection), target, record, "read", full=True)
        return target

    def _command(self, connection, user, action, key, fingerprint):
        identifier = stable_id(user.tenant_id, "project-governance-command", action, key)
        lock_key(self.store, connection, identifier)
        entries = self._rows(connection, user, COMMANDS, "command_id", identifier)
        if entries and entries[0]["fingerprint"] != fingerprint:
            raise ConflictError("原请求标识已用于不同项目治理命令。")
        return identifier, entries[0] if entries else None

    def _create(self, connection, user, main, kind, identifier, values):
        return self.store._create(connection, kind, {**values, "actor_id": user.user_id, "recorded_at": utc_now()}, user, main["scope"], None, identifier)

    def _save(self, connection, user, project, identifier, fingerprint, action, kind, result):
        self._create(connection, user, project, COMMANDS, identifier, {"command_id": identifier, "fingerprint": fingerprint,
            "action": action, "result_kind": kind, "result_id": result["id"], "project_id": project["id"]})

    def _touch(self, connection, user, records):
        for identifier in sorted(records):
            record = records[identifier]
            record = self.store._update(connection, record, user, {"domain_locks": {**record.get("domain_locks", {}), "project_controls": True}}, record["version"])
            self.records._revision(connection, user, record, "project_execution_governance")
            records[identifier] = record

    def _domain(self, connection, user, project):
        try:
            self.records.policy.require(ReadProjection(connection), user, project, "domain", full=True)
            return True
        except (AccessError, NotFoundError):
            return False

    def _issue_public(self, connection, user, issue):
        project = self._project(ReadProjection(connection), user, issue["project_id"])
        if not self.store._readable(issue, user):
            raise AccessError("当前无权读取此私有项目事项。")
        result = {key: value for key, value in issue.items() if key not in {"kind", "tenant_id", "owner_id", "scope", "task_id"}}
        result["kind"] = issue["issue_kind"]
        can = user.user_id in {issue["owner_id"], issue["assignee_id"]} or self._domain(connection, user, project)
        head = self._head(ReadProjection(connection), user, project["id"])
        open_project = not head or head["state"] != "closed"
        result["actions"] = {action: can and (open_project or action == "comment") and (action == "reopen" if issue["state"] in {"resolved", "cancelled"} else action != "reopen")
                             for action in ("start", "comment", "assign", "resolve", "reopen")}
        return result

    def create_issue(self, user, request):
        body = request if isinstance(request, CreateIssue) else CreateIssue.model_validate(request)
        _date(body.due_date)
        _money(body.cost_impact, body.currency)
        fingerprint = stable_id(body.model_dump())
        with self.store._transaction() as connection:
            user = self._admit(connection, user)
            command, replay = self._command(connection, user, "issue_create", body.idempotency_key, fingerprint)
            self.execution.guard_project(connection, user, body.project_id)
            project = self._project(connection, user, body.project_id, write=True)
            if replay:
                return self._recover(connection, user, replay, replayed=True)
            self._version(project, body.version)
            self._current(connection, user, project)
            self._assignee(connection, user, body.assignee_id, [project])
            values = body.model_dump(exclude={"version", "idempotency_key", "kind"})
            issue = self._create(connection, user, project, ISSUES, stable_id(user.tenant_id, "project-issue", body.idempotency_key), {
                **values, "issue_kind": body.kind, "state": "open", "history": [{"action": "created", "actor_id": user.user_id, "at": utc_now(), "evidence": body.evidence}]})
            self._touch(connection, user, {project["id"]: project})
            self._save(connection, user, project, command, fingerprint, "issue_create", ISSUES, issue)
            return {"issue": self._issue_public(connection, user, issue), "replayed": False}

    def issue_action(self, user, identifier, request):
        body = request if isinstance(request, IssueAction) else IssueAction.model_validate(request)
        if (body.action == "assign") != (body.assignee_id is not None):
            raise ValueError("仅转交操作须指定新的接收人。")
        fingerprint = stable_id(identifier, body.model_dump())
        with self.store._transaction() as connection:
            user = self._admit(connection, user)
            command, replay = self._command(connection, user, "issue_action", body.idempotency_key, fingerprint)
            issue = self._raw(connection, user, ISSUES, identifier)
            self.execution.guard_project(connection, user, issue["project_id"])
            project = self._project(connection, user, issue["project_id"])
            if replay:
                return self._recover(connection, user, replay, replayed=True)
            public = self._issue_public(connection, user, issue)
            self._version(issue, body.version)
            head = self._head(ReadProjection(connection), user, project["id"])
            if head and head["state"] == "closed" and body.action != "comment":
                raise ConflictError("已结项项目的剩余事项请通过明确接收后的跟踪入口办理。")
            if not public["actions"].get(body.action):
                raise AccessError("仅当前负责人或具有完整领域权限的管理人可处理此状态。")
            changes = {"history": issue["history"] + [{"action": body.action, "actor_id": user.user_id,
                "at": utc_now(), "evidence": body.evidence, "assignee_id": body.assignee_id}]}
            if body.action == "assign":
                changes["assignee_id"] = self._assignee(connection, user, body.assignee_id, [project]).user_id
            elif body.action in {"start", "resolve", "reopen"}:
                changes["state"] = {"start": "in_progress", "resolve": "resolved", "reopen": "open"}[body.action]
            issue = self.store._update(connection, issue, user, changes, issue["version"])
            self._save(connection, user, project, command, fingerprint, "issue_action", ISSUES, issue)
            return {"issue": self._issue_public(connection, user, issue), "replayed": False}

    def _recover_source(self, user, key, object_key, digest):
        found = self.records.create_status(user, key)
        if found["found"]:
            record = found["record"]
            if record["object_key"] != object_key or record.get("values", {}).get("request_digest") != digest:
                raise ConflictError("原创建标识已用于其他完整请求。")
            with self.store._read_snapshot() as connection:
                self._record(connection, user, record["id"])
                self._project(connection, user, record["values"]["project_id"])
            return {"record": record, "replayed": True}
        return None

    def create_change(self, user, request):
        body = request if isinstance(request, CreateChange) else CreateChange.model_validate(request)
        _money(body.cost_delta, body.currency)
        _date(body.due_date_before)
        _date(body.due_date_after)
        digest = stable_id(body.model_dump())
        if replay := self._recover_source(user, body.idempotency_key, "project_change", digest):
            return replay
        with self.store._read_snapshot() as connection:
            user = self._admit(connection, user)
            project = self._project(connection, user, body.project_id, write=True)
            self._version(project, body.version)
            _, plan = self._current(connection, user, project)
            if plan["id"] != body.from_plan_id:
                raise ConflictError("变更须明确关联当前生效计划。")
            target = self._source(connection, user, "project_plan", body.to_plan_record_id)
            if target["values"]["project_id"] != project["id"]:
                raise ValueError("变更新计划不属于此项目。")
            self._same_scope([project, target])
        values = body.model_dump(exclude={"version", "idempotency_key"})
        values = {key: value for key, value in values.items() if value is not None}
        values["request_digest"] = digest
        record = self.records.create(user, {"object_key": "project_change", "title": "项目变更 · " + target["title"],
            "scope": project["scope"], "values": values, "idempotency_key": body.idempotency_key})
        return {"record": record, "replayed": False}

    def publish_references(self, connection, user, change_id):
        if not change_id:
            return set()
        candidate = self._record(ReadProjection(connection), user, change_id)
        if candidate["object_key"] == "project_review":
            if self.reviews is None:
                raise ConflictError("复核恢复服务不可用。")
            return self.reviews.publish_references(connection, user, change_id)
        source = self._source(ReadProjection(connection), user, "project_change", change_id)
        return {source["id"], source["values"]["to_plan_record_id"], *[source["values"][key]
            for key in ("baseline_from_id", "baseline_to_id") if source["values"].get(key)]}

    def validate_change_locked(self, connection, user, change_id, previous_plan, new_source, packages, records, *, approval_version=None, recovery_request=None):
        if not change_id or previous_plan is None:
            raise ConflictError("替换计划须提供经过批准的变更，不能隐式覆盖。")
        source = records[change_id]
        if source["object_key"] == "project_review":
            if self.reviews is None or recovery_request is None:
                raise ConflictError("请从已批准复核方案的应用入口恢复项目。")
            return self.reviews.validate_recovery_locked(connection, user, change_id, previous_plan, new_source, packages, records, approval_version=approval_version)
        if source["object_key"] != "project_change" or source["status"] != "approved" or source.get("active_process_id"):
            raise ConflictError("计划变更尚未批准。")
        values = source["values"]
        project = records[previous_plan["project_id"]]
        self.records.policy.require(ReadProjection(connection), user, source, "domain", full=True)
        self._same_scope([source, project, new_source])
        if values["project_id"] != project["id"] or values["from_plan_id"] != previous_plan["id"] or values["to_plan_record_id"] != new_source["id"]:
            raise ConflictError("批准变更不对应当前计划与拟发布版本。")
        if self._rows(connection, user, CHANGES, "source_record_id", source["id"]):
            raise ConflictError("此批准变更已经应用，不能重复用于后续计划。")
        impact = self._validate_impacts(connection, user, values, previous_plan, new_source, packages, records)
        return {"source_record_id": source["id"], "source_content": self._content(source), "project_id": project["id"],
                "previous_plan_id": previous_plan["id"], "target_plan_record_id": new_source["id"], **impact}

    def _validate_impacts(self, connection, user, values, previous_plan, new_source, packages, records):
        """Validate actual effects without inventing another approval record type."""
        project = records[previous_plan["project_id"]]
        new_packages = [p.model_dump() if hasattr(p, "model_dump") else p for p in packages]
        old_due = max(item["end_date"] for item in previous_plan["packages"])
        new_due = max(item["end_date"] for item in new_packages)
        if values["due_date_before"] != old_due or values["due_date_after"] != new_due:
            raise ConflictError("批准的期限影响与工作包实际起止不一致。")
        delta = _money(values["cost_delta"], values["currency"])
        old_source_id = previous_plan.get("funding_baseline_record_id")
        funding = self.costs._baseline(ReadProjection(connection), user, project["id"])
        current_source_id = funding["baseline_record_id"] if funding else None
        if values.get("baseline_from_id") != old_source_id or values.get("baseline_to_id") != current_source_id:
            raise ConflictError("变更资金影响须对应原计划基线和当前实际启用的批准基线。")
        old_amount, new_amount = Decimal(0), Decimal(0)
        for key, identifier in (("old", old_source_id), ("new", current_source_id)):
            if identifier:
                baseline = records.get(identifier) or self._record(ReadProjection(connection), user, identifier)
                if baseline["object_key"] != "project_baseline" or baseline["status"] != "approved" or baseline["values"]["project_id"] != project["id"] or baseline["values"]["currency"] != values["currency"]:
                    raise ConflictError("变更资金基线与项目或币种不一致。")
                self._same_scope([project, baseline])
                if key == "old":
                    old_amount = _money(baseline["values"]["amount"], values["currency"])
                else:
                    new_amount = _money(baseline["values"]["amount"], values["currency"])
        with localcontext() as context:
            context.prec = 200
            if new_amount - old_amount != delta:
                raise ConflictError("批准费用影响与实际资金基线增减不一致，不能假增预算。")
        if not values["scope_impact"].strip() or not values["reason"].strip():
            raise ValueError("变更须明确说明范围影响与批准依据。")
        return {"scope_impact": values["scope_impact"], "old_scope": previous_plan.get("scope_statement"),
                "new_scope": new_source["values"]["scope_statement"], "cost_delta": rendered(delta), "currency": values["currency"],
                "due_date_before": old_due, "due_date_after": new_due, "reason": values["reason"]}

    def mark_change_applied(self, connection, user, projection, plan):
        if projection.get("recovery"):
            if self.reviews is None:
                raise ConflictError("复核恢复服务不可用。")
            return self.reviews.mark_applied(connection, user, projection, plan)
        project = self._project(ReadProjection(connection), user, plan["project_id"])
        return self._create(connection, user, project, CHANGES, stable_id(user.tenant_id, "project-change-applied", projection["source_record_id"]),
                            {**projection, "plan_id": plan["id"], "applied_at": utc_now()})

    def _works(self, connection, user, plan):
        from hive.enterprise.project_execution import WORKS
        return self._rows(connection, user, WORKS, "plan_id", plan["id"])

    def _facts(self, connection, user, project, plan):
        self._authorize_plan(connection, user, plan)
        works = self._works(connection, user, plan)
        issues = self._rows(connection, user, ISSUES, "project_id", project["id"])
        for work in works:
            self.execution._work_public(ReadProjection(connection), user, work)
        for issue in issues:
            self._issue_public(ReadProjection(connection), user, issue)
        # The archive retains these exact facts. Handoff progress later belongs
        # to separate accepted work, not a rewrite of this execution snapshot.
        facts = {"project_content": self._content(project), "plan_id": plan["id"],
            "source_content": self._content(self._record(ReadProjection(connection), user, plan["source_record_id"])),
            "works": [{key: value for key, value in work.items() if key not in {"created_at", "updated_at"}} for work in works],
            "issues": [{key: value for key, value in issue.items() if key not in {"created_at", "updated_at"}} for issue in issues]}
        return facts, stable_id(facts), works, issues

    def _acceptances(self, connection, user, project, identifiers, *, verify_files=False):
        entries = []
        for identifier in identifiers:
            entry = self.revenue._ledger(ReadProjection(connection), user, ACCEPTANCES, identifier)
            if not self.revenue._visible(ReadProjection(connection), user, entry, {}):
                raise AccessError("当前不能完整读取结项验收及其原始来源。")
            if entry["project_id"] != project["id"] or not self.revenue._active(ReadProjection(connection), user, "acceptance", entry):
                raise ConflictError("结项须使用此项目当前有效的真实验收。")
            self._same_scope([project, entry])
            if verify_files:
                self.materials.verify(user, entry["material_id"])
            entries.append(entry)
        return entries

    def _closeout_values(self, connection, user, source):
        if source["object_key"] == "project_review" and self.reviews is not None:
            return self.reviews.closeout_body(source)
        if source["object_key"] != "project_closeout":
            raise ValueError("请选择项目结项与交接来源。")
        values = source["values"]
        try:
            acceptance_ids, remaining = json.loads(values["acceptance_ids"]), json.loads(values["remaining"])
        except (ValueError, TypeError) as error:
            raise ValueError("结项来源须保留合法结构化交接内容。") from error
        return CreateCloseout.model_validate({"project_id": values["project_id"], "version": 1, "plan_id": values["plan_id"],
            "close_type": values["close_type"], "acceptance_ids": acceptance_ids, "remaining": remaining,
            "lessons": values["lessons"], "summary": values["summary"], "idempotency_key": "validate-closeout-source"})

    def _validate_closeout(self, connection, user, project, plan, body, *, source=None, verify_files=False):
        if plan["project_id"] != project["id"] or body.plan_id != plan["id"]:
            raise ConflictError("结项须明确关联当前实际执行计划。")
        facts, fingerprint, works, issues = self._facts(connection, user, project, plan)
        if source and source["values"]["execution_fingerprint"] != fingerprint:
            raise ConflictError("批准结项固定的执行事实已改变，请重新准备并审批结项。")
        remaining = {(item.kind, item.id): item for item in body.remaining}
        if body.close_type == "complete" and remaining:
            raise ConflictError("完整完成结项不能包含未完成交接事项。")
        accepted = self._acceptances(connection, user, project, body.acceptance_ids, verify_files=verify_files)
        covered = {entry["deliverable_id"] for entry in accepted}
        valid_keys = set()
        for work in works:
            key = ("work", work["id"])
            valid_keys.add(key)
            if work["state"] != "cancelled" and (work["state"] != "completed" or (work.get("actual_deliverable_id") or work["deliverable_id"]) not in covered):
                if key not in remaining:
                    raise ConflictError("未完成或尚未有效验收的工作须明确列入剩余事项，不能静默消失。")
            elif key in remaining:
                raise ConflictError("已取消或已有有效验收的完成工作不能伪造为未完成交接。")
        for issue in issues:
            key = ("issue", issue["id"])
            valid_keys.add(key)
            if issue["state"] not in {"resolved", "cancelled"} and key not in remaining:
                raise ConflictError("未解决风险或问题须明确处置或交接。")
            if issue["state"] in {"resolved", "cancelled"} and key in remaining:
                raise ConflictError("已解决事项不能重复交接。")
        if set(remaining) - valid_keys:
            raise ValueError("剩余事项须来自当前计划工作或当前项目真实风险问题。")
        records = self._authorize_plan(connection, user, plan)
        for item in body.remaining:
            _date(item.due_date)
            self._assignee(connection, user, item.assignee_id, [*records.values(), *([source] if source else [])])
        if source:
            self._same_scope([project, source])
        return facts, fingerprint, accepted

    def create_closeout(self, user, request):
        body = request if isinstance(request, CreateCloseout) else CreateCloseout.model_validate(request)
        digest = stable_id(body.model_dump())
        if replay := self._recover_source(user, body.idempotency_key, "project_closeout", digest):
            return replay
        with self.store._read_snapshot() as connection:
            user = self._admit(connection, user)
            project = self._project(connection, user, body.project_id, write=True)
            self._version(project, body.version)
            _, plan = self._current(connection, user, project)
            _, fingerprint, _ = self._validate_closeout(connection, user, project, plan, body, verify_files=True)
        values = body.model_dump(exclude={"version", "idempotency_key"})
        values.update(acceptance_ids=_json(body.acceptance_ids), remaining=_json([item.model_dump() for item in body.remaining]),
                      execution_fingerprint=fingerprint, request_digest=digest)
        record = self.records.create(user, {"object_key": "project_closeout", "title": "项目结项 · " + project["title"],
            "scope": project["scope"], "values": values, "idempotency_key": body.idempotency_key})
        return {"record": record, "replayed": False}

    def _closeout_entry(self, connection, user, source, project, plan, body):
        entries = self._rows(connection, user, CLOSEOUTS, "source_record_id", source["id"])
        if entries:
            entry = entries[0]
            if entry["source_content"] != self._content(source):
                raise ConflictError("固定结项来源已改变。")
            return entry
        facts, fingerprint, accepted = self._validate_closeout(connection, user, project, plan, body, source=source)
        entry = self._create(connection, user, project, CLOSEOUTS, stable_id(user.tenant_id, "project-closeout", source["id"]), {
            "project_id": project["id"], "source_record_id": source["id"], "source_content": self._content(source),
            "plan_id": plan["id"], "close_type": body.close_type, "state": "awaiting_handoffs" if body.remaining else "ready",
            "acceptance_ids": body.acceptance_ids, "remaining": [item.model_dump() for item in body.remaining],
            "lessons": body.lessons, "summary": body.summary, "facts": facts, "execution_fingerprint": fingerprint,
            "acceptance_snapshots": {item["id"]: stable_id({key: value for key, value in item.items() if key not in {"version", "updated_at"}}) for item in accepted},
        })
        for item in body.remaining:
            self._create(connection, user, project, HANDOFFS, stable_id(user.tenant_id, "project-handoff", source["id"], item.kind, item.id), {
                "project_id": project["id"], "source_record_id": source["id"], "closeout_id": entry["id"],
                "item_id": item.id, "item_kind": item.kind, "assignee_id": item.assignee_id,
                "description": item.description, "due_date": item.due_date, "state": "pending", "history": [],
            })
        return entry

    def _authorize_archive(self, connection, user, entry, plan):
        """Check all current audiences before an invalid first fact can short circuit.

        Reading a historical archive does not certify its evidence. Both frozen
        and subsequent result sources retain their current record/material ACL.
        """
        connection = ReadProjection(connection)
        handoffs = self._rows(connection, user, HANDOFFS, "closeout_id", entry["id"])
        facts = [*entry.get("facts", {}).get("works", []), *self._works(connection, user, plan), *handoffs]
        issue_ids = {item["id"] for item in entry.get("facts", {}).get("issues", [])}
        issue_ids.update(item["id"] for item in self._rows(connection, user, ISSUES, "project_id", entry["project_id"]))
        for identifier in sorted(issue_ids):
            self._issue_public(connection, user, self._raw(connection, user, ISSUES, identifier))
        identifiers = set(plan["snapshots"]) | {plan["source_record_id"], entry["source_record_id"], entry["project_id"]}
        for fact in facts:
            identifiers.update(fact.get("result_snapshots", {}))
            identifiers.update(fact[key] for key in ("deliverable_id", "actual_deliverable_id") if fact.get(key))
        for identifier in entry.get("acceptance_ids", []):
            acceptance = self.revenue._ledger(connection, user, ACCEPTANCES, identifier)
            identifiers.update(value for value in self.revenue._refs(acceptance).values() if value)
            if acceptance.get("material_id"):
                self.materials.get_locked(connection, user, acceptance["material_id"])
        self.execution._references(connection, user, identifiers)
        for fact in facts:
            material_id = fact.get("actual_material_id") or fact.get("material_id")
            if material_id:
                self.materials.get_locked(connection, user, material_id)
        return handoffs

    def _closeout_public(self, connection, user, entry):
        source_record = self._record(ReadProjection(connection), user, entry["source_record_id"])
        if source_record["object_key"] == "project_review" and self.reviews is not None:
            return self.reviews.public_closeout(connection, user, entry)
        source = self._source(ReadProjection(connection), user, "project_closeout", entry["source_record_id"])
        project = self._project(ReadProjection(connection), user, entry["project_id"])
        if self._content(source) != entry["source_content"]:
            raise ConflictError("固定结项来源已改变。")
        plan = self._plan(connection, user, entry["plan_id"])
        handoffs = self._authorize_archive(connection, user, entry, plan)
        valid, reason = True, None
        try:
            # A closed archive still contains the actual completion sources
            # captured before handover. Current ACL applies to those facts too.
            self._facts(connection, user, project, plan)
            accepted = self._acceptances(connection, user, project, entry["acceptance_ids"])
            if any(entry["acceptance_snapshots"].get(item["id"]) != stable_id({key: value for key, value in item.items() if key not in {"version", "updated_at"}}) for item in accepted):
                raise ConflictError("结项验收固定事实已改变。")
            if entry["state"] != "closed":
                _, fingerprint, _, _ = self._facts(connection, user, project, plan)
                if fingerprint != entry["execution_fingerprint"]:
                    raise ConflictError("结项准备后的执行事实已改变。")
        except (AccessError, NotFoundError):
            raise
        except (ConflictError, ValueError) as error:
            valid, reason = False, str(error)
        result = {key: value for key, value in entry.items() if key not in {"kind", "tenant_id", "owner_id", "scope", "task_id", "facts", "source_content", "acceptance_snapshots"}}
        result.update(source_record_version=source["version"], basis_valid=valid, review_reason=reason,
                      effective_state="needs_review" if not valid else entry["state"],
                      actions={"close": valid and entry["state"] != "closed" and all(item["state"] != "pending" for item in handoffs) and self._domain(connection, user, project)})
        result["remaining"] = [{**item, "handoff_id": next(h["id"] for h in handoffs if h["item_id"] == item["id"] and h["item_kind"] == item["kind"]),
            "state": next(h["state"] for h in handoffs if h["item_id"] == item["id"] and h["item_kind"] == item["kind"]),
            "actions": {"accept": valid and entry["state"] != "closed" and item["assignee_id"] == user.user_id and any(h["item_id"] == item["id"] and h["item_kind"] == item["kind"] and h["state"] == "pending" for h in handoffs)}} for item in entry["remaining"]]
        result["facts"] = entry["facts"]
        if self.reviews is not None:
            result["resolution"] = self.reviews.closeout_resolution(connection, user, entry)
        return result

    def accept_handoff(self, user, source_id, request):
        body = request if isinstance(request, AcceptHandoff) else AcceptHandoff.model_validate(request)
        fingerprint = stable_id(source_id, body.model_dump())
        with self.store._transaction() as connection:
            user = self._admit(connection, user)
            command, replay = self._command(connection, user, "handoff_accept", body.idempotency_key, fingerprint)
            source = self._source(ReadProjection(connection), user, "project_closeout", source_id)
            if source["object_key"] == "project_review":
                raise ConflictError("复核结项须从批准复核的应用入口办理。")
            self.execution.guard_project(connection, user, source["values"]["project_id"])
            plan = self._plan(connection, user, source["values"]["plan_id"])
            ids = set(plan["snapshots"]) | {source_id, plan["project_id"], plan["source_record_id"]}
            for work in self._works(ReadProjection(connection), user, plan):
                ids.update(work.get("result_snapshots", {}))
            records = self._locked(connection, user, ids)
            source, project = records[source_id], records[plan["project_id"]]
            if replay:
                return self._recover(connection, user, replay, replayed=True)
            self._version(source, body.version)
            _, current = self._current(connection, user, project)
            model = self._closeout_values(connection, user, source)
            self._validate_closeout(connection, user, project, current, model, source=source)
            entry = self._closeout_entry(connection, user, source, project, current, model)
            rows = [item for item in self._rows(connection, user, HANDOFFS, "closeout_id", entry["id"]) if item["item_id"] == body.item_id]
            if len(rows) != 1 or rows[0]["assignee_id"] != user.user_id or rows[0]["state"] != "pending":
                raise AccessError("仅该剩余事项的当前明确接收人可确认，不能代签或重复接收。")
            handoff = self.store._update(connection, rows[0], user, {"state": "accepted", "accepted_at": utc_now(),
                "accepted_by": user.user_id, "acceptance_evidence": body.evidence,
                "history": rows[0]["history"] + [{"action": "accept", "actor_id": user.user_id, "at": utc_now(), "evidence": body.evidence}]}, rows[0]["version"])
            if all(item["state"] != "pending" for item in self._rows(connection, user, HANDOFFS, "closeout_id", entry["id"])):
                entry = self.store._update(connection, entry, user, {"state": "ready"}, entry["version"])
            self._touch(connection, user, {source_id: source, project["id"]: project})
            self._save(connection, user, project, command, fingerprint, "handoff_accept", HANDOFFS, handoff)
            return {"handoff": self._handoff_public(connection, user, handoff), "closeout": self._closeout_public(connection, user, entry), "replayed": False}

    def close(self, user, source_id, request):
        body = request if isinstance(request, CloseProject) else CloseProject.model_validate(request)
        fingerprint = stable_id(source_id, body.model_dump())
        with self.store._transaction() as connection:
            user = self._admit(connection, user)
            command, replay = self._command(connection, user, "close", body.idempotency_key, fingerprint)
            source = self._source(ReadProjection(connection), user, "project_closeout", source_id)
            if source["object_key"] == "project_review":
                raise ConflictError("复核结项须从批准复核的应用入口办理。")
            self.execution.guard_project(connection, user, source["values"]["project_id"])
            plan = self._plan(ReadProjection(connection), user, source["values"]["plan_id"])
            self.execution.guard_plan_capacity(connection, user, plan["packages"])
            ids = set(plan["snapshots"]) | {source_id, plan["project_id"], plan["source_record_id"]}
            for work in self._works(ReadProjection(connection), user, plan):
                ids.update(work.get("result_snapshots", {}))
            model = self._closeout_values(ReadProjection(connection), user, source)
            acceptance_entries = self._acceptances(ReadProjection(connection), user, self._project(ReadProjection(connection), user, plan["project_id"]), model.acceptance_ids)
            for acceptance in acceptance_entries:
                ids.update(value for value in self.revenue._refs(acceptance).values() if value)
            records = self._locked(connection, user, ids)
            source, project = records[source_id], records[plan["project_id"]]
            self.records.policy.require(ReadProjection(connection), user, project, "domain", full=True)
            self.records.policy.require(ReadProjection(connection), user, source, "domain", full=True)
            if replay:
                return self._recover(connection, user, replay, replayed=True)
            self._version(source, body.version)
            self._version(project, body.project_version)
            head, current = self._current(connection, user, project)
            self._validate_closeout(connection, user, project, current, model, source=source, verify_files=True)
            entry = self._closeout_entry(connection, user, source, project, current, model)
            if entry["state"] == "closed":
                raise ConflictError("此结项来源已生效，请核对原命令。")
            handoffs = self._rows(connection, user, HANDOFFS, "closeout_id", entry["id"])
            if any(item["state"] == "pending" for item in handoffs):
                raise ConflictError("仍有未由接收人明确确认的剩余事项，不能结项。")
            for handoff in handoffs:
                self._assignee(connection, user, handoff["assignee_id"], list(records.values()))
            self.execution.close_resources(connection, user, current, project)
            entry = self.store._update(connection, entry, user, {"state": "closed", "closed_at": utc_now(), "closed_by": user.user_id, "closing_evidence": body.evidence}, entry["version"])
            self.store._update(connection, head, user, {"state": "closed", "closeout_id": entry["id"], "closed_at": utc_now()}, head["version"])
            self._touch(connection, user, {source_id: source, project["id"]: project})
            self._save(connection, user, project, command, fingerprint, "close", CLOSEOUTS, entry)
            return {"closeout": self._closeout_public(connection, user, entry), "replayed": False}

    def _handoff_public(self, connection, user, handoff):
        entry = self._raw(connection, user, CLOSEOUTS, handoff["closeout_id"])
        closeout = self._closeout_public(connection, user, entry)
        resolution = self.reviews.handoff_resolution(connection, user, handoff) if self.reviews is not None else None
        valid, reason = closeout["basis_valid"], closeout.get("review_reason")
        for identifier, digest in handoff.get("result_snapshots", {}).items():
            if self._content(self._record(ReadProjection(connection), user, identifier)) != digest:
                if not resolution:
                    raise ConflictError("交接后完成成果的固定来源已改变。")
                valid, reason = False, "交接后完成成果的固定来源已改变。"
        if handoff.get("material_id"):
            material = self.materials.get_locked(ReadProjection(connection), user, handoff["material_id"])
            if any(material.get(key) != handoff.get("material_" + key) for key in ("sha256", "bytes", "version")):
                if not resolution:
                    raise ConflictError("交接后完成成果的固定文件已改变。")
                valid, reason = False, "交接后完成成果的固定文件已改变。"
        result = {key: value for key, value in handoff.items() if key not in {"kind", "tenant_id", "owner_id", "scope", "task_id", "result_snapshots"}}
        if handoff["item_kind"] == "work":
            from hive.enterprise.project_execution import WORKS
            work = self._raw(ReadProjection(connection), user, WORKS, handoff["item_id"])
            if entry.get("review_source_id") or resolution:
                # The approved remedy explicitly hands back invalid old work.
                # Read its history, but do not require that old proof to become
                # valid before a new receiver can deliver replacement evidence.
                for identifier in set(work.get("result_snapshots", {})) | {work["deliverable_id"]}:
                    self._record(ReadProjection(connection), user, identifier)
            else:
                self.execution._work_public(ReadProjection(connection), user, work)
            result.update(planned_deliverable_id=work["deliverable_id"],
                          actual_deliverable_id=handoff.get("actual_deliverable_id") or (None if entry.get("review_source_id") else work.get("actual_deliverable_id")),
                          default_source_id=handoff.get("actual_deliverable_id") or (None if entry.get("review_source_id") else work.get("actual_deliverable_id")) or work["deliverable_id"])
        result["actions"] = {"complete": entry["state"] == "closed" and closeout["basis_valid"] and handoff["state"] == "accepted" and handoff["assignee_id"] == user.user_id}
        result.update(basis_valid=valid, review_reason=reason)
        if self.reviews is not None:
            result["resolution"] = resolution
            if result["resolution"]:
                result["actions"]["complete"] = False
                result["effective_state"] = "superseded"
        return result

    def handoff_action(self, user, identifier, request):
        body = request if isinstance(request, HandoffAction) else HandoffAction.model_validate(request)
        fingerprint = stable_id(identifier, body.model_dump())
        verified = self.materials.verify(user, body.material_id) if body.material_id else None
        with self.store._transaction() as connection:
            user = self._admit(connection, user)
            command, replay = self._command(connection, user, "handoff_complete", body.idempotency_key, fingerprint)
            handoff = self._raw(connection, user, HANDOFFS, identifier)
            self.execution.guard_project(connection, user, handoff["project_id"])
            entry = self._raw(connection, user, CLOSEOUTS, handoff["closeout_id"])
            plan = self._plan(ReadProjection(connection), user, entry["plan_id"])
            ids = set(plan["snapshots"]) | {entry["source_record_id"], plan["project_id"], plan["source_record_id"]}
            actual = None
            result_ids = set()
            if handoff["item_kind"] == "work":
                from hive.enterprise.project_execution import WORKS
                work = self._raw(ReadProjection(connection), user, WORKS, handoff["item_id"])
                actual = body.result_record_id or work.get("actual_deliverable_id") or work["deliverable_id"]
                result_ids = set(self.execution._references(ReadProjection(connection), user, {actual}))
                ids.update(result_ids)
            elif body.result_record_id:
                raise ValueError("仅工作交接可以指定实际交付成果。")
            ids.update(handoff.get("result_snapshots", {}))
            records = self._locked(connection, user, ids)
            project = records[handoff["project_id"]]
            if replay:
                return self._recover(connection, user, replay, replayed=True)
            self._version(handoff, body.version)
            if not self._handoff_public(connection, user, handoff)["actions"]["complete"]:
                raise AccessError("仅完成结项后当前明确接收人可办理其后续事项。")
            valid_ids = (result_ids | {entry["source_record_id"], project["id"]}) if entry.get("review_source_id") else set(records)
            self.execution._valid([records[key] for key in valid_ids])
            if actual and set(self.execution._references(ReadProjection(connection), user, {actual})) != result_ids:
                raise ConflictError("实际成果引用关系已改变，请刷新后核对完整来源。")
            changes = {"state": "completed", "completed_at": utc_now(), "completed_by": user.user_id, "completion_evidence": body.evidence,
                       "history": handoff["history"] + [{"action": "complete", "actor_id": user.user_id, "at": utc_now(), "evidence": body.evidence}]}
            if handoff["item_kind"] == "work" and (not verified or not actual):
                raise ValueError("工作交接完成须提交真实已批准成果和非空实文件。")
            if verified:
                material = self.materials.get_locked(ReadProjection(connection), user, body.material_id)
                parent = records.get(actual or material["record_id"])
                if parent is None:
                    raise ValueError("成果须属于本项目当前交接可核对的业务来源。")
                if actual and (parent["object_key"] != "deliverable" or parent["values"].get("project_id") != project["id"] or parent["status"] != "approved" or parent.get("active_process_id")):
                    raise ConflictError("实际成果必须是同项目已批准的交付版本。")
                self._same_scope([project, parent])
                if material["record_id"] != parent["id"] or material["id"] not in parent.get("material_ids", []) or material["bytes"] <= 0 or any(material.get(key) != verified.get(key) for key in ("sha256", "bytes", "version")):
                    raise ConflictError("工作交接须固定对应成果的非空真实材料。")
                changes.update(material_id=material["id"], material_sha256=material["sha256"], material_bytes=material["bytes"], material_version=material["version"],
                               actual_deliverable_id=actual, result_snapshots={key: self._content(records[key]) for key in valid_ids})
                self._touch(connection, user, {identifier: records[identifier] for identifier in result_ids or {parent["id"]}})
            if handoff["item_kind"] == "issue":
                issue = self._raw(connection, user, ISSUES, handoff["item_id"])
                self.store._update(connection, issue, user, {"state": "resolved", "assignee_id": user.user_id,
                    "history": issue["history"] + [{"action": "handover_completed", "actor_id": user.user_id,
                        "at": utc_now(), "evidence": body.evidence, "handoff_id": handoff["id"]}]}, issue["version"])
            handoff = self.store._update(connection, handoff, user, changes, handoff["version"])
            self._save(connection, user, project, command, fingerprint, "handoff_complete", HANDOFFS, handoff)
            return {"handoff": self._handoff_public(connection, user, handoff), "replayed": False}

    def _recover(self, connection, user, command, *, replayed):
        self._project(ReadProjection(connection), user, command["project_id"])
        result = self._raw(connection, user, command["result_kind"], command["result_id"])
        if command["result_kind"] == ISSUES:
            return {"issue": self._issue_public(connection, user, result), "replayed": replayed}
        if command["result_kind"] == CLOSEOUTS:
            return {"closeout": self._closeout_public(connection, user, result), "replayed": replayed}
        if command["result_kind"] == HANDOFFS:
            return {"handoff": self._handoff_public(connection, user, result), "replayed": replayed}
        raise ConflictError("未知项目治理命令结果。")

    def command_status(self, user, record_id, action, key):
        if action not in ACTIONS or not isinstance(key, str) or not key.strip() or len(key) > 160:
            raise ValueError("无效项目治理命令查询。")
        with self.store._read_snapshot() as connection:
            user = self._admit(connection, user)
            record = self._record(connection, user, record_id)
            project_id = record["id"] if record["object_key"] == "project" else record["values"].get("project_id")
            self._project(connection, user, project_id)
            if action in CREATE_ACTIONS:
                found = self.records.create_status(user, key)
                if found["found"]:
                    source = self._record(connection, user, found["record"]["id"])
                    if source["object_key"] != CREATE_ACTIONS[action] or source["values"]["project_id"] != project_id:
                        raise ConflictError("原命令属于其他项目或动作。")
                return found
            identifier = stable_id(user.tenant_id, "project-governance-command", action, key)
            rows = self._rows(connection, user, COMMANDS, "command_id", identifier)
            if not rows:
                return {"found": False}
            if rows[0]["project_id"] != project_id:
                raise ConflictError("原命令属于其他项目。")
            return {"found": True, **self._recover(connection, user, rows[0], replayed=True)}

    def _preview(self, connection, user, source, project):
        model = self._closeout_values(connection, user, source)
        head, plan = self._current(connection, user, project, open_only=False)
        valid, reason = True, None
        try:
            self._validate_closeout(connection, user, project, plan, model, source=source)
            if head["state"] != "active":
                raise ConflictError("此项目已经结项。")
        except (AccessError, NotFoundError):
            raise
        except (ConflictError, ValueError) as error:
            valid, reason = False, str(error)
        approved = source["status"] == "approved" and not source.get("active_process_id")
        state = "awaiting_handoffs" if model.remaining else "ready"
        if not approved:
            state = "awaiting_approval"
        return {"id": stable_id(user.tenant_id, "project-closeout", source["id"]), "project_id": project["id"],
            "source_record_id": source["id"], "source_record_version": source["version"], "source_status": source["status"],
            "plan_id": model.plan_id, "close_type": model.close_type, "state": state,
            "effective_state": state if valid else "needs_review", "basis_valid": valid, "review_reason": reason,
            "acceptance_ids": model.acceptance_ids, "lessons": model.lessons, "summary": model.summary,
            "actions": {"close": approved and valid and not model.remaining and self._domain(connection, user, project)},
            "remaining": [{**item.model_dump(), "state": "pending", "actions": {"accept": approved and valid and item.assignee_id == user.user_id}} for item in model.remaining]}

    def summary(self, connection, user, project):
        connection = ReadProjection(connection)
        self._project(connection, user, project["id"])
        result = {"issues": [], "changes": [], "closeouts": [], "handoffs": [], "visibility": "full", "boundary": BOUNDARY}
        # Store JSON field adapters address a single top-level key. Resolve the
        # nested business reference in the shared projection on both engines.
        source_rows = connection.execute(
            f"SELECT {COLUMNS} FROM documents WHERE tenant_id=? AND kind=? AND "
            + self.store._json_field("object_key") + " IN (?,?) ORDER BY created_at,id",
            (user.tenant_id, RECORDS, self.store._query_argument("project_change", True),
             self.store._query_argument("project_closeout", True)),
        )
        sources = [source for row in source_rows if (source := self.store._document(row)).get("values", {}).get("project_id") == project["id"]]
        applications = {item["source_record_id"]: item for item in self._rows(connection, user, CHANGES, "project_id", project["id"])}
        closeouts = {item["source_record_id"]: item for item in self._rows(connection, user, CLOSEOUTS, "project_id", project["id"])}
        for issue in self._rows(connection, user, ISSUES, "project_id", project["id"]):
            result["issues"].append(self._issue_public(connection, user, issue))
        for source in sources:
            if source["object_key"] not in {"project_change", "project_closeout"}:
                continue
            try:
                self.records.policy.require(connection, user, source, "read", full=True)
                if source["object_key"] == "project_change":
                    applied = applications.get(source["id"])
                    if applied and applied["source_content"] != self._content(source):
                        raise ConflictError("变更批准来源已改变。")
                    result["changes"].append({**source["values"], "id": applied["id"] if applied else source["id"],
                        "source_record_id": source["id"], "source_record_version": source["version"], "source_status": source["status"],
                        "state": "applied" if applied else "ready" if source["status"] == "approved" else "awaiting_approval",
                        "plan_id": applied.get("plan_id") if applied else None, "actions": {"open_record": True}})
                else:
                    entry = closeouts.get(source["id"])
                    result["closeouts"].append(self._closeout_public(connection, user, entry) if entry else self._preview(connection, user, source, project))
            except AccessError:
                result["visibility"] = "restricted"
            except (ConflictError, ValueError, NotFoundError) as error:
                result["closeouts" if source["object_key"] == "project_closeout" else "changes"].append({"source_record_id": source["id"],
                    "source_record_version": source["version"], "state": "needs_review", "effective_state": "needs_review", "basis_valid": False,
                    "review_reason": str(error), "actions": {"close": False}, "remaining": []})
        for handoff in self._rows(connection, user, HANDOFFS, "project_id", project["id"]):
            try:
                result["handoffs"].append(self._handoff_public(connection, user, handoff))
            except (AccessError, ConflictError, NotFoundError):
                result["visibility"] = "restricted"
        if self.reviews is not None:
            result["reviews"] = self.reviews.summary(connection, user, project)
        return result


def install_project_governance_routes(app, store, principal, execution, materials=None):
    service = ProjectGovernanceService(store, execution, materials)
    prefix = "/api/enterprise/project-execution"

    @app.post(prefix + "/issues")
    def create_issue(body: CreateIssue, user=Depends(principal)):
        return service.create_issue(user, body)

    @app.post(prefix + "/issues/{identifier}/actions")
    def issue_action(identifier: str, body: IssueAction, user=Depends(principal)):
        return service.issue_action(user, identifier, body)

    @app.post(prefix + "/changes")
    def create_change(body: CreateChange, user=Depends(principal)):
        return service.create_change(user, body)

    @app.post(prefix + "/closeouts")
    def create_closeout(body: CreateCloseout, user=Depends(principal)):
        return service.create_closeout(user, body)

    @app.post(prefix + "/closeouts/{source_id}/accept")
    def accept(source_id: str, body: AcceptHandoff, user=Depends(principal)):
        return service.accept_handoff(user, source_id, body)

    @app.post(prefix + "/closeouts/{source_id}/close")
    def close(source_id: str, body: CloseProject, user=Depends(principal)):
        return service.close(user, source_id, body)

    @app.post(prefix + "/handoffs/{identifier}/actions")
    def complete(identifier: str, body: HandoffAction, user=Depends(principal)):
        return service.handoff_action(user, identifier, body)

    return service
