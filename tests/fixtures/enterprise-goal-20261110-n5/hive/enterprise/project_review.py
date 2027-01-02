"""Approved recovery of frozen projects without rewriting historical execution facts."""
from __future__ import annotations

import json

from fastapi import Depends, Query

from hive.enterprise.materials import RecordMaterials
from hive.enterprise.project_execution import WORKS
from hive.enterprise.project_execution_models import PublishPlan
from hive.enterprise.project_governance import BOUNDARY, CLOSEOUTS, HANDOFFS, ISSUES, _json, _money
from hive.enterprise.project_governance_models import CreateCloseout
from hive.enterprise.project_review_models import AcknowledgeReview, ApplyReview, CreateReview
from hive.enterprise.records import RECORDS, RecordService, lock_key, stable_id
from hive.enterprise.revenue_base import ACCEPTANCES, ReadProjection
from hive.identity import active_principal
from hive.store import AccessError, ConflictError, NotFoundError, Principal, utc_now

REVIEWS = "enterprise_project_review_applications"
ACKS = "enterprise_project_review_acknowledgements"
LINKS = "enterprise_project_review_links"
COMMANDS = "enterprise_project_review_commands"
ACTIONS = {"review_create", "review_ack", "review_apply"}


class ProjectReviewService:
    def __init__(self, store, execution, governance, materials=None):
        self.store, self.execution, self.governance = store, execution, governance
        self.records = RecordService(store)
        self.materials = materials or RecordMaterials(store)
        governance.reviews = self

    def _rows(self, connection, user, kind, field=None, value=None):
        return self.governance._rows(connection, user, kind, field, value)

    def _raw(self, connection, user, kind, identifier):
        return self.governance._raw(connection, user, kind, identifier)

    def _record(self, connection, user, identifier, *, write=False):
        return self.governance._record(connection, user, identifier, write=write)

    def _create(self, connection, user, project, kind, identifier, values):
        return self.governance._create(connection, user, project, kind, identifier, values)

    @staticmethod
    def _data(document):
        return {key: value for key, value in document.items() if key not in {"created_at", "updated_at"}}

    @staticmethod
    def _creation_key(key):
        return "project-review:" + stable_id(key)

    def _command(self, connection, user, action, key, fingerprint):
        identifier = stable_id(user.tenant_id, "project-review-command", action, key)
        lock_key(self.store, connection, identifier)
        rows = self._rows(connection, user, COMMANDS, "command_id", identifier)
        if rows and rows[0]["fingerprint"] != fingerprint:
            raise ConflictError("原请求标识已用于不同复核命令。")
        return identifier, rows[0] if rows else None

    def _save(self, connection, user, project, identifier, fingerprint, action, source_id, result_id):
        return self._create(connection, user, project, COMMANDS, identifier, {
            "command_id": identifier, "fingerprint": fingerprint, "action": action,
            "source_record_id": source_id, "result_id": result_id, "project_id": project["id"],
        })

    def guard_apply(self, connection, user, source_id, request):
        body = ApplyReview.model_validate(request)
        return self._command(connection, user, "review_apply", body.idempotency_key,
                             stable_id(source_id, body.model_dump()))

    def _source(self, connection, user, identifier, *, approved=True, write=False):
        source = self._record(connection, user, identifier, write=write)
        if source["object_key"] != "project_review":
            raise ValueError("请选择独立项目结项复核来源。")
        if approved and (source["status"] != "approved" or source.get("active_process_id")):
            raise ConflictError("复核补救须完成真实审批且没有活动流程。")
        if approved:
            # This is an approval attestation, read only after the complete public
            # source policy check. A mutable status flag is not an approval receipt.
            from hive.enterprise.processes import PROCESSES
            process_id = source.get("last_process_id")
            if not process_id:
                raise ConflictError("复核来源缺少真实标准审批回执。")
            process = self._raw(ReadProjection(connection), user, PROCESSES, process_id)
            if (process.get("status") != "completed" or process.get("record_id") != source["id"] or
                process.get("object_key") != "project_review" or process.get("snapshot") != source["values"] or
                process.get("schema_snapshot") != source["schema_snapshot"] or process.get("record_scope") != source["scope"] or
                process.get("record_title") != source["title"]):
                raise ConflictError("复核内容与真实审批时固定的来源不一致。")
        return source

    def _parse(self, source):
        values = source["values"]
        encoded = values.get("proposal")
        if not isinstance(encoded, str):
            raise ValueError("复核方案须保存为结构化JSON文本。")  # noqa: TRY004 - public validation contract
        def distinct(pairs):
            result = {}
            for key, value in pairs:
                if key in result:
                    raise ValueError("复核方案不能包含重复字段。")
                result[key] = value
            return result
        try:
            proposal = json.loads(encoded, object_pairs_hook=distinct,
                                  parse_constant=lambda _: (_ for _ in ()).throw(ValueError("方案含非有限值。")))
        except (TypeError, json.JSONDecodeError) as error:
            raise ValueError("复核方案不是合法JSON。") from error
        return CreateReview.model_validate({"project_id": values["project_id"], "version": 1,
            "from_closeout_id": values["from_closeout_id"], "mode": values["mode"],
            "target_plan_record_id": values.get("target_plan_record_id"), "proposal": proposal,
            "reason": values["reason"], "idempotency_key": "validate-review-source"})

    def _context(self, connection, user, body, *, source=None, require_current=True):
        return self._read_context(connection, user, body.project_id, body.from_closeout_id,
            target_plan_id=body.target_plan_record_id,
            baseline_ids=(body.proposal.baseline_from_id, body.proposal.baseline_to_id),
            acceptance_ids=body.proposal.closeout.acceptance_ids if body.proposal.closeout else (),
            source=source, require_current=require_current)

    def _read_context(self, connection, user, project_id, from_closeout_id, *, target_plan_id=None,
                      baseline_ids=(), acceptance_ids=(), source=None, require_current=True):
        """Read every historical actual and typed reference, including invalidated bases.

        Invalid business evidence may be replaced; missing or unreadable evidence
        cannot be silently ignored. No historical source is granted new access.
        """
        connection = ReadProjection(connection)
        project = self.governance._project(connection, user, project_id)
        head = self.execution._head(connection, user, project["id"])
        old = self._raw(connection, user, CLOSEOUTS, from_closeout_id)
        if old["project_id"] != project["id"] or old["state"] != "closed":
            raise ConflictError("复核须绑定本项目真实已冻结结项。")
        if require_current and (not head or head["state"] != "closed" or head.get("closeout_id") != old["id"]):
            raise ConflictError("复核须对应当前已结项执行头，原结项已被其他补救替代。")
        plan = self.execution._plan(connection, user, old["plan_id"])
        works = self._rows(connection, user, WORKS, "plan_id", plan["id"])
        if old.get("review_source_id"):
            # An approved replacement may adopt actual handover completion or
            # explicitly stop old work. Its effective frozen facts are the basis
            # for a later review; immutable original WORKS retain their lineage.
            effective = old.get("facts", {}).get("works", [])
            if {item["id"] for item in effective} != {item["id"] for item in works}:
                raise ConflictError("替代结项的有效工作事实与原计划追溯关系不完整。")
            self.governance._authorize_archive(connection, user, old, plan)
            works = effective
        issues = self._rows(connection, user, ISSUES, "project_id", project["id"])
        issue_ids = {item["id"] for item in issues} | {item["id"] for item in old.get("facts", {}).get("issues", [])}
        for identifier in sorted(issue_ids):
            self.governance._issue_public(connection, user, self._raw(connection, user, ISSUES, identifier))
        handoffs = self._rows(connection, user, HANDOFFS, "closeout_id", old["id"])
        ids = set(plan["snapshots"]) | {project["id"], plan["source_record_id"], old["source_record_id"]}
        for fact in [*works, *handoffs]:
            ids.update(fact.get("result_snapshots", {}))
            actual = fact.get("actual_deliverable_id")
            if actual:
                ids.add(actual)
        baseline = self.execution.costs._baseline(connection, user, project["id"])
        if baseline:
            self.execution.costs._check_fact(connection, user, baseline)
            ids.update(baseline["snapshots"])
        ids.update(value for value in baseline_ids if value)
        target = None
        if target_plan_id:
            target = self.governance._source(connection, user, "project_plan", target_plan_id)
            parsed = self.execution._parse(target)
            if parsed.project_id != project["id"]:
                raise ValueError("复核目标计划不属于此项目。")
            sources, _ = self.execution._package_records(connection, user, parsed, target["id"])
            ids.update(sources)
        acceptance_ids = set(old["acceptance_ids"]) | set(acceptance_ids)
        acceptances = []
        for identifier in sorted(acceptance_ids):
            entry = self.governance.revenue._ledger(connection, user, ACCEPTANCES, identifier)
            if not self.governance.revenue._visible(connection, user, entry, {}):
                raise AccessError("无法完整读取复核所涉原验收与来源。")
            if entry["project_id"] != project["id"]:
                raise ValueError("复核不能引用其他项目验收。")
            ids.update(value for value in self.governance.revenue._refs(entry).values() if value)
            acceptances.append(entry)
        records = self.execution._references(connection, user, ids)
        if self.governance._content(records[old["source_record_id"]]) != old["source_content"]:
            raise ConflictError("原冻结结项的批准来源已变化，不能据此补救。")
        self.governance._same_scope(records.values())
        materials = {}
        for fact in [*works, *handoffs]:
            material_id = fact.get("actual_material_id") or fact.get("material_id")
            if material_id:
                materials[material_id] = self._data(self.materials.get_locked(connection, user, material_id))
        fingerprint = stable_id({"head": self._data(head) if head else None, "closeout": self._data(old),
            "plan": self._data(plan), "works": [self._data(item) for item in works],
            "issues": [self._data(item) for item in issues], "handoffs": [self._data(item) for item in handoffs],
            "records": {key: self.governance._content(record) for key, record in records.items()},
            "materials": materials, "acceptances": [self._data(item) for item in acceptances],
            "funding": self._data(baseline) if baseline else None})
        if source:
            self.governance._same_scope([source, *records.values()])
            records[source["id"]] = source
        return {"project": project, "head": head, "old": old, "plan": plan, "works": works,
                "issues": issues, "handoffs": handoffs, "records": records, "target": target,
                "fingerprint": fingerprint}

    def _public_context(self, connection, user, project):
        """Authorized history for remedy preparation, never executable old work."""
        head = self.execution._head(ReadProjection(connection), user, project["id"])
        if not head or head["state"] != "closed":
            return None
        context = self._read_context(connection, user, project["id"], head["closeout_id"])
        plan, old = context["plan"], context["old"]
        self.governance._authorize_archive(connection, user, old, plan)
        plan_fields = ("id", "project_id", "source_record_id", "title", "scope_statement", "timezone", "packages",
                       "previous_plan_id", "change_id", "version")
        work_fields = ("id", "plan_id", "project_id", "key", "title", "deliverable_id", "assignee_id", "start_date", "end_date",
                       "daily_hours", "predecessors", "description", "state", "actual_material_id", "actual_deliverable_id",
                       "evidence", "completed_by", "version")
        works = [{**{key: item[key] for key in work_fields if key in item},
                  "actions": {"start": False, "complete": False, "cancel": False}} for item in context["works"]]
        handoff_fields = ("id", "closeout_id", "item_kind", "item_id", "state", "assignee_id", "description", "due_date", "version",
                          "actual_deliverable_id", "material_id", "material_sha256", "material_bytes", "completion_evidence", "completed_by")
        handoffs = [{**{key: item[key] for key in handoff_fields if key in item},
                     "actions": {"complete": False}} for item in context["handoffs"]]
        return {"record_id": project["id"], "project_id": project["id"], "record_version": project["version"],
            "head": {key: head.get(key) for key in ("id", "project_id", "current_plan_id", "state", "version", "closeout_id", "review_source_id")},
            "plan": {key: plan[key] for key in plan_fields if key in plan}, "work_items": works,
            "governance": {"issues": [{**self.governance._issue_public(connection, user, item),
                                      "actions": {action: False for action in ("start", "comment", "assign", "resolve", "reopen")}}
                                     for item in context["issues"]],
                           "handoffs": handoffs, "closeouts": [self.governance._closeout_public(connection, user, old)]},
            "purpose": "仅用于编制批准补救的可读历史；不使原依据恢复有效，不允许执行旧工作。"}

    def _completed_handoff(self, connection, user, context, handoff, work):
        if handoff["state"] != "completed" or handoff["item_kind"] != "work" or handoff["item_id"] != work["id"]:
            raise ConflictError("继承须明确引用此原工作的真实已完成交接。")
        for identifier, fingerprint in handoff.get("result_snapshots", {}).items():
            if self.governance._content(self._record(ReadProjection(connection), user, identifier)) != fingerprint:
                raise ConflictError("拟继承交接的固定成果来源已变化。")
        material = self.materials.get_locked(ReadProjection(connection), user, handoff.get("material_id"))
        verified = self.materials.verify(user, material["id"])
        actual = handoff.get("actual_deliverable_id")
        record = context["records"].get(actual)
        if not actual or not record or record["status"] != "approved" or record.get("active_process_id"):
            raise ConflictError("继承交接必须具有当前仍有效的批准成果。")
        if material["record_id"] != actual or material["bytes"] <= 0 or any(
            material[key] != handoff.get("material_" + key) or material[key] != verified[key]
            for key in ("sha256", "bytes", "version")):
            raise ConflictError("拟继承交接的真实文件已变化。")
        return {**work, "state": "completed", "actual_material_id": material["id"], "actual_deliverable_id": actual,
            "result_snapshots": handoff["result_snapshots"], "result_content": self.governance._content(record),
            "material_sha256": material["sha256"], "material_bytes": material["bytes"], "material_version": material["version"],
            "evidence": handoff.get("completion_evidence", ""), "completed_at": handoff["completed_at"],
            "completed_by": handoff.get("completed_by") or next((item["actor_id"] for item in reversed(handoff.get("history", []))
                if item.get("action") == "complete"), handoff["assignee_id"])}

    def _validate(self, connection, user, body, context, *, source=None):
        project, plan = context["project"], context["plan"]
        works = {item["id"]: item for item in context["works"]}
        handoffs = {item["id"]: item for item in context["handoffs"]}
        issues = {item["id"]: item for item in context["issues"]}
        proposal = body.proposal
        _money(proposal.cost_delta, proposal.currency)
        packages = ([item.model_dump() for item in self.execution._parse(context["target"]).packages]
                    if context["target"] else plan["packages"])
        by_key = {item["key"]: item for item in packages}
        dispositions = {item.work_id: item for item in proposal.work_dispositions}
        if set(dispositions) - set(works) or body.mode == "reopen" and set(dispositions) != set(works):
            raise ConflictError("重开须逐项处置原计划全部工作，不能遗漏或引用外部工作。")
        overrides, effective, targets = {}, {identifier: dict(work) for identifier, work in works.items()}, []
        for identifier, item in dispositions.items():
            old = works[identifier]
            if item.action == "drop":
                effective[identifier] = {**old, "state": "cancelled", "approved_stop": True}
                continue
            if item.target_key not in by_key:
                raise ValueError("工作处置须映射明确的新计划工作标识。")
            package = by_key[item.target_key]
            if item.action == "carry":
                if old["state"] not in {"completed", "in_progress"}:
                    raise ConflictError("仅已开始或真实完成的工作可继承；其他工作请重做或停止。")
                if package["deliverable_id"] != old["deliverable_id"] or (
                    old["state"] != "completed" and package["assignee_id"] != old["assignee_id"]):
                    raise ConflictError("继承须保持原逻辑交付，进行中工作须保持原责任人。")
                if old["state"] == "completed":
                    if not old.get("actual_material_id"):
                        raise ConflictError("继承完成状态须保留真实成果及文件。")
                    self.execution._check_work_material(ReadProjection(connection), user, old)
                    self.materials.verify(user, old["actual_material_id"])
                    if body.mode == "reopen" and package["assignee_id"] != old["assignee_id"]:
                        targets.append({"target_id": "work:" + identifier, "assignee_id": package["assignee_id"],
                            "description": "接管已完成成果：" + old["title"], "due_date": package["end_date"],
                            "work_id": identifier, "target_key": item.target_key,
                            "completed_by": old.get("completed_by") or old["assignee_id"]})
                overrides[item.target_key] = {**old, "completed_by": old.get("completed_by") or old["assignee_id"]}
                effective[identifier] = old
            elif item.action == "adopt_handoff":
                handoff = handoffs.get(item.handoff_id)
                if not handoff:
                    raise ValueError("只能继承当前结项真实交接成果。")
                inherited = self._completed_handoff(connection, user, context, handoff, old)
                if package["deliverable_id"] != inherited["actual_deliverable_id"] and body.mode == "reopen":
                    raise ConflictError("继承交接的新工作须明确使用该实际成果。")
                overrides[item.target_key] = inherited
                effective[identifier] = inherited
                if body.mode == "reopen" and package["assignee_id"] != handoff["assignee_id"]:
                    targets.append({"target_id": "work:" + identifier, "assignee_id": package["assignee_id"],
                        "description": "接管已完成交接成果：" + old["title"], "due_date": package["end_date"],
                        "work_id": identifier, "target_key": item.target_key,
                        "completed_by": inherited["completed_by"]})
            elif body.mode == "replace_closeout":
                raise ConflictError("需要实际重做的工作须通过重开新计划重新排期。")
            else:
                # A redo retains its explicit lineage, without copying any old
                # completion evidence or importing invalid facts into the new plan.
                overrides[item.target_key] = {"id": old["id"], "state": "pending", "deliverable_id": old["deliverable_id"],
                                               "assignee_id": old["assignee_id"], "result_snapshots": {}}
        handoff_dispositions = {item.handoff_id: item for item in proposal.handoff_dispositions}
        if set(handoff_dispositions) != set(handoffs):
            raise ConflictError("须逐项说明全部原交接的保留、转交或批准取消处置。")
        for identifier, item in handoff_dispositions.items():
            old = handoffs[identifier]
            if item.action == "preserve":
                if old["state"] != "completed":
                    raise ConflictError("仅已真实完成的历史交接可以保留；未完成事项须转交或批准取消。")
                if item.target_key or item.issue_id or item.assignee_id:
                    raise ValueError("保留历史交接不指定新的接收目标。")
            elif item.action == "cancel":
                if old["state"] == "completed":
                    raise ConflictError("真实完成的交接不能冒充未完成取消。")
                if item.target_key or item.issue_id or item.assignee_id:
                    raise ValueError("批准取消不指定新的接收目标。")
                if old["item_kind"] == "work" and effective[old["item_id"]]["state"] != "cancelled":
                    raise ConflictError("取消工作交接须同时明确批准停止原工作。")
                if old["item_kind"] == "issue" and old["item_id"] not in {entry.issue_id for entry in proposal.issue_dispositions}:
                    raise ConflictError("取消问题交接须同时明确批准取消原问题。")
            elif body.mode == "reopen":
                if old["state"] == "completed":
                    raise ConflictError("已完成交接请保留历史，不重复转交。")
                if item.action == "transfer":
                    if item.target_key not in by_key or item.issue_id:
                        raise ValueError("转交须明确映射新工作标识。")
                    package = by_key[item.target_key]
                    assignee = package["assignee_id"]
                    if item.assignee_id and item.assignee_id != assignee:
                        raise ConflictError("转交接收人须与新计划负责人相同。")
                    if old["item_kind"] != "work":
                        raise ValueError("问题交接请使用issue处置明确问题负责人。")
                    mapped = dispositions.get(old["item_id"])
                    if not mapped or mapped.target_key != item.target_key:
                        raise ConflictError("交接转交目标须对应其原工作的批准映射。")
                    targets.append({"target_id": "handoff:" + identifier, "assignee_id": assignee,
                        "description": old["description"], "due_date": package["end_date"], "handoff_id": identifier,
                        "target_key": item.target_key})
                else:
                    issue = issues.get(item.issue_id)
                    if not issue or not item.assignee_id or item.target_key or issue["state"] in {"resolved", "cancelled"}:
                        raise ValueError("问题转交须明确真实未结束问题及当前接收人。")
                    if item.issue_id in {entry.issue_id for entry in proposal.issue_dispositions}:
                        raise ConflictError("同一问题不能在批准取消的同时继续转交。")
                    targets.append({"target_id": "handoff:" + identifier, "assignee_id": item.assignee_id,
                        "description": old["description"], "due_date": issue["due_date"], "handoff_id": identifier,
                        "issue_id": issue["id"]})
            else:
                remaining = {(entry.kind, entry.id): entry for entry in proposal.closeout.remaining}
                target = remaining.get((old["item_kind"], old["item_id"]))
                if item.action != "transfer" or not target or item.target_key or item.issue_id or (
                    item.assignee_id and item.assignee_id != target.assignee_id):
                    raise ConflictError("替代结项的原未完交接须对应新的明确剩余接收事项。")
        for item in proposal.issue_dispositions:
            if item.issue_id not in issues or issues[item.issue_id]["state"] == "resolved":
                raise ConflictError("批准取消须对应本项目真实未解决问题。")
        if body.mode == "replace_closeout":
            model = self._closeout_model(body, plan)
            remaining = {(item.kind, item.id): item for item in model.remaining}
            if model.close_type == "complete" and remaining:
                raise ConflictError("完整完成结项不能保留未完交接。")
            accepted = self.governance._acceptances(connection, user, project, model.acceptance_ids, verify_files=True)
            covered = {entry["deliverable_id"] for entry in accepted}
            valid_keys = {("work", identifier) for identifier in works} | {("issue", identifier) for identifier in issues}
            if set(remaining) - valid_keys:
                raise ValueError("替代结项剩余事项须来自当前真实工作及问题。")
            for identifier, work in effective.items():
                complete = work["state"] == "completed" and (work.get("actual_deliverable_id") or work["deliverable_id"]) in covered
                if work["state"] != "cancelled" and not complete and ("work", identifier) not in remaining:
                    raise ConflictError("没有有效成果验收的工作须交接或明确批准停止。")
                if (work["state"] == "cancelled" or complete) and ("work", identifier) in remaining:
                    raise ConflictError("已停止或有效验收的工作不能伪造剩余接收。")
                if work["state"] == "completed" and complete:
                    self.execution._check_work_material(ReadProjection(connection), user, work)
                    self.materials.verify(user, work["actual_material_id"])
            cancelled = {item.issue_id for item in proposal.issue_dispositions}
            for identifier, issue in issues.items():
                ended = issue["state"] in {"resolved", "cancelled"} or identifier in cancelled
                if not ended and ("issue", identifier) not in remaining:
                    raise ConflictError("未结束问题须明确交接或批准取消。")
                if ended and ("issue", identifier) in remaining:
                    raise ConflictError("已结束问题不能重复交接。")
            targets = [{"target_id": item.kind + ":" + item.id, "assignee_id": item.assignee_id,
                        "description": item.description, "due_date": item.due_date,
                        "item_kind": item.kind, "item_id": item.id} for item in model.remaining]
        for target in targets:
            try:
                active_principal(self.store, ReadProjection(connection), Principal(target["assignee_id"], user.tenant_id, "", ""))
            except AccessError as error:
                raise ConflictError("新接收人当前不可用，须更正审批方案或恢复后重新本人确认。") from error
            self.governance._assignee(connection, user, target["assignee_id"], list(context["records"].values()))
        return {"targets": targets, "overrides": overrides, "effective_works": effective, "packages": packages}

    def _impacts(self, connection, user, body, context):
        values = {**body.proposal.model_dump(), "reason": body.reason}
        target = context["target"] or context["records"][context["plan"]["source_record_id"]]
        packages = self.execution._parse(target).packages if context["target"] else context["plan"]["packages"]
        return self.governance._validate_impacts(connection, user, values, context["plan"], target, packages, context["records"])

    def create(self, user, request):
        body = request if isinstance(request, CreateReview) else CreateReview.model_validate(request)
        digest = stable_id(body.model_dump())
        found = self.records.create_status(user, self._creation_key(body.idempotency_key))
        if found["found"]:
            source = found["record"]
            if source["object_key"] != "project_review" or source["values"].get("request_digest") != digest:
                raise ConflictError("原创建标识已用于其他完整复核请求。")
            with self.store._read_snapshot() as connection:
                user = self.governance._admit(connection, user)
                self._source(connection, user, source["id"], approved=False, write=True)
                self.governance._project(connection, user, body.project_id, write=True)
                self._context(connection, user, self._parse(source), source=source, require_current=False)
            return {"record": source, "replayed": True}
        with self.store._read_snapshot() as connection:
            user = self.governance._admit(connection, user)
            project = self.governance._project(connection, user, body.project_id, write=True)
            self.governance._version(project, body.version)
            context = self._context(connection, user, body)
            self._validate(connection, user, body, context)
            self._impacts(connection, user, body, context)
            fingerprint = context["fingerprint"]
        values = {"project_id": body.project_id, "from_closeout_id": body.from_closeout_id, "mode": body.mode,
                  "proposal": _json(body.proposal.model_dump()), "reason": body.reason,
                  "reviewed_fingerprint": fingerprint, "request_digest": digest}
        if body.target_plan_record_id:
            values["target_plan_record_id"] = body.target_plan_record_id
        source = self.records.create(user, {"object_key": "project_review", "title": "结项复核 · " + project["title"],
            "scope": project["scope"], "values": values, "idempotency_key": self._creation_key(body.idempotency_key)})
        return {"record": source, "replayed": False}

    def publish_references(self, connection, user, source_id):
        source = self._source(connection, user, source_id)
        context = self._context(connection, user, self._parse(source), source=source)
        return set(context["records"])

    def _lock_context(self, connection, user, source, body):
        self.execution.guard_project(connection, user, body.project_id)
        context = self._context(connection, user, body, source=source)
        packages = [*context["plan"]["packages"]]
        if context["target"]:
            packages.extend(item.model_dump() for item in self.execution._parse(context["target"]).packages)
        self.execution.guard_plan_capacity(connection, user, packages)
        self.governance._locked(connection, user, context["records"])
        # Re-read after all sorted business locks; reference closure may have grown.
        fresh_source = self._source(connection, user, source["id"])
        fresh_body = self._parse(fresh_source)
        fresh = self._context(connection, user, fresh_body, source=fresh_source)
        if set(fresh["records"]) != set(context["records"]) or fresh_body.model_dump() != body.model_dump():
            raise ConflictError("复核来源或其引用关系发生并发变化，请刷新。")
        return fresh_source, fresh_body, fresh

    def _basis(self, source, context):
        if source["values"]["reviewed_fingerprint"] != context["fingerprint"]:
            raise ConflictError("批准复核固定的执行、接收、验收或来源事实已变化，请重新准备并审批。")

    def _acknowledgements(self, connection, user, source, targets):
        rows = self._rows(connection, user, ACKS, "source_record_id", source["id"])
        result = {}
        for target in targets:
            current = self.governance._assignee(connection, user, target["assignee_id"], [source])
            matched = [row for row in rows if row["target_id"] == target["target_id"] and
                row["assignee_id"] == current.user_id and row["identity_version"] == current.identity_version and
                row["source_content"] == self.governance._content(source) and row["reviewed_fingerprint"] == source["values"]["reviewed_fingerprint"]]
            if matched:
                result[target["target_id"]] = matched[-1]
        return result

    def acknowledge(self, user, source_id, request):
        body = request if isinstance(request, AcknowledgeReview) else AcknowledgeReview.model_validate(request)
        fingerprint = stable_id(source_id, body.model_dump())
        with self.store._transaction() as connection:
            user = self.governance._admit(connection, user)
            command_id, replay = self._command(connection, user, "review_ack", body.idempotency_key, fingerprint)
            source = self._source(ReadProjection(connection), user, source_id)
            parsed = self._parse(source)
            self.execution.guard_project(connection, user, parsed.project_id)
            if replay:
                return self._recover(connection, user, replay, replayed=True)
            source, parsed, context = self._lock_context(connection, user, source, parsed)
            self.governance._version(source, body.version)
            self._basis(source, context)
            if self._rows(connection, user, REVIEWS, "source_record_id", source_id):
                raise ConflictError("复核已生效，不能追加接收确认。")
            validation = self._validate(connection, user, parsed, context, source=source)
            target = next((item for item in validation["targets"] if item["target_id"] == body.target_id), None)
            if not target or target["assignee_id"] != user.user_id:
                raise AccessError("仅该新接收事项当前明确本人可以确认，不能代签。")
            # Append a new identity-bound receipt; never overwrite older confirmations.
            ack = self._create(connection, user, context["project"], ACKS,
                stable_id(user.tenant_id, "project-review-ack", source_id, body.idempotency_key), {
                    **target, "source_record_id": source_id, "project_id": parsed.project_id,
                    "source_version": source["version"], "source_content": self.governance._content(source),
                    "identity_version": user.identity_version, "reviewed_fingerprint": context["fingerprint"],
                    "evidence": body.evidence, "confirmed_at": utc_now()})
            command = self._save(connection, user, context["project"], command_id, fingerprint, "review_ack", source_id, ack["id"])
            return self._recover(connection, user, command, replayed=False)

    def validate_recovery_locked(self, connection, user, source_id, previous_plan, new_source, packages, records, *, approval_version=None):
        source = self._source(connection, user, source_id, write=True)
        if approval_version is None:
            raise ConflictError("重开仅可从明确复核应用命令办理。")
        self.governance._version(source, approval_version)
        body = self._parse(source)
        if body.mode != "reopen" or body.target_plan_record_id != new_source["id"]:
            raise ConflictError("批准复核与重开目标计划不对应。")
        context = self._context(connection, user, body, source=source)
        if set(context["records"]) - set(records) or previous_plan["id"] != context["plan"]["id"]:
            raise ConflictError("复核完整来源未锁定或被替代计划已变化。")
        self._basis(source, context)
        if self._rows(connection, user, REVIEWS, "source_record_id", source_id):
            raise ConflictError("批准复核已经应用。")
        validation = self._validate(connection, user, body, context, source=source)
        acknowledgements = self._acknowledgements(connection, user, source, validation["targets"])
        if len(acknowledgements) != len(validation["targets"]):
            raise ConflictError("新的接收人须以当前身份逐项重新确认。")
        impacts = self._impacts(connection, user, body, context)
        return {**impacts, "recovery": True, "source_record_id": source_id,
            "source_content": self.governance._content(source), "project_id": body.project_id,
            "previous_plan_id": previous_plan["id"], "from_closeout_id": body.from_closeout_id,
            "target_plan_record_id": new_source["id"], "completed_dispositions": list(validation["effective_works"]),
            "target_work_overrides": validation["overrides"], "reviewed_fingerprint": context["fingerprint"],
            "targets": validation["targets"],
            "acknowledgement_ids": [item["id"] for item in acknowledgements.values()]}

    def _apply_issues(self, connection, user, context, body):
        for item in body.proposal.issue_dispositions:
            issue = self._raw(connection, user, ISSUES, item.issue_id)
            self.store._update(connection, issue, user, {"state": "cancelled", "cancelled_at": utc_now(),
                "history": issue["history"] + [{"action": "approved_stop", "actor_id": user.user_id,
                    "at": utc_now(), "evidence": item.reason, "review_source_id": context["source_id"]}]}, issue["version"])
        if body.mode == "reopen":
            for item in body.proposal.handoff_dispositions:
                if item.action == "issue":
                    issue = self._raw(connection, user, ISSUES, item.issue_id)
                    self.store._update(connection, issue, user, {"assignee_id": item.assignee_id,
                        "history": issue["history"] + [{"action": "review_transfer", "actor_id": user.user_id,
                            "at": utc_now(), "evidence": item.reason, "review_source_id": context["source_id"]}]}, issue["version"])

    def _link(self, connection, user, project, source, body, *, plan_id=None, closeout_id=None):
        return self._create(connection, user, project, LINKS, stable_id(user.tenant_id, "project-review-link", source["id"]), {
            "project_id": project["id"], "source_record_id": source["id"], "from_closeout_id": body.from_closeout_id,
            "mode": body.mode, "plan_id": plan_id, "closeout_id": closeout_id,
            "work_dispositions": [item.model_dump() for item in body.proposal.work_dispositions],
            "handoff_dispositions": [item.model_dump() for item in body.proposal.handoff_dispositions],
            "issue_dispositions": [item.model_dump() for item in body.proposal.issue_dispositions],
            "reason": body.reason, "applied_at": utc_now()})

    def mark_applied(self, connection, user, projection, plan):
        source = self._source(ReadProjection(connection), user, projection["source_record_id"], write=True)
        body = self._parse(source)
        request = ApplyReview.model_validate(projection["apply_request"])
        fingerprint = stable_id(source["id"], request.model_dump())
        command_id, replay = self._command(connection, user, "review_apply", request.idempotency_key, fingerprint)
        if replay:
            raise ConflictError("原复核命令已经完成，请核对原结果。")
        project = self.governance._project(ReadProjection(connection), user, body.project_id, write=True)
        entry = self._create(connection, user, project, REVIEWS, stable_id(user.tenant_id, "project-review-applied", source["id"]), {
            **{key: value for key, value in projection.items() if key not in {"target_work_overrides", "apply_request"}},
            "mode": body.mode, "state": "applied", "plan_id": plan["id"], "applied_at": utc_now(),
            "source_version": request.version, "resolution": "批准重开，已发布新计划并原子重新取得资源"})
        self._apply_issues(connection, user, {"source_id": source["id"]}, body)
        self._link(connection, user, project, source, body, plan_id=plan["id"])
        self._save(connection, user, project, command_id, fingerprint, "review_apply", source["id"], entry["id"])

    @staticmethod
    def _closeout_model(body, plan):
        return CreateCloseout.model_validate({"project_id": body.project_id, "version": 1, "plan_id": plan["id"],
            **body.proposal.closeout.model_dump(), "idempotency_key": "review-replacement-closeout"})

    def closeout_body(self, source):
        body = self._parse(source)
        if body.mode != "replace_closeout":
            raise ValueError("此复核不是替代结项。")
        return body.proposal.closeout

    @staticmethod
    def is_closeout_source(source):
        return source.get("object_key") == "project_review" and source.get("values", {}).get("mode") == "replace_closeout"

    def apply(self, user, source_id, request):
        body = request if isinstance(request, ApplyReview) else ApplyReview.model_validate(request)
        fingerprint = stable_id(source_id, body.model_dump())
        # Reopen publishes through the execution transaction; its internal callback
        # consumes this approval and saves this exact command before COMMIT.
        with self.store._read_snapshot() as connection:
            user = self.governance._admit(connection, user)
            source = self._source(connection, user, source_id, write=True)
            parsed = self._parse(source)
            project = self.governance._project(connection, user, parsed.project_id, write=True)
            command_id = stable_id(user.tenant_id, "project-review-command", "review_apply", body.idempotency_key)
            rows = self._rows(connection, user, COMMANDS, "command_id", command_id)
            if rows:
                if rows[0]["fingerprint"] != fingerprint:
                    raise ConflictError("原应用标识用于不同复核请求。")
                return self._recover(connection, user, rows[0], replayed=True)
            if parsed.mode == "reopen":
                target = self.governance._source(connection, user, "project_plan", parsed.target_plan_record_id)
                self.records.policy.require(connection, user, target, "domain", full=True)
                old = self._raw(connection, user, CLOSEOUTS, parsed.from_closeout_id)
        if parsed.mode == "reopen":
            if body.plan_version is None:
                raise ValueError("重开应用须核对新计划来源版本。")
            self.execution.publish(user, parsed.target_plan_record_id, PublishPlan.model_validate({
                "version": body.plan_version, "project_version": body.project_version,
                "expected_plan_id": old["plan_id"], "change_id": source_id,
                "approval_version": body.version, "idempotency_key": body.idempotency_key}),
                recovery_request=body.model_dump())
            result = self.command_status(user, parsed.project_id, "review_apply", body.idempotency_key)
            result.pop("found", None)
            result["replayed"] = False
            return result
        if body.plan_version is not None:
            raise ValueError("替代结项不指定新计划版本。")
        with self.store._transaction() as connection:
            user = self.governance._admit(connection, user)
            command_id, replay = self._command(connection, user, "review_apply", body.idempotency_key, fingerprint)
            source = self._source(ReadProjection(connection), user, source_id, write=True)
            parsed = self._parse(source)
            self.execution.guard_project(connection, user, parsed.project_id)
            if replay:
                return self._recover(connection, user, replay, replayed=True)
            source, parsed, context = self._lock_context(connection, user, source, parsed)
            project = self.governance._project(connection, user, parsed.project_id, write=True)
            self.governance._version(source, body.version)
            self.governance._version(project, body.project_version)
            self._basis(source, context)
            if self._rows(connection, user, REVIEWS, "source_record_id", source_id):
                raise ConflictError("批准复核已经生效。")
            validation = self._validate(connection, user, parsed, context, source=source)
            impacts = self._impacts(connection, user, parsed, context)
            acknowledgements = self._acknowledgements(connection, user, source, validation["targets"])
            if len(acknowledgements) != len(validation["targets"]):
                raise ConflictError("新的剩余事项必须由当前明确接收人逐项重新确认。")
            entry = self._replace_closeout(connection, user, source, parsed, context, validation, acknowledgements)
            application = self._create(connection, user, project, REVIEWS, stable_id(user.tenant_id, "project-review-applied", source_id), {
                **impacts, "project_id": project["id"], "source_record_id": source_id, "source_content": self.governance._content(source),
                "mode": parsed.mode, "state": "applied", "from_closeout_id": parsed.from_closeout_id,
                "closeout_id": entry["id"], "source_version": body.version, "applied_at": utc_now(),
                "acknowledgement_ids": [item["id"] for item in acknowledgements.values()],
                "targets": validation["targets"],
                "resolution": "批准替代结项，原冻结结项及原工作、交接完整保留"})
            self._apply_issues(connection, user, {"source_id": source_id}, parsed)
            self._link(connection, user, project, source, parsed, closeout_id=entry["id"])
            head = context["head"]
            self.store._update(connection, head, user, {"closeout_id": entry["id"], "closed_at": utc_now()}, head["version"])
            self.governance._touch(connection, user, {source_id: source, project["id"]: project})
            command = self._save(connection, user, project, command_id, fingerprint, "review_apply", source_id, application["id"])
            return self._recover(connection, user, command, replayed=False)

    def _replace_closeout(self, connection, user, source, body, context, validation, acknowledgements):
        model = self._closeout_model(body, context["plan"])
        accepted = self.governance._acceptances(connection, user, context["project"], model.acceptance_ids, verify_files=True)
        stopped_issues = {item.issue_id for item in body.proposal.issue_dispositions}
        facts = {"project_content": self.governance._content(context["project"]), "plan_id": context["plan"]["id"],
                 "works": list(validation["effective_works"].values()),
                 "issues": [{**issue, "state": "cancelled", "approved_stop": True} if issue["id"] in stopped_issues else issue
                            for issue in context["issues"]],
                 "original_closeout_id": body.from_closeout_id,
                 "approved_work_dispositions": [item.model_dump() for item in body.proposal.work_dispositions],
                 "approved_issue_dispositions": [item.model_dump() for item in body.proposal.issue_dispositions]}
        entry = self._create(connection, user, context["project"], CLOSEOUTS, stable_id(user.tenant_id, "project-closeout", source["id"]), {
            "project_id": body.project_id, "source_record_id": source["id"], "source_content": self.governance._content(source),
            "plan_id": context["plan"]["id"], "close_type": model.close_type, "state": "closed",
            "acceptance_ids": model.acceptance_ids, "remaining": [item.model_dump() for item in model.remaining],
            "lessons": model.lessons, "summary": model.summary, "facts": facts, "execution_fingerprint": stable_id(facts),
            "acceptance_snapshots": {item["id"]: stable_id({key: value for key, value in item.items() if key not in {"version", "updated_at"}}) for item in accepted},
            "review_source_id": source["id"], "from_closeout_id": body.from_closeout_id,
            "closed_at": utc_now(), "closed_by": user.user_id, "closing_evidence": body.reason})
        for target in validation["targets"]:
            ack = acknowledgements[target["target_id"]]
            self._create(connection, user, context["project"], HANDOFFS,
                stable_id(user.tenant_id, "project-handoff", source["id"], target["item_kind"], target["item_id"]), {
                    "project_id": body.project_id, "source_record_id": source["id"], "closeout_id": entry["id"],
                    "item_id": target["item_id"], "item_kind": target["item_kind"], "assignee_id": target["assignee_id"],
                    "description": target["description"], "due_date": target["due_date"], "state": "accepted",
                    "accepted_by": ack["assignee_id"], "accepted_at": ack["confirmed_at"],
                    "acceptance_evidence": ack["evidence"], "review_acknowledgement_id": ack["id"],
                    "identity_version": ack["identity_version"], "history": [{"action": "review_accept", "actor_id": ack["assignee_id"],
                        "at": ack["confirmed_at"], "evidence": ack["evidence"], "acknowledgement_id": ack["id"]}]})
        return entry

    def public_closeout(self, connection, user, entry):
        """Project a replacement from its own effective approved facts."""
        source = self._source(ReadProjection(connection), user, entry["source_record_id"])
        body = self._parse(source)
        context = self._context(connection, user, body, source=source, require_current=False)
        if self.governance._content(source) != entry["source_content"]:
            raise ConflictError("替代结项固定的批准来源已变化。")
        handoffs = self.governance._authorize_archive(connection, user, entry, context["plan"])
        valid, reason = True, None
        try:
            accepted = self.governance._acceptances(connection, user, context["project"], entry["acceptance_ids"])
            for item in accepted:
                digest = stable_id({key: value for key, value in item.items() if key not in {"version", "updated_at"}})
                if entry["acceptance_snapshots"].get(item["id"]) != digest:
                    raise ConflictError("替代结项的验收事实已改变。")
            remaining_work_ids = {item["id"] for item in entry["remaining"] if item["kind"] == "work"}
            for work in entry["facts"]["works"]:
                if work["state"] == "completed" and work["id"] not in remaining_work_ids:
                    self.execution._check_work_material(ReadProjection(connection), user, work)
        except (AccessError, NotFoundError):
            raise
        except (ConflictError, ValueError) as error:
            valid, reason = False, str(error)
        result = {key: value for key, value in entry.items() if key not in {"kind", "tenant_id", "owner_id", "scope", "task_id", "source_content", "acceptance_snapshots"}}
        result.update(source_record_version=source["version"], basis_valid=valid, review_reason=reason,
                      effective_state="needs_review" if not valid else "closed", actions={"close": False})
        result["remaining"] = [{**item, "handoff_id": next(h["id"] for h in handoffs if h["item_id"] == item["id"] and h["item_kind"] == item["kind"]),
            "state": next(h["state"] for h in handoffs if h["item_id"] == item["id"] and h["item_kind"] == item["kind"]),
            "actions": {"accept": False}} for item in entry["remaining"]]
        result["resolution"] = "批准替代结项；批准停止/取消见处置清单，未将其记为实际完成"
        return result

    def supersession(self, connection, user, closeout_id, handoff_id=None):
        rows = self._rows(connection, user, LINKS, "from_closeout_id", closeout_id)
        if not rows:
            return None
        link = rows[-1]
        self._source(ReadProjection(connection), user, link["source_record_id"])
        if handoff_id:
            disposition = next((item for item in link["handoff_dispositions"] if item["handoff_id"] == handoff_id), None)
            return {"source_record_id": link["source_record_id"], "mode": link["mode"], "disposition": disposition,
                    "state": "historical_completed" if disposition and disposition["action"] == "preserve" else "superseded"}
        return {"source_record_id": link["source_record_id"], "mode": link["mode"], "plan_id": link.get("plan_id"),
                "closeout_id": link.get("closeout_id"), "reason": link["reason"], "state": "superseded"}

    def closeout_resolution(self, connection, user, entry):
        return self.supersession(connection, user, entry["id"])

    def handoff_resolution(self, connection, user, handoff):
        return self.supersession(connection, user, handoff["closeout_id"], handoff["id"])

    def _public(self, connection, user, source):
        body = self._parse(source)
        application = self._rows(connection, user, REVIEWS, "source_record_id", source["id"])
        applied = application[-1] if application else None
        if applied:
            self._source(connection, user, source["id"])
            if applied["source_content"] != self.governance._content(source):
                raise ConflictError("已应用复核的固定批准来源已变化。")
        context = self._context(connection, user, body, source=source, require_current=False)
        if applied and applied.get("closeout_id"):
            current_closeout = self._raw(connection, user, CLOSEOUTS, applied["closeout_id"])
            self.governance._authorize_archive(connection, user, current_closeout, context["plan"])
        if applied and applied.get("plan_id"):
            current_plan = self.execution._plan(ReadProjection(connection), user, applied["plan_id"])
            self.execution._references(ReadProjection(connection), user, current_plan["snapshots"])
            for work in self._rows(connection, user, WORKS, "plan_id", current_plan["id"]):
                self.execution._references(ReadProjection(connection), user, work.get("result_snapshots", {}))
                if work.get("actual_material_id"):
                    self.materials.get_locked(ReadProjection(connection), user, work["actual_material_id"])
        valid, reason, targets, acknowledgements = True, None, [], {}
        if applied:
            targets = applied.get("targets", [])
            for target in targets:
                try:
                    current = self.governance._assignee(connection, user, target["assignee_id"], list(context["records"].values()))
                except AccessError:
                    continue
                for identifier in applied.get("acknowledgement_ids", []):
                    ack = self._raw(connection, user, ACKS, identifier)
                    if ack["target_id"] == target["target_id"] and ack["identity_version"] == current.identity_version:
                        acknowledgements[target["target_id"]] = ack
        if not applied:
            try:
                if source["status"] == "approved":
                    self._source(connection, user, source["id"])
                head = context["head"]
                if not head or head["state"] != "closed" or head.get("closeout_id") != body.from_closeout_id:
                    raise ConflictError("原结项已被其他批准补救替代，请查看当前执行头。")
                self._basis(source, context)
                validation = self._validate(connection, user, body, context, source=source)
                self._impacts(connection, user, body, context)
                targets = validation["targets"]
                if source["status"] == "approved" and not source.get("active_process_id"):
                    acknowledgements = self._acknowledgements(connection, user, source, targets)
            except (AccessError, NotFoundError):
                raise
            except (ConflictError, ValueError) as error:
                valid, reason = False, str(error)
        can = self.governance._domain(connection, user, context["project"])
        try:
            self.records.policy.require(ReadProjection(connection), user, source, "domain", full=True)
            if context["target"]:
                self.records.policy.require(ReadProjection(connection), user, context["target"], "domain", full=True)
        except AccessError:
            can = False
        approved = source["status"] == "approved" and not source.get("active_process_id")
        result = {"id": applied["id"] if applied else source["id"], "project_id": body.project_id,
            "source_record_id": source["id"], "source_record_version": source["version"], "source_status": source["status"],
            "mode": body.mode, "state": "applied" if applied else "needs_review" if not valid else "ready" if approved else "awaiting_approval",
            "basis_valid": valid, "review_reason": reason, "from_closeout_id": body.from_closeout_id,
            "target_plan_record_id": body.target_plan_record_id, "proposal": body.proposal.model_dump(), "reason": body.reason,
            "old_plan_id": context["plan"]["id"], "old_scope": context["plan"].get("scope_statement"),
            "new_scope": context["target"]["values"].get("scope_statement") if context["target"] else context["plan"].get("scope_statement"),
            "target_plan_record_version": context["target"]["version"] if context["target"] else None,
            "resolution": applied.get("resolution") if applied else None,
            "plan_id": applied.get("plan_id") if applied else None, "closeout_id": applied.get("closeout_id") if applied else None,
            "actions": {"open_record": True, "apply": not applied and approved and valid and can and len(acknowledgements) == len(targets)}}
        result["targets"] = [{**target, "confirmed": target["target_id"] in acknowledgements,
            "acknowledgement_id": acknowledgements.get(target["target_id"], {}).get("id"),
            "actions": {"acknowledge": not applied and approved and valid and target["assignee_id"] == user.user_id and target["target_id"] not in acknowledgements}}
            for target in targets]
        return result

    def summary(self, connection, user, project):
        connection = ReadProjection(connection)
        self.governance._project(connection, user, project["id"])
        result = {"project_id": project["id"], "reviews": [], "visibility": "full", "boundary": BOUNDARY}
        try:
            result["context"] = self._public_context(connection, user, project)
        except (AccessError, NotFoundError):
            result.update(context=None, visibility="restricted")
        except (ConflictError, ValueError) as error:
            result.update(context=None, context_error=str(error))
        for source in self._rows(connection, user, RECORDS, "object_key", "project_review"):
            if source.get("values", {}).get("project_id") != project["id"]:
                continue
            try:
                self.records.policy.require(connection, user, source, "read", full=True)
                result["reviews"].append(self._public(connection, user, source))
            except AccessError:
                result["visibility"] = "restricted"
            except (ConflictError, NotFoundError, ValueError) as error:
                result["reviews"].append({"id": source["id"], "project_id": project["id"], "source_record_id": source["id"],
                    "source_record_version": source["version"], "source_status": source["status"],
                    "mode": source.get("values", {}).get("mode"), "state": "needs_review", "basis_valid": False,
                    "review_reason": str(error), "targets": [], "actions": {"apply": False, "open_record": True}})
        return result

    def read_summary(self, user, record_id):
        with self.store._read_snapshot() as connection:
            user = self.governance._admit(connection, user)
            record = self._record(connection, user, record_id)
            if record["object_key"] not in {"project", "project_review"}:
                raise ValueError("请选择项目或复核来源查看。")
            project_id = record["id"] if record["object_key"] == "project" else record["values"]["project_id"]
            result = self.summary(connection, user, self.governance._project(connection, user, project_id))
            if record["object_key"] == "project_review":
                result["reviews"] = [item for item in result["reviews"] if item["source_record_id"] == record_id]
            return result

    def _recover(self, connection, user, command, *, replayed):
        source = self._source(ReadProjection(connection), user, command["source_record_id"], approved=False)
        body = self._parse(source)
        project = self.governance._project(ReadProjection(connection), user, command["project_id"])
        self._context(connection, user, body, source=source, require_current=False)
        if command["action"] == "review_apply":
            self._source(ReadProjection(connection), user, source["id"])
            self.records.policy.require(ReadProjection(connection), user, source, "domain", full=True)
            self.records.policy.require(ReadProjection(connection), user, project, "domain", full=True)
            if body.target_plan_record_id:
                self._record(ReadProjection(connection), user, body.target_plan_record_id, write=True)
            application = self._raw(connection, user, REVIEWS, command["result_id"])
            result = {"review": self._public(connection, user, source)}
            if application.get("plan_id"):
                result["plan"] = self.execution._plan_public(connection, user, self.execution._plan(connection, user, application["plan_id"]))
            if application.get("closeout_id"):
                result["closeout"] = self.public_closeout(connection, user, self._raw(connection, user, CLOSEOUTS, application["closeout_id"]))
        elif command["action"] == "review_ack":
            ack = self._raw(connection, user, ACKS, command["result_id"])
            if ack["assignee_id"] != user.user_id:
                raise AccessError("仅原本人可恢复接收确认命令。")
            result = {"acknowledgement": {key: value for key, value in ack.items() if key not in {"tenant_id", "owner_id", "scope", "kind", "task_id", "identity_version", "source_content"}},
                      "review": self._public(connection, user, source)}
        else:
            raise ValueError("未知复核命令。")
        return {**result, "replayed": replayed}

    def command_status(self, user, record_id, action, idempotency_key):
        if action not in ACTIONS or not isinstance(idempotency_key, str) or not idempotency_key.strip() or len(idempotency_key) > 160:
            raise ValueError("请选择有效复核命令和原请求标识。")
        with self.store._read_snapshot() as connection:
            user = self.governance._admit(connection, user)
            record = self._record(connection, user, record_id)
            if record["object_key"] not in {"project", "project_review"}:
                raise ValueError("命令核对须选择项目或复核来源。")
            project_id = record["id"] if record["object_key"] == "project" else record["values"]["project_id"]
            self.governance._project(connection, user, project_id)
            if action == "review_create":
                identifier = stable_id(user.tenant_id, user.user_id, "record", self._creation_key(idempotency_key))
                try:
                    source = self._source(connection, user, identifier, approved=False)
                except NotFoundError:
                    return {"found": False}
                if source["values"]["project_id"] != project_id:
                    raise ConflictError("原命令属于其他项目。")
                self._context(connection, user, self._parse(source), source=source, require_current=False)
                return {"found": True, "record": self.records._present(self.records.policy.present(connection, user, source)), "replayed": True}
            identifier = stable_id(user.tenant_id, "project-review-command", action, idempotency_key)
            rows = self._rows(connection, user, COMMANDS, "command_id", identifier)
            if not rows:
                return {"found": False}
            if rows[0]["project_id"] != project_id:
                raise ConflictError("原命令属于其他项目。")
            return {"found": True, **self._recover(connection, user, rows[0], replayed=True)}


def install_project_review_routes(app, store, principal, execution, governance, materials=None, service=None):
    service = service or ProjectReviewService(store, execution, governance, materials)

    @app.post("/api/enterprise/project-reviews")
    def create(body: CreateReview, user=Depends(principal)):
        return service.create(user, body)

    @app.post("/api/enterprise/project-reviews/{source_id}/acknowledgements")
    def acknowledge(source_id: str, body: AcknowledgeReview, user=Depends(principal)):
        return service.acknowledge(user, source_id, body)

    @app.post("/api/enterprise/project-reviews/{source_id}/apply")
    def apply(source_id: str, body: ApplyReview, user=Depends(principal)):
        return service.apply(user, source_id, body)

    @app.get("/api/enterprise/project-reviews/summary")
    def summary(record_id: str, user=Depends(principal)):
        return service.read_summary(user, record_id)

    @app.get("/api/enterprise/project-reviews/command-status")
    def command_status(record_id: str, action: str, idempotency_key: str = Query(min_length=1, max_length=160), user=Depends(principal)):
        return service.command_status(user, record_id, action, idempotency_key)

    return service
