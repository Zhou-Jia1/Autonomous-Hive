"""Approved immutable project schedules, shared daily capacity and execution facts."""
from __future__ import annotations

import json
from datetime import date, datetime, timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo

from fastapi import Depends, Query

from hive.enterprise.materials import RecordMaterials
from hive.enterprise.procurement import exact_sum, rendered
from hive.enterprise.project_cost import ProjectCostService
from hive.enterprise.project_execution_models import (
    CreatePlan,
    PublishPlan,
    SetCapacity,
    WorkAction,
    valid_day,
    valid_timezone,
)
from hive.enterprise.records import RECORDS, RecordCreate, RecordService, current_user, lock_key, stable_id
from hive.enterprise.revenue_base import COLUMNS, ReadProjection
from hive.identity import active_principal, membership_guard
from hive.store import AccessError, ConflictError, NotFoundError, Principal, utc_now

PLANS = "enterprise_project_execution_plans"
HEADS = "enterprise_project_execution_heads"
WORKS = "enterprise_project_execution_work_items"
CALENDARS = "enterprise_member_capacity_calendars"
CAPACITIES = "enterprise_member_daily_capacities"
RESERVATIONS = "enterprise_project_execution_reservations"
COMMANDS = "enterprise_project_execution_commands"
CAPACITY_CHANGES = "enterprise_member_capacity_changes"
WORK_EVENTS = "enterprise_project_execution_work_events"
TERMINAL = {"completed", "cancelled"}


