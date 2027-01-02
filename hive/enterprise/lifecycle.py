"""Member departure checks and explicit, audited transfer of shared business records.

Membership gates precede every participating service's row locks.  They do not
replace resource ACLs, and private ownership or personal authorisations are never
transferred by this module.
"""

from __future__ import annotations

import hashlib
import json
import time
from datetime import UTC, date, datetime

from fastapi import Depends
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from hive.enterprise.permissions import AccessPolicy
from hive.identity import membership_guard
from hive.store import AccessError, ConflictError, NotFoundError, Principal, utc_now

RECORDS = "enterprise_records"
HANDOVERS = "enterprise_member_handovers"
COLUMNS = "kind,id,tenant_id,owner_id,scope,task_id,data,version,created_at,updated_at"
METADATA = {"kind", "id", "tenant_id", "owner_id", "scope", "task_id", "version", "created_at", "updated_at"}
TERMINAL_PROCESSES = {"completed", "rejected", "cancelled"}
TERMINAL_TASKS = {"completed", "failed", "cancelled"}


class HandoverRecord(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    record_id: str = Field(min_length=1, max_length=100)
    version: int = Field(ge=1)

    @field_validator("record_id")
    @classmethod
    def identifier(cls, value):
        value = value.strip()
        if not value:
            raise ValueError("交接记录标识不能为空。")
        return value


class HandoverRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    source_user_id: str = Field(min_length=1, max_length=100)
    target_user_id: str = Field(min_length=1, max_length=100)
    records: list[HandoverRecord] = Field(min_length=1, max_length=200)
    reason: str = Field(min_length=1, max_length=2000)
    idempotency_key: str = Field(min_length=1, max_length=160)

    @field_validator("source_user_id", "target_user_id", "reason", "idempotency_key")
    @classmethod
    def nonblank(cls, value):
        value = value.strip()
        if not value:
            raise ValueError("成员、交接原因及幂等键不能为空。")
        return value

    @model_validator(mode="after")
    def distinct(self):
        if self.source_user_id == self.target_user_id:
            raise ValueError("交出人与接任人不能相同。")
        identifiers = [record.record_id for record in self.records]
        if len(identifiers) != len(set(identifiers)):
            raise ValueError("交接记录不能重复。")
        return self


class LifecycleService:
    def __init__(self, store):
        self.store = store
        self.policy = AccessPolicy(store)

    @staticmethod
    def _archived(record):
        return record.get("status") == "archived" or record.get("archived", False)

    @staticmethod
    def _future_assignee(process, identifier):
        nodes = {node["id"]: node for node in process.get("definition_snapshot", {}).get("nodes", [])}

        def targets(node):
            condition = node.get("condition") or {}
            return [node.get("next"), node.get("reject_next"),
                condition.get("true_next"), condition.get("false_next")]

        # The current instance, not its immutable snapshot, owns current assignees.
        # Only reachable successors can create a future responsibility.
        pending = targets(nodes.get(process.get("current_node"), {}))
        seen = set()
        while pending:
            node_id = pending.pop()
            if not node_id or node_id in seen:
                continue
            seen.add(node_id)
            node = nodes.get(node_id, {})
            if identifier in node.get("assignee_ids", []):
                return True
            pending.extend(targets(node))
        return False

    def _admin(self, connection, user):
        from hive.identity import active_principal

        return active_principal(self.store, connection, user, admin=True, lock=True)

    @staticmethod
    def _member(connection, tenant_id, identifier, *, lock=False):
        columns = "*" if lock else "id,tenant_id,name,email,role"
        row = connection.execute(
            f"SELECT {columns} FROM users WHERE id=? AND tenant_id=?", (identifier, tenant_id)
        ).fetchone()
        if row is None:
            raise NotFoundError("当前团队中未找到交出人或接任成员。")
        return row

    def _documents(self, connection, tenant_id):
        # A scan must not take implicit FOR UPDATE locks on all tenant documents.
        return [self.store._document(row) for row in connection.execute(
            f"SELECT {COLUMNS} FROM documents WHERE tenant_id=? ORDER BY kind,id", (tenant_id,)
        )]

    def _scan(self, connection, user, identifier):
        documents = self._documents(connection, user.tenant_id)
        records = {item["id"]: item for item in documents if item["kind"] == RECORDS}
        tasks = {item["id"]: item for item in documents if item["kind"] == "tasks"}
        groups = {}
        handoverable = []
        today = datetime.now(UTC).date()

        def add(code, label, item, resolution, *, parent=None):
            group = groups.setdefault(code, {"code": code, "label": label, "count": 0,
                "private_count": 0, "resolution": resolution, "items": []})
            group["count"] += 1
            visible = (parent or item).get("scope") == "team" and self.store._readable(parent or item, user)
            protected_record = parent or (item if item["kind"] == RECORDS else None)
            if visible and protected_record:
                try:
                    self.policy.require(connection, user, protected_record, "read", full=True)
                except AccessError:
                    visible = False
            if visible and item.get("task_id"):
                visible = self.store._parent_readable(connection, item, user)
            if not visible:
                group["private_count"] += 1
                return
            group["items"].append({"id": item["id"], "kind": item["kind"],
                "title": item.get("title") or item.get("name") or label, "version": item["version"]})

        for item in documents:
            kind, owned = item["kind"], item["owner_id"] == identifier
            if kind == "enterprise_assignments" and item.get("user_id") == identifier and item.get("active", True):
                try:
                    ongoing = not item.get("end_date") or date.fromisoformat(item["end_date"]) >= today
                except (TypeError, ValueError):
                    ongoing = True
                if ongoing:
                    add("assignments", "当前或未来任职", item, "请在组织管理中结束或停用任职，再为接任人新建任职；历史任职不改写。")
            elif kind == RECORDS and owned:
                if not self._archived(item) or item.get("active_process_id") or item.get("domain_locks"):
                    add("records", "未归档业务责任或业务占用", item,
                        "团队记录可显式交接；先处理活动流程。预算占用与验收登记须保留或按原业务规则核对，私有记录不能由管理员转交。")
                    if item["scope"] == "team" and not self._archived(item) and not item.get("active_process_id"):
                        try:
                            self.policy.require(connection, user, item, "domain", full=True)
                        except AccessError:
                            pass
                        else:
                            handoverable.append({"record_id": item["id"], "title": item.get("title", "业务记录"),
                                "object_key": item.get("object_key", ""), "version": item["version"]})
            elif kind == "enterprise_processes" and item.get("status") not in TERMINAL_PROCESSES:
                approvals = item.get("approvals", {})
                pending = set(item.get("assignee_ids", [])) - set(approvals.get(item.get("current_node"), []))
                future = self._future_assignee(item, identifier)
                if owned or identifier in pending or future:
                    add("processes", "未完成流程责任", item,
                        "请显式转交待办或处理流程；发起人退出前须完成流程，或核对外部操作后撤回并由接任人重新提交。",
                        parent=records.get(item.get("record_id")))
            elif kind == "tasks" and owned and item.get("status") not in TERMINAL_TASKS:
                add("tasks", "活动工蜂任务", item, "请完成或安全取消任务；不得在外部写入结果未核对时直接取消并重试。")
            elif kind == "operations" and (owned or tasks.get(item.get("task_id"), {}).get("owner_id") == identifier):
                if item.get("status") == "unknown" or (
                    item.get("status") == "started" and not item.get("replay_safe", False)
                ):
                    add("operations", "待核对外部操作", item, "先核对外部系统回执并登记操作结果，不得通过离职、交接或重放掩盖不确定写入。")
            elif kind == "grants" and owned and not item.get("revoked", False):
                expires = item.get("expires_at")
                if expires is None or not isinstance(expires, (int, float)) or not expires <= time.time():
                    add("grants", "有效长期授权", item, "请先为在用任务显式选择其他有效授权，再撤销原授权；交接不转移授权或复活已撤销授权。")
            elif kind == "providers" and owned and item.get("enabled", True):
                add("providers", "启用的模型连接", item, "请为在用任务配置接任连接并停用原连接；密钥不随业务责任交接。")
            elif kind == "goals" and owned and item.get("enabled", True):
                add("goals", "启用的长期目标", item, "请停用原长期目标，或由接任人在自己的授权范围内重新建立目标。")
        return list(groups.values()), handoverable

    def offboarding(self, user, member_id):
        with self.store._read_snapshot() as connection:
            user = self._admin(connection, user)
            member = self._member(connection, user.tenant_id, member_id)
            groups, handoverable = self._scan(connection, user, member_id)
        count = sum(group["count"] for group in groups)
        private_count = sum(group["private_count"] for group in groups)
        return {"member": {"user_id": member["id"], "name": member["name"], "email": member["email"], "role": member["role"]},
            "can_remove": count == 0 and member_id != user.user_id,
            "blocker_count": count, "private_blocker_count": private_count,
            "blockers": groups, "handoverable_records": handoverable, "checked_at": utc_now()}

    def assert_removable(self, connection, user, member_id):
        """Called inside Auth's exclusive membership transaction, never from a stale preview."""
        groups, _ = self._scan(connection, user, member_id)
        count = sum(group["count"] for group in groups)
        if count:
            # No private identifiers, titles, amounts or document counts by object leak here.
            raise ConflictError(f"该成员仍有{count}项未交接或待核对责任，请先查看离职核查并完成处理，不能直接删除。")

    def handover(self, user, request):
        body = request if isinstance(request, HandoverRequest) else HandoverRequest.model_validate(request)
        payload = body.model_dump()
        payload["records"] = sorted(payload["records"], key=lambda item: item["record_id"])
        fingerprint = hashlib.sha256(json.dumps(payload, ensure_ascii=False, sort_keys=True).encode()).hexdigest()
        handover_id = hashlib.sha256(self.store._json([
            user.tenant_id, "member-handover", body.idempotency_key
        ]).encode()).hexdigest()
        with self.store._transaction() as connection:
            membership_guard(self.store, connection, user.tenant_id, exclusive=True)
            user = self._admin(connection, user)
            row = connection.execute(
                f"SELECT {COLUMNS} FROM documents WHERE kind=? AND id=? AND tenant_id=?",
                (HANDOVERS, handover_id, user.tenant_id),
            ).fetchone()
            if row:
                previous = self.store._document(row)
                if previous["fingerprint"] != fingerprint:
                    raise ConflictError("幂等键已用于其他成员交接请求。")
                return {**previous["result"], "replayed": True}
            for identifier in sorted({body.source_user_id, body.target_user_id}):
                self._member(connection, user.tenant_id, identifier, lock=True)
            records = []
            for entry in sorted(body.records, key=lambda item: item.record_id):
                record = self.store._get(connection, RECORDS, entry.record_id, user, write=True)
                if record["scope"] != "team":
                    raise AccessError("私有业务记录不能通过管理员交接转移。")
                self.policy.require(connection, user, record, "domain", full=True)
                successor = Principal(body.target_user_id, user.tenant_id, "", "")
                self.policy.require(connection, successor, {**record, "owner_id": body.target_user_id}, "read", full=True)
                if record["owner_id"] != body.source_user_id:
                    raise ConflictError("所选业务记录不属于交出人。")
                if record["version"] != entry.version:
                    raise ConflictError("业务记录版本已变化，请刷新后交接。")
                if self._archived(record) or record.get("active_process_id"):
                    raise ConflictError("请先处理活动流程，已归档记录不能交接。")
                records.append(record)
            result = {"handover_id": handover_id, "source_user_id": body.source_user_id,
                "target_user_id": body.target_user_id, "records": [], "replayed": False}
            for record in records:
                fields = {key: value for key, value in record.items() if key not in METADATA}
                fields.setdefault("original_owner_id", record["owner_id"])
                fields.update(ownership_handover_id=handover_id, ownership_changed_at=utc_now())
                stamp = utc_now()
                saved = connection.execute(
                    "UPDATE documents SET owner_id=?,data=?,version=version+1,updated_at=? "
                    "WHERE kind=? AND id=? AND tenant_id=? AND owner_id=? AND scope='team' AND version=? RETURNING version",
                    (body.target_user_id, self.store._json(fields), stamp, RECORDS, record["id"], user.tenant_id,
                     body.source_user_id, record["version"]),
                ).fetchone()
                if saved is None:
                    raise ConflictError("业务记录版本或所有权已变化，请刷新后交接。")
                updated = {**record, **fields, "owner_id": body.target_user_id,
                    "version": saved["version"], "updated_at": stamp}
                self.store._changed(connection, user, updated, "updated")
                # Import at the action boundary: records imports this module's gate.
                from hive.enterprise.records import RecordService

                RecordService(self.store)._revision(connection, user, updated, "ownership_handover")
                result["records"].append({"record_id": record["id"], "version": updated["version"]})
            self.store._create(connection, HANDOVERS, {"fingerprint": fingerprint, "result": result,
                "source_user_id": body.source_user_id, "target_user_id": body.target_user_id,
                "actor_id": user.user_id, "reason": body.reason}, user, "team", None, handover_id)
            self.store._event(connection, user, None, "enterprise.member.handover", {
                "handover_id": handover_id, "source_user_id": body.source_user_id,
                "target_user_id": body.target_user_id, "records": result["records"], "reason": body.reason,
            }, scope="team", source_kind=HANDOVERS, source_id=handover_id)
            return result


def install_lifecycle_routes(app, store, principal):
    service = LifecycleService(store)

    @app.get("/api/enterprise/members/{user_id}/offboarding")
    def offboarding(user_id: str, user=Depends(principal)):
        return service.offboarding(user, user_id)

    @app.post("/api/enterprise/member-handovers")
    def handover(body: HandoverRequest, user=Depends(principal)):
        return service.handover(user, body)

    return service