class ProjectExecutionService:
    def __init__(self, store, materials=None, governance=None):
        self.store = store
        self.records = RecordService(store)
        self.materials = materials or RecordMaterials(store)
        self.costs = ProjectCostService(store, self.materials)
        self.governance = governance

    def _admit(self, connection, user):
        membership_guard(self.store, connection, user.tenant_id)
        return current_user(self.store, connection, user)

    def _rows(self, connection, user, kind, field=None, value=None):
        query, args = f"SELECT {COLUMNS} FROM documents WHERE kind=? AND tenant_id=?", [kind, user.tenant_id]
        if field:
            query += " AND " + self.store._json_field(field) + "=?"
            args.append(self.store._query_argument(value, True))
        return [self.store._document(row) for row in connection.execute(query + " ORDER BY created_at,id", args)]

    def _raw(self, connection, user, kind, identifier):
        row = connection.execute(f"SELECT {COLUMNS} FROM documents WHERE kind=? AND tenant_id=? AND id=?",
                                 (kind, user.tenant_id, identifier)).fetchone()
        if row is None:
            raise NotFoundError("项目计划、工作包或关联资料不存在。")
        return self.store._document(row)

    def _record(self, connection, user, identifier, *, write=False):
        record = self.store._get(connection, RECORDS, identifier, user)
        self.records.policy.require(ReadProjection(connection), user, record, "domain" if write else "read", full=True)
        return record

    def _locked(self, connection, user, identifiers, *, write=True):
        return {identifier: self._record(connection, user, identifier, write=write) for identifier in sorted(set(identifiers))}

    @staticmethod
    def _content(record):
        return stable_id({key: record.get(key) for key in (
            "title", "values", "schema_snapshot", "schema_revision", "object_key", "status",
            "active_process_id", "scope", "owner_id", "material_ids",
        )})

    def _create(self, connection, user, main, kind, identifier, values):
        return self.store._create(connection, kind, {**values, "actor_id": user.user_id, "recorded_at": utc_now()},
                                  user, main["scope"], None, identifier)

    def _touch(self, connection, user, records, action):
        for identifier in sorted(records):
            record = records[identifier]
            # This compatible boolean is shared with cost and fulfillment. Never
            # replace another domain's pointer or rewrite approved content.
            record = self.store._update(connection, record, user, {
                "domain_locks": {**record.get("domain_locks", {}), "project_controls": True},
            }, record["version"])
            self.records._revision(connection, user, record, "project_execution_" + action)
            records[identifier] = record

    def _head(self, connection, user, project_id):
        entries = self._rows(connection, user, HEADS, "project_id", project_id)
        return entries[0] if entries else None

    def _plan(self, connection, user, identifier):
        return self._raw(connection, user, PLANS, identifier)

    @staticmethod
    def _version(record, version):
        if record["version"] != version:
            raise ConflictError("业务版本已变化，请刷新后操作。")

    @staticmethod
    def _valid(records):
        records = list(records)
        if not records:
            raise ValueError("项目计划缺少业务来源。")
        if len({r["scope"] for r in records}) != 1 or (
            records[0]["scope"] == "private" and len({r["owner_id"] for r in records}) != 1
        ):
            raise AccessError("项目执行全链须具有相同范围，私有来源须属于同一所有者。")
        if any(r.get("status") != "approved" or r.get("active_process_id") for r in records):
            raise ConflictError("项目计划及关联资料均须批准且无活动流程。")
        for record in records:
            for key, value in record.get("domain_locks", {}).items():
                compatible = key.startswith("revenue_") or (key in {"project_controls", "fulfillment"} and value is True)
                compatible = compatible or key == {"budget_plan": "budget_reservations"}.get(record["object_key"])
                if not compatible:
                    raise ConflictError("关联业务存在不兼容领域锁。")

    @staticmethod
    def _today(timezone):
        return datetime.now(ZoneInfo(timezone)).date().isoformat()

    @staticmethod
    def _dates(start, end):
        day, last = date.fromisoformat(start), date.fromisoformat(end)
        while day <= last:
            yield day.isoformat()
            day += timedelta(days=1)

    def _guard(self, connection, user, project_id=None, members=()):
        if project_id:
            lock_key(self.store, connection, stable_id(user.tenant_id, "project-execution-project", project_id))
        # A member guard covers every date, including previously unknown dates
        # and calendars; all projects and capacity edits share this same guard.
        for member_id in sorted(set(members)):
            lock_key(self.store, connection, stable_id(user.tenant_id, "member-capacity", member_id))

    def guard_project(self, connection, user, project_id):
        self._guard(connection, user, project_id)

    def guard_plan_capacity(self, connection, user, packages):
        self._guard(connection, user, members={p["assignee_id"] for p in packages})

    def close_resources(self, connection, user, plan, project):
        if plan["project_id"] != project["id"]:
            raise ConflictError("结项资源不属于当前项目。")
        self._release(connection, user, plan, reason="project_closed")

    def _command(self, connection, user, action, key, fingerprint):
        identifier = stable_id(user.tenant_id, "project-execution-command", action, key)
        lock_key(self.store, connection, identifier)
        rows = self._rows(connection, user, COMMANDS, "command_id", identifier)
        if rows and rows[0]["fingerprint"] != fingerprint:
            raise ConflictError("原命令标识已用于不同项目执行请求。")
        return identifier, rows[0] if rows else None

    def _save_command(self, connection, user, main, identifier, fingerprint, action, kind, entry, **extra):
        return self._create(connection, user, main, COMMANDS, identifier, {
            "command_id": identifier, "fingerprint": fingerprint, "action": action, "entry_kind": kind,
            "result_id": entry["id"], "project_id": extra.pop("project_id", entry.get("project_id")), **extra,
        })

    def _references(self, connection, user, identifiers):
        """Read the typed reference closure before taking sorted business locks."""
        connection = ReadProjection(connection)
        result, pending = {}, set(identifiers)
        while pending:
            identifier = min(pending)
            pending.remove(identifier)
            if identifier in result:
                continue
            record = self._record(connection, user, identifier)
            result[identifier] = record
            if len(result) > 2000:
                raise ValueError("项目关联来源超过支持范围。")
            for field in record.get("schema_snapshot", []):
                reference = record.get("values", {}).get(field["key"])
                if field.get("reference_key") and reference:
                    target = self._record(connection, user, reference)
                    if target.get("object_key") != field["reference_key"]:
                        raise ValueError("关联字段引用了错误业务对象。")
                    pending.add(reference)
        return result

    def _parse(self, source):
        if source.get("object_key") != "project_plan":
            raise ValueError("请选择项目执行计划业务记录。")
        values = source["values"]
        encoded = values.get("work_packages")
        if not isinstance(encoded, str):
            raise ValueError("工作包须为严格JSON文本。")  # noqa: TRY004 - public validation contract
        def distinct(pairs):
            value = {}
            for key, item in pairs:
                if key in value:
                    raise ValueError("工作包JSON不能含重复字段。")
                value[key] = item
            return value
        try:
            packages = json.loads(encoded, object_pairs_hook=distinct,
                                  parse_constant=lambda _: (_ for _ in ()).throw(ValueError("JSON不支持非有限值。")))
        except (TypeError, json.JSONDecodeError) as error:
            raise ValueError("工作包须为合法JSON数组。") from error
        return CreatePlan.model_validate({
            "project_id": values.get("project_id"), "version": 1, "title": source["title"],
            "scope_statement": values.get("scope_statement"), "timezone": values.get("timezone"),
            "packages": packages, "change_reason": values.get("change_reason"), "idempotency_key": "validate-source",
        })

    def _package_records(self, connection, user, body, source_id=None):
        ids = {body.project_id, *(p.deliverable_id for p in body.packages)}
        if source_id:
            ids.add(source_id)
        baseline = self.costs._baseline(ReadProjection(connection), user, body.project_id)
        if baseline:
            self.costs._check_fact(ReadProjection(connection), user, baseline)
            ids.update(baseline["snapshots"])
        return self._references(connection, user, ids), baseline

    def _validate_packages(self, connection, user, body, records, *, source_id=None):
        project = records[body.project_id]
        if project["object_key"] != "project":
            raise ValueError("计划须关联真实项目。")
        self._valid(records.values())
        if source_id and records[source_id]["values"]["project_id"] != body.project_id:
            raise ConflictError("计划项目关联已变化。")
        for package in body.packages:
            deliverable = records[package.deliverable_id]
            if deliverable["object_key"] != "deliverable" or deliverable["values"].get("project_id") != project["id"]:
                raise ValueError("工作包须映射当前项目的真实交付。")
            assignee = active_principal(self.store, ReadProjection(connection), Principal(package.assignee_id, user.tenant_id, "", ""))
            for record in records.values():
                self.records.policy.require(ReadProjection(connection), assignee, record, "read", full=True)
        return project

    @staticmethod
    def _creation_key(key):
        return "project-execution:" + stable_id(key)

    def create_plan(self, user, request):
        body = request if isinstance(request, CreatePlan) else CreatePlan.model_validate(request)
        key = self._creation_key(body.idempotency_key)
        identifier = stable_id(user.tenant_id, user.user_id, "record", key)
        with self.store._read_snapshot() as connection:
            user = self._admit(connection, user)
            # A committed draft is recoverable with its original parent version.
            try:
                existing = [self._record(ReadProjection(connection), user, identifier)]
            except NotFoundError:
                existing = []
            if not existing:
                sources, _ = self._package_records(connection, user, body)
                project = self._validate_packages(connection, user, body, sources)
                self.records.policy.require(ReadProjection(connection), user, project, "domain", full=True)
                self._version(project, body.version)
                # A draft can prepare an approved remedy without reactivating
                # the project. Closed publication remains guarded by review.
            else:
                project = self._record(ReadProjection(connection), user, body.project_id)
            self.records.policy.require(ReadProjection(connection), user, project, "domain", full=True)
        values = {"project_id": body.project_id, "timezone": body.timezone, "scope_statement": body.scope_statement,
                  "work_packages": json.dumps([p.model_dump() for p in body.packages], ensure_ascii=False, sort_keys=True, separators=(",", ":")),
                  "change_reason": body.change_reason, "request_digest": stable_id(body.model_dump())}
        record = self.records.create(user, RecordCreate(object_key="project_plan", title=body.title,
                                                        values=values, scope=project["scope"], idempotency_key=key))
        return {"record": record, "replayed": bool(existing)}

    def _calendar(self, connection, user, member_id):
        rows = self._rows(connection, user, CALENDARS, "member_id", member_id)
        return rows[0] if rows else None

    def _occupied(self, connection, user, member_id, day, *, excluding=()):
        return [r for r in self._rows(connection, user, RESERVATIONS, "member_id", member_id)
                if r["date"] == day and r["state"] == "active" and r["plan_id"] not in excluding]

    def _capacity_rows(self, connection, user, member_id):
        return {r["date"]: r for r in self._rows(connection, user, CAPACITIES, "member_id", member_id)}

    def _reserve(self, connection, user, source, plan, work, package):
        if work["state"] in TERMINAL:
            return
        for day in self._dates(max(package["start_date"], self._today(plan["timezone"])), package["end_date"]):
            identifier = stable_id(user.tenant_id, "project-execution-reservation", work["id"], day)
            self._create(connection, user, source, RESERVATIONS, identifier, {
                "project_id": plan["project_id"], "plan_id": plan["id"], "work_id": work["id"],
                "member_id": package["assignee_id"], "timezone": plan["timezone"], "date": day,
                "hours": package["daily_hours"], "state": "active",
            })

    def _release(self, connection, user, plan, *, work_id=None, reason):
        today = self._today(plan["timezone"])
        for reservation in self._rows(connection, user, RESERVATIONS, "plan_id", plan["id"]):
            if reservation["state"] == "active" and reservation["date"] >= today and (work_id is None or reservation["work_id"] == work_id):
                self.store._update(connection, reservation, user, {"state": "released", "released_at": utc_now(), "release_reason": reason}, reservation["version"])

    def _check_plan(self, connection, user, plan, records=None, *, write=False):
        projection = ReadProjection(connection)
        if records is None:
            records = {identifier: self._record(projection, user, identifier, write=write) for identifier in sorted(plan["snapshots"])}
        for identifier, fingerprint in plan["snapshots"].items():
            record = records.get(identifier)
            if record is None:
                record = self._record(projection, user, identifier, write=write)
            self.records.policy.require(projection, user, record, "domain" if write else "read", full=True)
            if self._content(record) != fingerprint:
                raise ConflictError("执行计划固定的批准来源、字段或材料已变化。")
        return records

    def publish(self, user, source_record_id, request, *, recovery_request=None):
        body = request if isinstance(request, PublishPlan) else PublishPlan.model_validate(request)
        payload = body.model_dump()
        # I and earlier commands predate the optional review version. Preserve
        # their exact fingerprint when no new recovery protocol is requested.
        if payload["approval_version"] is None:
            payload.pop("approval_version")
        if recovery_request is not None:
            if (not isinstance(recovery_request, dict) or body.approval_version != recovery_request.get("version")
                    or body.project_version != recovery_request.get("project_version")
                    or body.version != recovery_request.get("plan_version")
                    or body.idempotency_key != recovery_request.get("idempotency_key")):
                raise ValueError("复核应用须保留完整原始请求与审批版本。")
            fingerprint = stable_id(source_record_id, payload, recovery_request)
        else:
            fingerprint = stable_id(source_record_id, payload)
        with self.store._transaction() as connection:
            user = self._admit(connection, user)
            command_id, replay = self._command(connection, user, "publish", body.idempotency_key, fingerprint)
            if recovery_request is not None:
                if not body.change_id or self.governance is None or self.governance.reviews is None:
                    raise ConflictError("复核应用服务不可用。")
                self.governance.reviews.guard_apply(connection, user, body.change_id, recovery_request)
            if replay:
                original_plan = self._plan(connection, user, replay["result_id"])
                original_records = self._check_plan(ReadProjection(connection), user, original_plan)
                authority_ids = {original_plan["project_id"], original_plan["source_record_id"]}
                if original_plan.get("change_id"):
                    authority_ids.add(original_plan["change_id"])
                for identifier in sorted(authority_ids):
                    record = original_records.get(identifier)
                    if record is None:
                        record = self._record(ReadProjection(connection), user, identifier)
                    self.records.policy.require(ReadProjection(connection), user, record, "domain", full=True)
                return self._command_result(connection, user, replay)
            projection = ReadProjection(connection)
            source = self._record(projection, user, source_record_id)
            parsed = self._parse(source)
            self._guard(connection, user, parsed.project_id)
            head = self._head(connection, user, parsed.project_id)
            previous = self._plan(connection, user, head["current_plan_id"]) if head else None
            members = {p.assignee_id for p in parsed.packages}
            if previous:
                members.update(p["assignee_id"] for p in previous["packages"])
            self._guard(connection, user, members=members)
            sources, baseline = self._package_records(projection, user, parsed, source_record_id)
            if previous:
                if recovery_request is None:
                    sources.update(self._check_plan(projection, user, previous))
                else:
                    # Read invalid historical sources under current ACL, but do
                    # not treat them as valid evidence for a newly redone work.
                    sources.update({identifier: self._record(projection, user, identifier)
                                    for identifier in previous["snapshots"]})
                for completed in self._rows(connection, user, WORKS, "plan_id", previous["id"]):
                    if completed["state"] == "completed":
                        for identifier in completed.get("result_snapshots", {}):
                            sources[identifier] = self._record(projection, user, identifier)
            if body.change_id:
                if self.governance is None:
                    raise ConflictError("项目变更审批服务不可用。")
                for identifier in self.governance.publish_references(projection, user, body.change_id):
                    sources[identifier] = self._record(projection, user, identifier)
            records = self._locked(connection, user, sources, write=False)
            # Publishing controls the project and its approved plan source.
            # Funding, deliverables and historical sources remain fully readable
            # and row locked; their financial/content write rights are separate.
            for identifier in sorted({parsed.project_id, source_record_id}):
                self.records.policy.require(projection, user, records[identifier], "domain", full=True)
            # Re-read closure after locks. A concurrent reference edit must retry
            # before any facts or reservations are written.
            current_source = records[source_record_id]
            current_parsed = self._parse(current_source)
            fresh_sources, fresh_baseline = self._package_records(projection, user, current_parsed, source_record_id)
            if (set(fresh_sources) - set(records) or current_parsed.model_dump() != parsed.model_dump()
                    or (fresh_baseline or {}).get("id") != (baseline or {}).get("id")):
                raise ConflictError("计划业务来源发生并发变化，请刷新重试。")
            validated_records = ({identifier: records[identifier] for identifier in fresh_sources}
                                 if recovery_request is not None else records)
            project = self._validate_packages(connection, user, parsed, validated_records, source_id=source_record_id)
            self._version(current_source, body.version)
            self._version(project, body.project_version)
            if (previous["id"] if previous else None) != body.expected_plan_id:
                raise ConflictError("请明确指定被替代的当前执行计划。")
            if any(p["source_record_id"] == source_record_id for p in self._rows(connection, user, PLANS, "project_id", project["id"])):
                raise ConflictError("该批准源已发布，请新建并审批计划修订。")
            packages = [p.model_dump() for p in parsed.packages]
            old_works = {w["key"]: w for w in self._rows(connection, user, WORKS, "plan_id", previous["id"])} if previous else {}
            new_by_key = {p["key"]: p for p in packages}
            change = None
            if previous:
                if not body.change_id or self.governance is None:
                    raise ConflictError("替代当前计划须提供独立批准的项目变更。")
                change = self.governance.validate_change_locked(connection, user, body.change_id, previous, current_source, packages, records,
                    approval_version=body.approval_version, recovery_request=recovery_request)
            elif body.change_id:
                raise ValueError("首次计划发布不能指定替代变更。")
            recovery = bool(change and change.get("recovery"))
            if recovery:
                if recovery_request is None or not head or head["state"] != "closed":
                    raise ConflictError("请通过已批准复核方案的应用入口恢复已结项项目。")
                change["apply_request"] = recovery_request
                change["publish_command_id"] = command_id
                if set(change.get("completed_dispositions", [])) != {work["id"] for work in old_works.values()}:
                    raise ConflictError("批准复核须逐项明确原工作处置，不能静默遗漏。")
            elif head and head["state"] == "closed":
                raise ConflictError("已结项项目不能发布普通计划，须先提交批准复核。")
            elif recovery_request is not None or body.approval_version is not None:
                raise ConflictError("普通变更不能冒用复核恢复请求。")
            for key, old in old_works.items():
                if old["state"] == "completed" and not recovery:
                    if key not in new_by_key or any(new_by_key[key][f] != old[f] for f in new_by_key[key]):
                        raise ConflictError("计划修订不能删除或改写已完成工作及其真实交付。")
                    self._check_work_material(projection, user, old)
            overrides = change.get("target_work_overrides", {}) if recovery else {}
            snapshot_ids = set(records)
            if recovery:
                snapshot_ids = set(fresh_sources) | {body.change_id}
                for inherited in overrides.values():
                    snapshot_ids.update(inherited.get("result_snapshots", {}))
                if snapshot_ids - set(records):
                    raise ConflictError("继承成果的完整来源未被同时锁定，请重新核对复核。")
            requested = {}
            for package in packages:
                old = overrides.get(package["key"]) if recovery else old_works.get(package["key"])
                if old and old["state"] == "completed":
                    continue
                calendar = self._calendar(connection, user, package["assignee_id"])
                if calendar is None:
                    raise ConflictError("受派成员尚未明确配置日容量，不能假定可用工时。")
                if calendar["timezone"] != parsed.timezone:
                    raise ConflictError("计划时区须与成员固定容量日历时区一致。")
                if package["end_date"] < self._today(parsed.timezone):
                    raise ConflictError("未完成工作不能发布为全部已过期排期。")
                for day in self._dates(max(package["start_date"], self._today(parsed.timezone)), package["end_date"]):
                    requested.setdefault((package["assignee_id"], day), []).append(Decimal(package["daily_hours"]))
            capacity = {member: self._capacity_rows(connection, user, member) for member in members}
            occupancy = {}
            for member in sorted(members):
                for reservation in self._rows(connection, user, RESERVATIONS, "member_id", member):
                    if reservation["state"] == "active" and (not previous or reservation["plan_id"] != previous["id"]):
                        occupancy.setdefault((member, reservation["date"]), []).append(Decimal(reservation["hours"]))
            for (member, day), demands in sorted(requested.items()):
                configured = capacity[member].get(day)
                if configured is None:
                    raise ConflictError("成员排期日期容量未知，请先明确配置。")
                used = exact_sum([*occupancy.get((member, day), []), *demands])
                if used > Decimal(configured["available_hours"]):
                    # Do not disclose the hidden project's title, identity or hours.
                    raise ConflictError("成员所选日期可用容量不足，存在跨项目排期占用。")
            plan_id = stable_id(user.tenant_id, "project-execution-plan", source_record_id)
            values = {
                "project_id": project["id"], "source_record_id": source_record_id,
                "title": parsed.title, "scope_statement": parsed.scope_statement, "timezone": parsed.timezone,
                "packages": packages, "previous_plan_id": previous["id"] if previous else None,
                "change_id": body.change_id, "change_reason": parsed.change_reason,
                "project_content": self._content(project), "source_content": self._content(current_source),
                "snapshots": {identifier: self._content(records[identifier]) for identifier in sorted(snapshot_ids)},
                "funding_baseline_record_id": baseline["baseline_record_id"] if baseline else None,
                "funding_baseline_id": baseline["id"] if baseline else None,
                "amount": baseline["amount"] if baseline else None, "currency": baseline["currency"] if baseline else None,
                "change_approval": {"id": body.change_id, "content": self._content(records[body.change_id])} if body.change_id else None,
            }
            if recovery:
                values["review_source_id"] = body.change_id
                values["review_from_closeout_id"] = change["from_closeout_id"]
            plan = self._create(connection, user, current_source, PLANS, plan_id, values)
            if previous:
                self._release(connection, user, previous, reason="plan_replaced")
            for package in packages:
                old = overrides.get(package["key"]) if recovery else old_works.get(package["key"])
                carried = bool(old and (old["state"] == "completed" or (old["state"] == "in_progress"
                               and old["deliverable_id"] == package["deliverable_id"] and old["assignee_id"] == package["assignee_id"])))
                work_id = stable_id(user.tenant_id, "project-execution-work", plan_id, package["key"])
                work = self._create(connection, user, current_source, WORKS, work_id, {
                    **package, "project_id": project["id"], "plan_id": plan_id,
                    "state": old["state"] if carried else "pending",
                    "previous_work_id": old["id"] if old else None,
                    "actual_material_id": old.get("actual_material_id") if carried else None,
                    "actual_deliverable_id": old.get("actual_deliverable_id", old["deliverable_id"]) if carried and old["state"] == "completed" else None,
                    "result_snapshots": old.get("result_snapshots", {}) if carried else {},
                    "result_content": old.get("result_content") if carried else None,
                    "material_sha256": old.get("material_sha256") if carried else None,
                    "material_bytes": old.get("material_bytes") if carried else None,
                    "material_version": old.get("material_version") if carried else None,
                    "evidence": old.get("evidence", "") if carried else "",
                    "started_at": old.get("started_at") if carried else None,
                    "completed_at": old.get("completed_at") if carried else None,
                    "completed_by": (old.get("completed_by") or old.get("assignee_id")) if carried and old["state"] == "completed" else None,
                })
                self._reserve(connection, user, current_source, plan, work, package)
            if head:
                head_changes = {"current_plan_id": plan_id}
                if recovery:
                    head_changes.update(state="active", closeout_id=None, closed_at=None, review_source_id=body.change_id)
                self.store._update(connection, head, user, head_changes, head["version"])
            else:
                self._create(connection, user, project, HEADS, stable_id(user.tenant_id, "project-execution-head", project["id"]), {
                    "project_id": project["id"], "current_plan_id": plan_id, "state": "active",
                })
            if change:
                self.governance.mark_change_applied(connection, user, change, plan)
            self._touch(connection, user, {identifier: records[identifier] for identifier in snapshot_ids}, "published")
            command = self._save_command(connection, user, current_source, command_id, fingerprint, "publish", PLANS, plan)
            return self._command_result(connection, user, command, replayed=False)

    def _check_work_material(self, connection, user, work):
        if not work.get("actual_material_id"):
            return
        for identifier, fingerprint in work.get("result_snapshots", {}).items():
            source = self._record(ReadProjection(connection), user, identifier)
            if self._content(source) != fingerprint:
                raise ConflictError("工作固定的实际成果来源、审批或范围已变化。")
        material = self.materials.get_locked(ReadProjection(connection), user, work["actual_material_id"])
        actual_id = work.get("actual_deliverable_id") or work["deliverable_id"]
        if material["record_id"] != actual_id or any(
            material[key] != work.get("material_" + key) for key in ("sha256", "bytes", "version")
        ):
            raise ConflictError("工作完成固定文件已变化，请核对原成果。")

    def _work_public(self, connection, user, work, *, checked_plan=None, work_index=None, head=None):
        connection = ReadProjection(connection)
        plan = checked_plan or self._plan(connection, user, work["plan_id"])
        if checked_plan is None:
            self._check_plan(connection, user, plan)
        self._check_work_material(connection, user, work)
        fields = ("id", "plan_id", "project_id", "key", "title", "deliverable_id", "assignee_id", "start_date", "end_date",
                  "daily_hours", "predecessors", "description", "state", "actual_material_id", "evidence", "version",
                  "actual_deliverable_id", "previous_work_id", "started_at", "completed_at", "completed_by", "cancelled_at", "created_at", "updated_at")
        result = {key: work[key] for key in fields if key in work}
        result_id = work.get("actual_deliverable_id") or (work["deliverable_id"] if work.get("actual_material_id") else None)
        result["result_source_version"] = self._record(connection, user, result_id)["version"] if result_id else None
        head = head or self._head(connection, user, work["project_id"])
        current = bool(head and head["state"] == "active" and head["current_plan_id"] == work["plan_id"])
        assigned = user.user_id == work["assignee_id"]
        predecessors = work_index or {w["key"]: w for w in self._rows(connection, user, WORKS, "plan_id", plan["id"])}
        ready = all(predecessors[p]["state"] == "completed" for p in work["predecessors"])
        if ready:
            for key in work["predecessors"]:
                self._check_work_material(connection, user, predecessors[key])
        result["actions"] = {
            "start": current and assigned and ready and work["state"] == "pending",
            "complete": current and assigned and ready and work["state"] == "in_progress",
            "cancel": current and assigned and work["state"] not in TERMINAL,
        }
        return result

    def act(self, user, work_id, request):
        body = request if isinstance(request, WorkAction) else WorkAction.model_validate(request)
        fingerprint = stable_id(work_id, body.model_dump())
        # Verify bytes outside the write transaction; repeat metadata and source
        # checks while the sorted parent records are locked below.
        verified = self.materials.verify(user, body.material_id) if body.material_id else None
        with self.store._transaction() as connection:
            user = self._admit(connection, user)
            command_id, replay = self._command(connection, user, "work", body.idempotency_key, fingerprint)
            if replay:
                return self._command_result(connection, user, replay)
            work = self._raw(connection, user, WORKS, work_id)
            self._guard(connection, user, work["project_id"])
            plan = self._plan(connection, user, work["plan_id"])
            self.guard_plan_capacity(connection, user, plan["packages"])
            result_id = body.result_record_id or work["deliverable_id"]
            result_sources = self._references(ReadProjection(connection), user, {result_id}) if body.action == "complete" else {}
            completed_works = [completed for completed in self._rows(connection, user, WORKS, "plan_id", plan["id"])
                               if completed["state"] == "completed"]
            completed_sources = {identifier for completed in completed_works for identifier in completed.get("result_snapshots", {})}
            records = self._locked(connection, user, {*plan["snapshots"], *result_sources, *completed_sources}, write=False)
            self._check_plan(connection, user, plan, records)
            for completed in completed_works:
                self._check_work_material(ReadProjection(connection), user, completed)
            # Work rows are changed only under the project guard. No incidental
            # historical record locks are taken by presentation/material readers.
            work = self._raw(connection, user, WORKS, work_id)
            head = self._head(connection, user, work["project_id"])
            if not head or head["state"] != "active" or head["current_plan_id"] != plan["id"]:
                raise ConflictError("仅当前未结项项目的工作可以推进。")
            if work["assignee_id"] != user.user_id:
                raise AccessError("只有当前受派成员可以推进工作。")
            self._version(work, body.version)
            if not self._work_public(connection, user, work)["actions"][body.action]:
                raise ConflictError("工作状态或前置完成条件不允许此动作。")
            values = {"state": {"start": "in_progress", "complete": "completed", "cancel": "cancelled"}[body.action],
                      "evidence": body.evidence, {"start": "started_at", "complete": "completed_at", "cancel": "cancelled_at"}[body.action]: utc_now()}
            if body.action == "complete":
                values["completed_by"] = user.user_id
            if verified:
                result_source = records[result_id]
                if result_source["object_key"] != "deliverable" or result_source["values"].get("project_id") != work["project_id"]:
                    raise ValueError("实际成果版本须属于原工作包的同一真实项目。")
                self._valid(records.values())
                fresh_result = self._references(ReadProjection(connection), user, {result_id})
                if set(fresh_result) != set(result_sources):
                    raise ConflictError("实际成果版本的关联来源发生并发变化，请重试。")
                material = self.materials.get_locked(ReadProjection(connection), user, body.material_id)
                if material["record_id"] != result_id or any(material[k] != verified[k] for k in ("version", "sha256", "bytes")):
                    raise ConflictError("完成文件不属于真实交付或已发生变化。")
                if material["bytes"] <= 0:
                    raise ConflictError("完成工作须归档非空实际成果文件。")
                if material["id"] not in result_source.get("material_ids", []):
                    raise ConflictError("完成文件没有包含于批准交付资料。")
                values.update(actual_material_id=material["id"], material_sha256=material["sha256"],
                              material_bytes=material["bytes"], material_version=material["version"],
                              actual_deliverable_id=result_id, result_content=self._content(result_source),
                              result_snapshots={identifier: self._content(records[identifier]) for identifier in result_sources})
                new_sources = {identifier: records[identifier] for identifier in result_sources if identifier not in plan["snapshots"]}
                self._touch(connection, user, new_sources, "result_archived")
            updated = self.store._update(connection, work, user, values, body.version)
            if body.action in {"complete", "cancel"}:
                self._release(connection, user, plan, work_id=work_id, reason="work_" + body.action)
            event = self._create(connection, user, records[plan["source_record_id"]], WORK_EVENTS, command_id, {
                "project_id": work["project_id"], "plan_id": plan["id"], "work_id": work_id,
                "action": body.action, "previous_state": work["state"], "work": updated,
            })
            command = self._save_command(connection, user, records[plan["project_id"]], command_id, fingerprint, "work", WORK_EVENTS, event)
            return self._command_result(connection, user, command, replayed=False)

    def _capacity_audience(self, connection, user, member_id):
        active_principal(self.store, ReadProjection(connection), Principal(member_id, user.tenant_id, "", ""))
        if user.user_id != member_id and user.role != "admin":
            # Availability is a scheduling fact. Readers may see capacity only
            # when they fully read a current project assigning this member.
            visible = False
            for head in self._rows(connection, user, HEADS):
                plan = self._plan(connection, user, head["current_plan_id"])
                if any(p["assignee_id"] == member_id for p in plan["packages"]):
                    try:
                        self._check_plan(connection, user, plan)
                        visible = True
                        break
                    except (AccessError, NotFoundError, ConflictError):
                        continue
            if not visible:
                raise AccessError("当前无权读取该成员日容量。")

    def _capacity(self, connection, user, member_id, date_from, date_to, timezone):
        connection = ReadProjection(connection)
        self._capacity_audience(connection, user, member_id)
        calendar = self._calendar(connection, user, member_id)
        if calendar and calendar["timezone"] != timezone:
            raise ConflictError("成员已有固定容量日历时区，不能切换时区重复排期。")
        capacities = self._capacity_rows(connection, user, member_id)
        reservations = self._rows(connection, user, RESERVATIONS, "member_id", member_id)
        by_day = {}
        for reservation in reservations:
            if reservation["state"] == "active":
                by_day.setdefault(reservation["date"], []).append(reservation)
        audience_full = self._can_total(connection, user, {"owner_id": user.user_id, "scope": "team"})
        plan_visibility = {}
        all_full, days = True, []
        for day in self._dates(date_from, date_to):
            row = capacities.get(day)
            occupied = by_day.get(day, [])
            visible = []
            for entry in occupied:
                if entry["plan_id"] not in plan_visibility:
                    try:
                        plan = self._plan(connection, user, entry["plan_id"])
                        self._check_plan(connection, user, plan)
                        for historical_work in self._rows(connection, user, WORKS, "plan_id", plan["id"]):
                            self._check_work_material(connection, user, historical_work)
                        plan_visibility[entry["plan_id"]] = True
                    except (AccessError, NotFoundError, ConflictError):
                        plan_visibility[entry["plan_id"]] = False
                if plan_visibility[entry["plan_id"]]:
                    visible.append({key: entry[key] for key in ("project_id", "plan_id", "work_id", "date", "hours")})
            # The potential audience is checked even for an empty day. A field
            # restriction must not become an oracle for hidden project load.
            full = audience_full and len(visible) == len(occupied)
            all_full = all_full and full
            total = exact_sum(Decimal(r["hours"]) for r in occupied) if full else None
            available = row["available_hours"] if row else None
            days.append({"date": day, "version": row["version"] if row else 0,
                         "available_hours": available, "occupied_hours": rendered(total) if full else None,
                         "remaining_hours": rendered(exact_sum([Decimal(available), total.copy_negate()])) if full and row else None,
                         "visibility": "full" if full else "restricted", "allocations": visible})
        return {"member_id": member_id, "timezone": timezone, "can_manage": user.user_id == member_id or user.role == "admin",
                "calendar_configured": calendar is not None, "totals_visibility": "full" if all_full else "restricted", "days": days}

    def capacity(self, user, member_id, date_from, date_to, timezone):
        valid_day(date_from)
        valid_day(date_to)
        valid_timezone(timezone)
        if date_from > date_to or (date.fromisoformat(date_to) - date.fromisoformat(date_from)).days > 730:
            raise ValueError("容量查询范围须为1至731日。")
        with self.store._read_snapshot() as connection:
            user = self._admit(connection, user)
            return self._capacity(connection, user, member_id, date_from, date_to, timezone)

    def set_capacity(self, user, request):
        body = request if isinstance(request, SetCapacity) else SetCapacity.model_validate(request)
        fingerprint = stable_id(body.model_dump())
        with self.store._transaction() as connection:
            user = self._admit(connection, user)
            command_id, replay = self._command(connection, user, "capacity", body.idempotency_key, fingerprint)
            if user.user_id != body.member_id and user.role != "admin":
                raise AccessError("仅本人或管理员可以配置成员日容量。")
            if replay:
                return self._command_result(connection, user, replay)
            self._guard(connection, user, members={body.member_id})
            self._capacity_audience(connection, user, body.member_id)
            calendar = self._calendar(connection, user, body.member_id)
            if calendar and calendar["timezone"] != body.timezone:
                raise ConflictError("成员首次明确的容量日历时区固定，不能切换后重复占用。")
            rows = self._capacity_rows(connection, user, body.member_id)
            occupancy = {}
            for reservation in self._rows(connection, user, RESERVATIONS, "member_id", body.member_id):
                if reservation["state"] == "active":
                    occupancy.setdefault(reservation["date"], []).append(Decimal(reservation["hours"]))
            for day in body.days:
                existing = rows.get(day.date)
                if (existing["version"] if existing else 0) != day.version:
                    raise ConflictError("成员日容量版本已变化，请刷新。")
                if Decimal(day.available_hours) < exact_sum(occupancy.get(day.date, [])):
                    raise ConflictError("成员日容量不能低于已有有效排期占用。")
            main = {"scope": "team"}
            if calendar is None:
                calendar = self._create(connection, user, main, CALENDARS, stable_id(user.tenant_id, "member-capacity-calendar", body.member_id), {
                    "member_id": body.member_id, "timezone": body.timezone,
                })
            changes = []
            for day in sorted(body.days, key=lambda d: d.date):
                existing = rows.get(day.date)
                values = {"member_id": body.member_id, "date": day.date, "timezone": body.timezone,
                          "available_hours": day.available_hours, "reason": body.reason, "actor_id": user.user_id}
                if existing:
                    entry = self.store._update(connection, existing, user, values, existing["version"])
                else:
                    entry = self._create(connection, user, main, CAPACITIES, stable_id(user.tenant_id, "member-capacity-day", body.member_id, day.date), values)
                changes.append({"date": day.date, "previous_hours": existing["available_hours"] if existing else None,
                                "available_hours": day.available_hours, "version": entry["version"]})
            audit = self._create(connection, user, main, CAPACITY_CHANGES, command_id, {
                "member_id": body.member_id, "timezone": body.timezone, "days": changes, "reason": body.reason,
                "date_from": min(d.date for d in body.days), "date_to": max(d.date for d in body.days),
            })
            command = self._save_command(connection, user, main, command_id, fingerprint, "capacity", CAPACITY_CHANGES, audit, member_id=body.member_id)
            return self._command_result(connection, user, command, replayed=False)

    def _can_total(self, connection, user, project):
        keys = {"project", "project_plan", "deliverable", "project_baseline", "budget_plan", "project_change", "project_closeout"}
        definitions = {key: {} for key in keys}
        for kind in ("enterprise_schemas", "enterprise_schema_versions"):
            for schema in self._rows(connection, user, kind):
                key = schema.get("key", schema.get("schema_key"))
                if key in definitions:
                    definitions[key].update({f["key"]: f for f in schema.get("fields", [])})
        owners = [project["owner_id"]] + ([user.user_id, "project-execution-other-owner"] if project["scope"] == "team" else [])
        for key, fields in definitions.items():
            for owner in owners:
                probe = {"id": "project-execution-audience", "tenant_id": user.tenant_id, "owner_id": owner,
                         "scope": project["scope"], "object_key": key, "schema_snapshot": list(fields.values()), "values": {}}
                try:
                    self.records.policy.require(ReadProjection(connection), user, probe, "read", full=True)
                except AccessError:
                    return False
        return True

    def _plan_public(self, connection, user, plan):
        connection = ReadProjection(connection)
        records = self._check_plan(connection, user, plan)
        fields = ("id", "project_id", "source_record_id", "title", "scope_statement", "timezone", "packages",
                  "previous_plan_id", "change_id", "change_reason", "funding_baseline_record_id", "funding_baseline_id",
                  "amount", "currency", "change_approval", "actor_id", "recorded_at", "version",
                  "review_source_id", "review_from_closeout_id")
        result = {key: plan[key] for key in fields if key in plan}
        result["source_record_version"] = records[plan["source_record_id"]]["version"]
        return result

    def _summary(self, connection, user, project):
        connection = ReadProjection(connection)
        self.records.policy.require(connection, user, project, "read", full=True)
        head = self._head(connection, user, project["id"])
        plans = self._rows(connection, user, PLANS, "project_id", project["id"])
        visible, public_plans, public_works = [], [], []
        full = self._can_total(connection, user, project)
        for plan in plans:
            try:
                public = self._plan_public(connection, user, plan)
                # Completed historical work still carries its own original
                # material audience, even after plan replacement or closeout.
                works = self._rows(connection, user, WORKS, "plan_id", plan["id"])
                for work in works:
                    self._check_work_material(connection, user, work)
                visible.append(plan)
                public_plans.append(public)
                if head and plan["id"] == head["current_plan_id"]:
                    work_index = {w["key"]: w for w in works}
                    public_works = [self._work_public(connection, user, w, checked_plan=plan, work_index=work_index, head=head) for w in works]
            except (AccessError, NotFoundError, ConflictError):
                full = False
        full = full and len(visible) == len(plans)
        current = next((p for p in public_plans if head and p["id"] == head["current_plan_id"]), None)
        totals = {key: None for key in ("work_items", "completed", "in_progress", "pending", "cancelled")}
        if full:
            totals["work_items"] = len(public_works)
            for state in ("completed", "in_progress", "pending", "cancelled"):
                totals[state] = sum(w["state"] == state for w in public_works)
        domain = True
        try:
            self.records.policy.require(connection, user, project, "domain", full=True)
        except AccessError:
            domain = False
        alive = not head or head["state"] == "active"
        result = {
            "record_id": project["id"], "project_id": project["id"], "record_version": project["version"],
            "head": {k: head.get(k) for k in ("id", "project_id", "current_plan_id", "state", "version", "closeout_id", "review_source_id")} if head and current else None,
            "plan": current, "plans": public_plans, "work_items": public_works,
            "totals_visibility": "full" if full else "restricted", "totals": totals,
            "actions": {"create_plan": domain and alive, "publish": domain and alive},
        }
        if self.governance:
            result["governance"] = self.governance.summary(connection, user, project)
        return result

    def _public_summary(self, connection, user, project):
        return self._summary(connection, user, project)

    def summary(self, user, record_id):
        with self.store._read_snapshot() as connection:
            user = self._admit(connection, user)
            record = self._record(ReadProjection(connection), user, record_id)
            if record["object_key"] == "project":
                project = record
            elif record["object_key"] in {"project_plan", "project_change", "project_closeout", "project_review"}:
                project = self._record(ReadProjection(connection), user, record["values"]["project_id"])
            else:
                raise ValueError("请选择项目、项目计划、变更或结项记录。")
            return self._summary(connection, user, project)

    def _command_result(self, connection, user, command, *, replayed=True):
        connection = ReadProjection(connection)
        if command["action"] == "capacity":
            entry = self._raw(connection, user, CAPACITY_CHANGES, command["result_id"])
            if user.user_id != entry["member_id"] and user.role != "admin":
                raise AccessError("仅本人或管理员可以恢复成员容量命令。")
            return {"capacity": self._capacity(connection, user, entry["member_id"], entry["date_from"], entry["date_to"], entry["timezone"]),
                    "capacity_change": {k: entry[k] for k in ("id", "member_id", "timezone", "days", "reason", "recorded_at")},
                    "replayed": replayed}
        project = self._record(connection, user, command["project_id"])
        if command["action"] == "publish":
            plan = self._plan(connection, user, command["result_id"])
            result = {"plan": self._plan_public(connection, user, plan),
                      "record": self.records._present(self.records.policy.present(connection, user, project))}
        elif command["action"] == "work":
            event = self._raw(connection, user, WORK_EVENTS, command["result_id"])
            result = {"work_item": self._work_public(connection, user, event["work"])}
        else:
            raise ValueError("未知项目执行命令。")
        result.update(summary=self._summary(connection, user, project), replayed=replayed)
        return result

    def command_status(self, user, record_id, action, idempotency_key):
        if action not in {"create_plan", "publish", "capacity", "work"}:
            if self.governance:
                return self.governance.command_status(user, record_id, action, idempotency_key)
            raise ValueError("未知项目执行命令。")
        if not isinstance(idempotency_key, str) or not idempotency_key.strip() or len(idempotency_key) > 160:
            raise ValueError("命令标识须为1至160个字符。")
        with self.store._read_snapshot() as connection:
            user = self._admit(connection, user)
            record = self._record(ReadProjection(connection), user, record_id)
            project_id = record["id"] if record["object_key"] == "project" else record["values"].get("project_id")
            if not project_id:
                raise ValueError("命令核对须选择真实项目。")
            self._record(ReadProjection(connection), user, project_id)
            if action == "create_plan":
                identifier = stable_id(user.tenant_id, user.user_id, "record", self._creation_key(idempotency_key))
                try:
                    result = self._record(ReadProjection(connection), user, identifier)
                except NotFoundError:
                    return {"found": False}
                if result["object_key"] != "project_plan" or result["values"].get("project_id") != project_id:
                    raise ConflictError("原命令属于其他项目。")
                return {"found": True, "record": self.records._present(self.records.policy.present(ReadProjection(connection), user, result)), "replayed": True}
            identifier = stable_id(user.tenant_id, "project-execution-command", action, idempotency_key)
            rows = self._rows(connection, user, COMMANDS, "command_id", identifier)
            if not rows:
                return {"found": False}
            command = rows[0]
            if command["action"] != "capacity" and command["project_id"] != project_id:
                raise ConflictError("原命令属于其他项目。")
            return {"found": True, **self._command_result(connection, user, command)}


def install_project_execution_routes(app, store, principal, materials=None, service=None):
    service = service or ProjectExecutionService(store, materials)

    @app.post("/api/enterprise/project-execution/plans")
    def create_plan(body: CreatePlan, user=Depends(principal)):
        return service.create_plan(user, body)

    @app.post("/api/enterprise/project-execution/plans/{source_record_id}/publish")
    def publish(source_record_id: str, body: PublishPlan, user=Depends(principal)):
        return service.publish(user, source_record_id, body)

    @app.get("/api/enterprise/project-execution/summary")
    def summary(record_id: str, user=Depends(principal)):
        return service.summary(user, record_id)

    @app.get("/api/enterprise/project-execution/capacity")
    def capacity(member_id: str, date_from: str, date_to: str, timezone: str = "Asia/Shanghai", user=Depends(principal)):
        return service.capacity(user, member_id, date_from, date_to, timezone)

    @app.post("/api/enterprise/project-execution/capacity")
    def set_capacity(body: SetCapacity, user=Depends(principal)):
        return service.set_capacity(user, body)

    @app.post("/api/enterprise/project-execution/work-items/{work_id}/actions")
    def act(work_id: str, body: WorkAction, user=Depends(principal)):
        return service.act(user, work_id, body)

    @app.get("/api/enterprise/project-execution/command-status")
    def command_status(record_id: str, action: str, idempotency_key: str = Query(min_length=1, max_length=160), user=Depends(principal)):
        return service.command_status(user, record_id, action, idempotency_key)

    return service
