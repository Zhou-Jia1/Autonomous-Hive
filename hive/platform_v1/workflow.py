"""Durable human workflows. Every state transition uses the caller's DB transaction.

AI work is an explicit persistent dispatch intent. A runtime adapter may dispatch
that intent after commit; only a correlated observed runtime result resumes it.
"""
from __future__ import annotations

import hashlib
import json
import uuid
from contextlib import nullcontext
from dataclasses import asdict
from datetime import UTC, datetime, timedelta

from . import catalog
from .contracts import PlatformError, require_version
from .notifications import NotificationService
from .workflow_models import expression, validate_definition
from .validation import expression_values


def now():
    return datetime.now(UTC).isoformat().replace("+00:00", "Z")


def fingerprint(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True, default=str, separators=(",", ":")).encode()).hexdigest()


class WorkflowService:
    def __init__(self, repo, authorization, records, identity=None, ai_adapter=None, *, clock=None):
        self.repo, self.authorization, self.records = repo, authorization, records
        self.identity = identity or getattr(authorization, "identity", None)
        self.ai_adapter = ai_adapter
        self.notifications = NotificationService(repo, authorization, records)
        self.clock = clock or now

    def _get(self, c, ctx, collection, id_, *, missing_ok=False, lock=True):
        return self.repo.get(c, "workflow_" + collection, ctx.tenant_id, id_, lock=lock, missing_ok=missing_ok)

    def _scan(self, c, ctx, collection):
        # A display limit cannot be used to decide whether all approvals have arrived.
        return self.repo.scan(c, "workflow_" + collection, ctx.tenant_id)

    def _definitions(self, c, ctx):
        return list(self._scan(c, ctx, "definitions"))

    def _save(self, c, ctx, collection, item):
        saved = self.repo.replace(c, "workflow_" + collection, ctx.tenant_id, item["id"], item, expected_version=item["data_version"])
        item.update(saved)
        return item

    def _insert(self, c, ctx, collection, item, *, id_=None):
        return self.repo.insert(c, "workflow_" + collection, ctx.tenant_id, item, document_id=id_,
                                owner_id=ctx.user_id, company_id=item.get("company_id", ctx.company_id), dept_id=item.get("dept_id", ctx.dept_id))

    def _require(self, c, ctx, permission, record=None):
        return self.authorization.require(ctx, permission, record, c=c)

    def _event(self, c, ctx, topic, item, payload=None):
        return self.repo.append_event(c, ctx.tenant_id, ctx.user_id, topic, item["id"], payload or {},
            company_id=item.get("company_id", ctx.company_id), dept_id=item.get("dept_id", ctx.dept_id),
            source_version=item.get("data_version"))

    def _record(self, c, ctx, instance, *, internal=False):
        return self.records.get_in_transaction(c, ctx, instance["entity"], instance["record_id"], workflow_internal=internal)

    def _log(self, instance, kind, ctx, **detail):
        instance["history"].append({"at": self.clock(), "type": kind, "actor": ctx.user_id, **detail})

    def _def(self, c, ctx, instance):
        # Published node/edge content is immutable; publication only deprecates old revisions.
        return self._get(c, ctx, "definitions", f"{instance['key']}:{instance['version']}", lock=False)

    def definitions(self, ctx):
        with self.repo.read() as c:
            self._require(c, ctx, "core.workflow:read")
            return self._definitions(c, ctx)

    def save_definition(self, ctx, key, body, *, expected_version=None, c=None):
        if not key or len(key) > 100 or any(x in key for x in (":", "/", "\\")):
            raise PlatformError(422, "WORKFLOW_INVALID", "流程标识无效")
        with nullcontext(c) if c is not None else self.repo.transaction() as c:
            self._require(c, ctx, "lc.workflow:update")
            self.repo.lock(c, ctx.tenant_id, "workflow-definition:" + key)
            draft = self._get(c, ctx, "definitions", key + ":draft", missing_ok=True)
            if draft and (type(expected_version) is not int or draft["data_version"] != expected_version):
                raise PlatformError(409, "VERSION_CONFLICT", "流程草稿已变化，请刷新")
            data = {k: body[k] for k in ("name", "entity", "nodes", "edges", "changelog") if k in body}
            data.update(key=key, version=0, status="draft", updated_by=ctx.user_id)
            if draft:
                draft.update(data)
                result = self._save(c, ctx, "definitions", draft)
            else:
                result = self._insert(c, ctx, "definitions", data, id_=key + ":draft")
            self._event(c, ctx, "platform.workflow.draft_saved", result, {"key": key})
            return {**result, "validation": validate_definition(result, self._definitions(c, ctx))}

    def validate(self, ctx, key, body):
        with self.repo.read() as c:
            self._require(c, ctx, "lc.workflow:update")
            return validate_definition({**body, "key": key}, self._definitions(c, ctx))

    def _publish(self, c, ctx, key, source, changelog):
        known = self._definitions(c, ctx)
        validation = validate_definition(source, known)
        if validation["errors"]:
            raise PlatformError(422, "WORKFLOW_INVALID", "流程校验未通过", details=validation)
        version = max([d.get("version", 0) for d in known if d["key"] == key] + [0]) + 1
        for old in known:
            if old["key"] == key and old["status"] == "published":
                old["status"] = "deprecated"
                self._save(c, ctx, "definitions", old)
        data = {k: source[k] for k in ("name", "entity", "nodes", "edges") if k in source}
        data.update(key=key, version=version, status="published", updated_by=ctx.user_id,
                    published_at=self.clock(), changelog=changelog)
        result = self._insert(c, ctx, "definitions", data, id_=f"{key}:{version}")
        self._event(c, ctx, "platform.workflow.published", result, {"key": key, "version": version})
        return result

    def publish(self, ctx, key, changelog="", *, expected_version=None, c=None):
        with nullcontext(c) if c is not None else self.repo.transaction() as c:
            self._require(c, ctx, "lc.workflow:publish")
            self.repo.lock(c, ctx.tenant_id, "workflow-definition:" + key)
            draft = self._get(c, ctx, "definitions", key + ":draft")
            if expected_version is not None and require_version(expected_version) != draft["data_version"]:
                raise PlatformError(409, "VERSION_CONFLICT", "流程草稿已变化，请重新核对后发布。")
            return self._publish(c, ctx, key, draft, changelog)

    def rollback(self, ctx, key, version, *, c=None):
        with nullcontext(c) if c is not None else self.repo.transaction() as c:
            self._require(c, ctx, "lc.workflow:publish")
            self.repo.lock(c, ctx.tenant_id, "workflow-definition:" + key)
            source = self._get(c, ctx, "definitions", f"{key}:{version}")
            return self._publish(c, ctx, key, source, f"回滚至 v{version}")

    def _latest(self, c, ctx, key, *, entity=None):
        # Many registry actions share a workflow key. Prefer an explicitly
        # published, entity-scoped definition, never a draft or another entity.
        scoped = f"{key}.{entity}" if entity else None
        versions = [d for d in self._scan(c, ctx, "definitions")
                    if d["key"] in (key, scoped) and d["status"] == "published"]
        if not versions:
            raise PlatformError(409, "WORKFLOW_NOT_PUBLISHED", f"流程{key}尚未发布")
        return max(versions, key=lambda d: (d["key"] == scoped, d["version"]))

    def start(self, ctx, key, entity, record_id, *, idempotency_key=None):
        with self.repo.transaction() as c:
            record = self.records.get_in_transaction(c, ctx, entity, record_id)
            self._require(c, ctx, entity + ":submit", record)
            return self.start_in_transaction(c, ctx, key, entity, record, idempotency_key=idempotency_key)

    def start_in_transaction(self, c, ctx, key, entity, record, *, idempotency_key=None):
        self._require(c, ctx, entity + ":submit", record)
        self.repo.lock(c, ctx.tenant_id, "workflow-record:" + entity + ":" + record["id"])
        identity = fingerprint({"entity": entity, "record": record["id"], "key": key})
        request_id = fingerprint({"actor": ctx.user_id, "key": idempotency_key}) if idempotency_key else None
        if request_id:
            recovered = self._get(c, ctx, "requests", request_id, missing_ok=True)
            if recovered:
                if recovered["fingerprint"] != identity:
                    raise PlatformError(409, "IDEMPOTENCY_CONFLICT", "同一请求标识不能用于不同流程")
                return self._get(c, ctx, "instances", recovered["instance_id"])
        if any(i["entity"] == entity and i["record_id"] == record["id"] and i["state"] == "running" and not i.get("parent") for i in self._scan(c, ctx, "instances")):
            raise PlatformError(409, "WORKFLOW_ALREADY_RUNNING", "该单据已有进行中的流程")
        definition = self._latest(c, ctx, key, entity=entity)
        if definition.get("entity") and definition["entity"] != entity:
            raise PlatformError(422, "WORKFLOW_ENTITY_MISMATCH", "流程与业务对象不匹配")
        # Freeze the full dependency closure at start, including child revisions.
        pins = {}
        def pin(d):
            if d["key"] in pins: return
            pins[d["key"]] = d["version"]
            for node in d["nodes"]:
                if node["type"] == "subprocess": pin(self._latest(c, ctx, node["subprocess"]))
        pin(definition)
        instance = self._new_instance(c, ctx, definition, entity, record, pins)
        self.records.bind_workflow(c, ctx, entity, record["id"], instance["id"],
                                   expected_version=record["data_version"])
        if request_id:
            self._insert(c, ctx, "requests", {"fingerprint": identity, "instance_id": instance["id"]}, id_=request_id)
        self._event(c, ctx, "platform.workflow.started", instance, {"entity": entity, "record_id": record["id"], "key": definition["key"], "version": definition["version"]})
        self._run(c, ctx, instance, next(n["id"] for n in definition["nodes"] if n["type"] == "start"))
        self._save_progress(c, ctx, instance)
        return instance

    def _new_instance(self, c, ctx, definition, entity, record, pins, parent=None, *, origin=None):
        # Starting a subprocess during approval must preserve the original
        # applicant for separation of duties and manager resolution.
        context = origin["context"] if origin else asdict(ctx)
        instance = self._insert(c, ctx, "instances", {"key": definition["key"], "version": definition["version"],
            "name": definition["name"], "entity": entity, "record_id": record["id"], "record_code": record.get("code", record["id"]),
            "company_id": record.get("company_id", ctx.company_id), "dept_id": record.get("dept_id", ctx.dept_id),
            "state": "running", "active": [], "joins": {}, "vars": {}, "tokens": {}, "generation": 0,
            "started_by": context["user_id"], "started_at": self.clock(), "context": context, "parent": parent,
            "definition_pins": pins, "history": [], "blocked": None})
        self._log(instance, "start", ctx, evidence=fingerprint(record))
        return instance

    def _resolve(self, c, ctx, spec, instance, record, *, action="approve"):
        if hasattr(self.authorization, "resolve_assignees"):
            return self.authorization.resolve_assignees(c, ctx, spec, instance, record)
        from hive.store import Principal
        from .identity import IdentityService, active_period
        identity = self.identity or IdentityService(self.repo)
        assignments = [a for a in self.repo.list(c, "org_assignments", ctx.tenant_id) if active_period(a)]
        positions = {p["id"]: p for p in self.repo.list(c, "org_positions", ctx.tenant_id) if p.get("active", True)}
        kind, value = spec.get("kind"), spec.get("value")
        users = []
        if kind in {"user", "initiator", "field"}:
            ids = value if kind == "user" else instance["started_by"] if kind == "initiator" else record.get(value)
            users = ids if isinstance(ids, list) else [ids]
        elif kind == "position":
            users = [a["user_id"] for a in assignments if a["position_id"] == value]
        elif kind == "dept_head":
            dept = self.repo.get(c, "org_departments", ctx.tenant_id, instance["context"].get("dept_id"), missing_ok=True)
            users = [dept.get("head_user_id")] if dept else []
        elif kind == "manager":
            position = positions.get(instance["context"].get("position_id"), {})
            for _ in range(min(10, max(1, int(spec.get("levels", 1))))): position = positions.get(position.get("reports_to"), {})
            users = [a["user_id"] for a in assignments if a["position_id"] == position.get("id")]
        elif kind == "role":
            users = [a["user_id"] for a in assignments if value in positions.get(a["position_id"], {}).get("roles", [])]
            users += [b["user_id"] for b in self.repo.list(c, "iam_bindings", ctx.tenant_id)
                      if b.get("role_id") == value and active_period(b)]
        result = []
        for user_id in dict.fromkeys(u for u in users if isinstance(u, str) and u):
            for assignment in assignments:
                if assignment["user_id"] != user_id or assignment.get("company_id") != instance.get("company_id"): continue
                try:
                    current = identity.resolve(Principal(user_id, ctx.tenant_id, "", ""), assignment["id"], c=c)
                    permission = instance["entity"] + ":" + action
                    self.authorization.require(current, permission, record, c=c)
                    result.append(user_id)
                    break
                except PlatformError:
                    continue
        return result

    def _notify(self, c, ctx, user_id, kind, instance, dedupe):
        identifier = fingerprint({"user": user_id, "dedupe": dedupe})
        self.notifications.deliver(c, ctx, user_id, kind, instance, identifier)

    def _blocked(self, instance, ctx, code, node_id, message):
        if node_id not in instance["active"]: instance["active"].append(node_id)
        instance["blocked"] = {"code": code, "node_id": node_id, "message": message}
        self._log(instance, "error", ctx, node=node_id, detail=message)

    def _run(self, c, ctx, instance, node_id, token=None, *, steps=0):
        if steps > 500: raise PlatformError(409, "WORKFLOW_STEP_LIMIT", "流程执行步数超限")
        if instance["state"] != "running": return
        definition = self._def(c, ctx, instance)
        node = next(n for n in definition["nodes"] if n["id"] == node_id)
        edges = [e for e in definition["edges"] if e["from"] == node_id]
        record = self._record(c, ctx, instance, internal=True)
        kind = node["type"]
        self._log(instance, "enter", ctx, node=node_id, detail=node.get("name"))
        def advance(selected=edges, next_token=token):
            for edge in selected: self._run(c, ctx, instance, edge["to"], next_token, steps=steps + 1)
        if kind == "start": return advance()
        if kind == "condition":
            fields = self.records._definition(record["entity"])["fields"]
            scope = {**expression_values(fields, record), "ai": instance["vars"].get("ai", {}),
                     "initiator": {"id": instance["started_by"]}}
            chosen = next((e for e in edges if not e.get("isDefault") and expression(e["condition"], scope)), None)
            chosen = chosen or next(e for e in edges if e.get("isDefault"))
            self._log(instance, "route", ctx, node=node_id, detail=chosen["id"])
            return advance([chosen])
        if kind == "parallel":
            fork_id = uuid.uuid4().hex
            instance["tokens"][fork_id] = {"expected": len(edges), "arrivals": [], "parent": token, "generation": instance["generation"]}
            for edge in edges: advance([edge], {"fork_id": fork_id, "branch": edge["id"]})
            return
        if kind == "join":
            if not token or token["fork_id"] not in instance["tokens"]:
                raise PlatformError(409, "WORKFLOW_JOIN_TOKEN", "汇聚节点没有对应并行令牌")
            fork = instance["tokens"][token["fork_id"]]
            if fork["generation"] != instance["generation"]: return
            if fork.get("join") and fork["join"] != node_id: raise PlatformError(409, "WORKFLOW_JOIN_TOKEN", "并行令牌跨汇聚节点")
            fork["join"] = node_id
            if token["branch"] not in fork["arrivals"]: fork["arrivals"].append(token["branch"])
            instance["joins"][node_id] = len(fork["arrivals"])
            if len(fork["arrivals"]) < fork["expected"]:
                if node_id not in instance["active"]: instance["active"].append(node_id)
                return
            if fork.get("completed"): return
            fork["completed"] = True
            instance["active"] = [x for x in instance["active"] if x != node_id]
            self._log(instance, "join", ctx, node=node_id, detail="全部分支已完成")
            return advance(next_token=fork.get("parent"))
        if kind == "notify":
            for user in self._resolve(c, ctx, node.get("assignee", {}), instance, record, action="read"):
                self._notify(c, ctx, user, "workflow_cc", instance, f"cc:{instance['id']}:{node_id}:{instance['generation']}")
            return advance()
        if kind == "approval": return self._open(c, ctx, instance, node, record, token)
        if kind == "ai":
            dispatch = self._insert(c, ctx, "ai_dispatches", {"instance_id": instance["id"], "node_id": node_id,
                "generation": instance["generation"], "token": token, "goal": node.get("goal", ""),
                "state": "pending" if self.ai_adapter else "blocked", "runtime_task_id": None,
                "idempotency_key": f"workflow:{instance['id']}:{node_id}:{instance['generation']}", "context": instance["context"],
                "record_fingerprint": fingerprint(record), "reason": None if self.ai_adapter else "AI_RUNTIME_UNAVAILABLE"})
            self._blocked(instance, ctx, "AI_WAITING" if self.ai_adapter else "AI_RUNTIME_UNAVAILABLE", node_id, "等待受权AI任务运行结果" if self.ai_adapter else "AI执行适配器未配置，流程等待处理")
            self._event(c, ctx, "platform.workflow.ai_dispatch_requested", dispatch, {"instance_id": instance["id"], "node_id": node_id})
            return
        if kind == "subprocess":
            instance["active"].append(node_id)
            child_def = self._get(c, ctx, "definitions", f"{node['subprocess']}:{instance['definition_pins'][node['subprocess']]}")
            child = self._new_instance(c, ctx, child_def, instance["entity"], record, instance["definition_pins"],
                {"instance_id": instance["id"], "node_id": node_id, "token": token, "generation": instance["generation"]}, origin=instance)
            self._save(c, ctx, "instances", instance)
            self._run(c, ctx, child, next(n["id"] for n in child_def["nodes"] if n["type"] == "start"), steps=steps + 1)
            self._save_progress(c, ctx, child)
            # A synchronous child can have updated the parent's current state.
            instance.update(self._get(c, ctx, "instances", instance["id"]))
            return
        if kind == "end": return self._finish(c, ctx, instance, node.get("outcome", "approved"))

    def _activation(self, node):
        opened = self.clock()
        due = None
        if node.get("timeoutHours"):
            start = datetime.fromisoformat(opened.replace("Z", "+00:00"))
            due = (start + timedelta(hours=node["timeoutHours"])).isoformat()
        return {"state": "open", "opened_at": opened, "due_at": due}

    def _open(self, c, ctx, instance, node, record, token):
        users = list(dict.fromkeys(u for u in self._resolve(c, ctx, node["assignee"], instance, record) if u != instance["started_by"]))
        if not users and node.get("escalateTo"):
            users = list(dict.fromkeys(u for u in self._resolve(c, ctx, node["escalateTo"], instance, record) if u != instance["started_by"]))
        if not users:
            return self._blocked(instance, ctx, "NO_ELIGIBLE_APPROVER", node["id"], "当前没有满足权限与职责分离要求的审批人")
        instance["blocked"] = None
        instance["active"].append(node["id"])
        for order, user in enumerate(users):
            delegated_from = None
            if hasattr(self.authorization, "delegate"):
                delegation = self.authorization.delegate(c, ctx, user, instance["entity"], instance["company_id"])
                if delegation:
                    delegated_from, user = user, delegation["to"]
            if user == instance["started_by"]:
                raise PlatformError(403, "SOD_VIOLATION", "委托不能让发起人审批自己的申请")
            waiting = node.get("mode") == "sequential" and order > 0
            activation = {"state": "waiting", "opened_at": None, "due_at": None} if waiting else self._activation(node)
            task = self._insert(c, ctx, "tasks", {"instance_id": instance["id"], "node_id": node["id"], "node_name": node["name"],
                "entity": instance["entity"], "record_id": instance["record_id"], "record_code": instance["record_code"],
                "company_id": instance["company_id"], "dept_id": instance.get("dept_id"), "assignee_id": user,
                "on_behalf_of": delegated_from, **activation,
                "reminders": 0, "order": order, "generation": instance["generation"], "token": token, "escalated": False})
            if task["state"] == "open": self._notify(c, ctx, user, "approval", instance, "task:" + task["id"])
        self._log(instance, "task", ctx, node=node["id"], detail=f"生成{len(users)}个人工审批任务")

    def _cancel_tasks(self, c, ctx, instance):
        for task in self._scan(c, ctx, "tasks"):
            if task["instance_id"] == instance["id"] and task["state"] in {"open", "waiting"}:
                task["state"] = "cancelled"
                self._save(c, ctx, "tasks", task)

    def _save_progress(self, c, ctx, instance):
        # Terminal instances are already persisted by _finish. Do not create
        # an extra revision after their completion event has been recorded.
        if instance["state"] == "running":
            self._save(c, ctx, "instances", instance)

    def _finish(self, c, ctx, instance, outcome):
        self._cancel_tasks(c, ctx, instance)
        if outcome == "rejected":
            self._cancel_dependents(c, ctx, instance, "父流程驳回")
        instance.update(state=outcome, ended_at=self.clock(), active=[], blocked=None)
        self._log(instance, "end", ctx, detail=outcome)
        # Persist a terminal child before rejection cascades to its parent.
        # Record write, revision and outbox still commit or roll back as one.
        self._save(c, ctx, "instances", instance)
        if instance.get("parent"):
            parent_ref = instance["parent"]
            parent = self._get(c, ctx, "instances", parent_ref["instance_id"])
            if parent["state"] != "running" or parent["generation"] != parent_ref["generation"]: return
            parent["active"] = [n for n in parent["active"] if n != parent_ref["node_id"]]
            if outcome == "rejected": self._finish(c, ctx, parent, outcome)
            else:
                for edge in self._def(c, ctx, parent)["edges"]:
                    if edge["from"] == parent_ref["node_id"]: self._run(c, ctx, parent, edge["to"], parent_ref.get("token"))
            self._save_progress(c, ctx, parent)
        else:
            record = self._record(c, ctx, instance, internal=True)
            self.records.complete_workflow(c, ctx, instance["entity"], instance["record_id"], outcome, instance["id"], expected_version=record["data_version"])
        self._event(c, ctx, "platform.workflow.completed", instance, {"outcome": outcome, "entity": instance["entity"], "record_id": instance["record_id"]})

    def decide(self, ctx, task_id, decision, comment="", *, expected_version=None, record_version=None,
               delegation_id=None, idempotency_key=None):
        if not isinstance(idempotency_key, str) or not idempotency_key.strip() or len(idempotency_key) > 200:
            raise PlatformError(422, "IDEMPOTENCY_REQUIRED", "审批须提供有效幂等键。")
        if not isinstance(comment, str) or len(comment) > 4000:
            raise PlatformError(422, "VALIDATION_FAILED", "审批意见须为最多4000字文本。")
        if not isinstance(decision, str) or decision not in {"approve", "reject"}: raise PlatformError(422, "VALIDATION_FAILED", "审批决定无效")
        if decision == "reject" and not comment.strip(): raise PlatformError(422, "REASON_REQUIRED", "驳回必须填写原因")
        with self.repo.transaction() as c:
            task, instance = self._locked_task(c, ctx, task_id)
            # Lock the document as well as the workflow and task. The browser
            # displays the domain record revision independently of the task CAS.
            record = self.records.get_in_transaction(c, ctx, instance["entity"], instance["record_id"],
                                                     workflow_internal=True, lock=True)
            permission = self._require(c, ctx, instance["entity"] + ":approve", record)
            if task["assignee_id"] != ctx.user_id: raise PlatformError(403, "FORBIDDEN", "只有当前处理人可以审批")
            if ctx.user_id == instance["started_by"]: raise PlatformError(403, "SOD_VIOLATION", "发起人不能审批自己的申请")
            if expected_version is not None:
                require_version(expected_version)
            body = {"decision": decision, "comment": comment}
            if record_version is not None:
                body["record_version"] = require_version(record_version)
            # This optional hint is a precondition, never authority to impersonate.
            # Recheck the live scope even on a retry of a previous decision.
            if delegation_id is not None or task.get("delegation_id"):
                sources = (permission or {}).get("sources", ())
                if (not delegation_id or delegation_id != task.get("delegation_id")
                        or not any(s.get("kind") == "delegation" and s.get("ref") == delegation_id
                                   and s.get("on_behalf_of") == task.get("on_behalf_of") for s in sources)):
                    raise PlatformError(409, "DELEGATION_CHANGED", "任务委托已变化，请刷新待办。")
                body["delegation_id"] = delegation_id
            body_fp = fingerprint({**body, "version": expected_version, "context": asdict(ctx)})
            key_hash = fingerprint({"actor": ctx.user_id, "key": idempotency_key})
            # Legacy rows stored a plain key and a decision-only digest. New rows
            # bind both the reviewed revision and the active assignment to retries.
            legacy = task.get("decision_key") == idempotency_key
            if legacy or task.get("decision_key_hash") == key_hash:
                if task.get("decision_fingerprint") != (fingerprint(body) if legacy else body_fp):
                    raise PlatformError(409, "IDEMPOTENCY_CONFLICT", "请求标识已用于另一决定或任职。")
                return {"task": self._public_task(task), "instance": instance}
            # A replay of the same acknowledged decision is valid after its
            # own transition advanced the record. A new command must match both.
            if record_version is not None and record["data_version"] != record_version:
                raise PlatformError(409, "VERSION_CONFLICT", "单据内容已改变，请重新查看后审批。")
            if expected_version is not None and task["data_version"] != expected_version:
                raise PlatformError(409, "VERSION_CONFLICT", "审批任务版本已变化")
            if task["state"] != "open" or instance["state"] != "running" or task["generation"] != instance["generation"]:
                raise PlatformError(409, "TASK_CLOSED", "任务已处理或不在当前流程轮次")
            node = next(n for n in self._def(c, ctx, instance)["nodes"] if n["id"] == task["node_id"])
            task.update(state="approved" if decision == "approve" else "rejected", decided_at=self.clock(), comment=comment,
                        decision_key_hash=key_hash, decision_fingerprint=body_fp)
            self._save(c, ctx, "tasks", task)
            self._log(instance, decision, ctx, node=node["id"], detail=comment, evidence=fingerprint(record), on_behalf_of=task.get("on_behalf_of"))
            siblings = [t for t in self._scan(c, ctx, "tasks") if t["instance_id"] == instance["id"] and t["node_id"] == node["id"]
                        and t["generation"] == instance["generation"] and t["state"] in {"open", "waiting"}]
            if decision == "reject":
                if node.get("rejectTo"):
                    self._cancel_tasks(c, ctx, instance)
                    # Restart the explicit rework target. No old fork/task may finish it.
                    self._cancel_dependents(c, ctx, instance, "父流程退回")
                    instance.update(active=[], joins={}, tokens={}, generation=instance["generation"] + 1, blocked=None)
                    self._run(c, ctx, instance, node["rejectTo"])
                else: self._finish(c, ctx, instance, "rejected")
            else:
                advance = True
                if node.get("mode") == "sequential" and siblings:
                    next_task = min(siblings, key=lambda t: t["order"])
                    # Persisted creation metadata must remain immutable.
                    next_task.update(self._activation(node))
                    self._save(c, ctx, "tasks", next_task)
                    self._notify(c, ctx, next_task["assignee_id"], "approval", instance, "task:" + next_task["id"])
                    advance = False
                elif node.get("mode") == "all" and siblings: advance = False
                else:
                    for sibling in siblings:
                        sibling["state"] = "cancelled"
                        self._save(c, ctx, "tasks", sibling)
                if advance:
                    instance["active"] = [n for n in instance["active"] if n != node["id"]]
                    for edge in self._def(c, ctx, instance)["edges"]:
                        if edge["from"] == node["id"]: self._run(c, ctx, instance, edge["to"], task.get("token"))
            self._save_progress(c, ctx, instance)
            self._event(c, ctx, "platform.workflow.task_decided", task, {"decision": decision, "instance_id": instance["id"], "record_fingerprint": fingerprint(record)})
            return {"task": self._public_task(task), "instance": instance}

    def _reassign(self, c, ctx, task, instance, to, reason):
        record = self._record(c, ctx, instance, internal=True)
        if to == instance["started_by"]: raise PlatformError(403, "SOD_VIOLATION", "不能转交给发起人")
        if to not in self._resolve(c, ctx, {"kind": "user", "value": to}, instance, record):
            raise PlatformError(422, "ASSIGNEE_INELIGIBLE", "接收人没有当前有效任职或审批权限")
        if any(t["instance_id"] == instance["id"] and t["node_id"] == task["node_id"] and t["assignee_id"] == to and t["generation"] == instance["generation"] and t["state"] in {"open", "waiting", "approved"} for t in self._scan(c, ctx, "tasks")):
            raise PlatformError(409, "DUPLICATE_APPROVER", "该人员已参与当前节点审批")
        task.update(state="reassigned", decided_at=self.clock(), comment=reason)
        self._save(c, ctx, "tasks", task)
        # Preserve the business scope and deadline, never the old storage identity.
        data = {key: task.get(key) for key in (
            "instance_id", "node_id", "node_name", "entity", "record_id", "record_code",
            "company_id", "dept_id", "due_at", "order", "generation", "token", "escalated")}
        data.update(assignee_id=to, on_behalf_of=None, state="open", opened_at=self.clock(),
                    reassigned_from=task["id"], reminders=0)
        copy = self._insert(c, ctx, "tasks", data)
        self._log(instance, "reassign", ctx, node=task["node_id"], detail=f"{to}：{reason}")
        self._notify(c, ctx, to, "approval", instance, "task:" + copy["id"])
        return copy

    def _locked_task(self, c, ctx, task_id):
        # Serialize competing siblings before taking a lock on either task.
        # Otherwise two approvers may each hold the row the winner must cancel.
        ref = self._get(c, ctx, "tasks", task_id, lock=False)
        self.repo.lock(c, ctx.tenant_id, "workflow-record:" + ref["entity"] + ":" + ref["record_id"])
        instance = self._get(c, ctx, "instances", ref["instance_id"])
        return self._get(c, ctx, "tasks", task_id), instance

    def require_transfer_access(self, c, ctx, task_id):
        task, instance = self._locked_task(c, ctx, task_id)
        record = self._record(c, ctx, instance, internal=True)
        self._require(c, ctx, instance["entity"] + ":approve", record)
        if ctx.user_id != task["assignee_id"]:
            self._require(c, ctx, "core.workflow:update")
        return task, instance

    def reassign(self, ctx, task_id, to, reason, *, expected_version=None, c=None):
        if not isinstance(reason, str) or not reason.strip() or len(reason) > 4000:
            raise PlatformError(422, "REASON_REQUIRED", "请输入最多4000字的转交原因。")
        if not isinstance(to, str) or not to.strip():
            raise PlatformError(422, "ASSIGNEE_INELIGIBLE", "请选择接收人。")
        with nullcontext(c) if c is not None else self.repo.transaction() as c:
            task, instance = self.require_transfer_access(c, ctx, task_id)
            if task["state"] != "open" or instance["state"] != "running" or task["generation"] != instance["generation"]:
                raise PlatformError(409, "TASK_CLOSED", "任务不可转交")
            if expected_version is not None and require_version(expected_version) != task["data_version"]:
                raise PlatformError(409, "VERSION_CONFLICT", "任务已变化")
            result = self._reassign(c, ctx, task, instance, to, reason)
            self._save(c, ctx, "instances", instance)
            self._event(c, ctx, "platform.workflow.task_reassigned", result, {"from_task": task_id, "reason": reason})
            return result

    @staticmethod
    def _public_task(task):
        private = {"decision_key", "decision_key_hash", "decision_fingerprint"}
        return {k: v for k, v in task.items() if k not in private}

    def _visible_record(self, c, ctx, item):
        # A mixed inbox must survive revoked access to a single historical
        # record. Never swallow invalid sessions, assignments or storage failures.
        try:
            return self._record(c, ctx, item, internal=True)
        except PlatformError as error:
            if error.code in {"NOT_FOUND", "FORBIDDEN", "POLICY_DENIED"}:
                return None
            raise

    def tasks(self, ctx, *, state="open", all_tasks=False):
        with self.repo.read() as c:
            self.authorization.effective(ctx, c=c)
            if all_tasks:
                self._require(c, ctx, "core.workflow:read")
            items = []
            for task in self._scan(c, ctx, "tasks"):
                if (state and task["state"] != state) or (not all_tasks and task["assignee_id"] != ctx.user_id): continue
                record = self._visible_record(c, ctx, task)
                if record is None:
                    continue
                if not all_tasks and task["state"] in {"open", "waiting"}:
                    if not self.authorization.visible(ctx, record, action="approve", c=c):
                        continue
                defn = catalog.definition(task["entity"])
                view = self.authorization.project(ctx, defn, record, c=c)
                title = view.get(defn.get("titleField")) or view.get("name") or view.get("title")
                due_at = task.get("due_at")
                overdue = bool(task["state"] == "open" and due_at
                    and datetime.fromisoformat(due_at.replace("Z", "+00:00")) <= datetime.fromisoformat(self.clock().replace("Z", "+00:00")))
                items.append({**self._public_task(task), "record_title": title or view.get("code") or task["record_id"],
                              "record_code": view.get("code") or task["record_id"], "overdue": overdue})
            return items

    def instance(self, ctx, instance_id):
        with self.repo.read() as c:
            instance = self._get(c, ctx, "instances", instance_id, lock=False)
            self._record(c, ctx, instance)
            tasks = [self._public_task(t) for t in self._scan(c, ctx, "tasks") if t["instance_id"] == instance_id]
            return {**instance, "tasks": tasks, "definition": self._def(c, ctx, instance)}

    def instances(self, ctx, *, key=None, state=None):
        with self.repo.read() as c:
            self._require(c, ctx, "core.workflow:read")
            result = []
            for i in self._scan(c, ctx, "instances"):
                if (key and i["key"] != key) or (state and i["state"] != state): continue
                if self._visible_record(c, ctx, i) is not None:
                    result.append(i)
            result.sort(key=lambda row: (row["started_at"], row["id"]), reverse=True)
            return result[:200]

    def _cancel_dependents(self, c, ctx, instance, reason):
        for child in self._scan(c, ctx, "instances"):
            parent_id = (child.get("parent") or {}).get("instance_id")
            if parent_id == instance["id"] and child["state"] == "running":
                self._cancel(c, ctx, child, reason, "cancel")
        for dispatch in self._scan(c, ctx, "ai_dispatches"):
            if dispatch["instance_id"] == instance["id"] and dispatch["state"] in {"pending", "blocked", "dispatched"}:
                dispatch["state"] = "cancelled"
                self._save(c, ctx, "ai_dispatches", dispatch)

    def _cancel(self, c, ctx, instance, reason, kind):
        self._cancel_tasks(c, ctx, instance)
        self._cancel_dependents(c, ctx, instance, reason)
        instance.update(state="cancelled", ended_at=self.clock(), active=[], blocked=None)
        self._log(instance, kind, ctx, detail=reason)
        self._save(c, ctx, "instances", instance)

    def withdraw_in_transaction(self, c, ctx, instance_id, *, reason):
        instance = self._get(c, ctx, "instances", instance_id)
        if instance["started_by"] != ctx.user_id:
            raise PlatformError(403, "FORBIDDEN", "只有发起人可以撤回。")
        if instance["state"] != "running":
            raise PlatformError(409, "INSTANCE_CLOSED", "流程已结束。")
        self._cancel(c, ctx, instance, reason, "withdraw")
        self._event(c, ctx, "platform.workflow.withdrawn", instance, {"reason": reason})
        return instance

    def cancel(self, ctx, instance_id, reason, *, kind="withdraw"):
        if not reason.strip(): raise PlatformError(422, "REASON_REQUIRED", "撤回或取消必须填写原因")
        if kind not in {"withdraw", "cancel"}: raise PlatformError(422, "VALIDATION_FAILED", "取消操作无效")
        with self.repo.transaction() as c:
            instance = self._get(c, ctx, "instances", instance_id)
            record = self._record(c, ctx, instance)
            self._require(c, ctx, instance["entity"] + ":withdraw" if kind == "withdraw" else "core.workflow:update", record if kind == "withdraw" else None)
            if kind == "withdraw" and instance["started_by"] != ctx.user_id: raise PlatformError(403, "FORBIDDEN", "只有发起人可以撤回")
            if instance["state"] != "running": raise PlatformError(409, "INSTANCE_CLOSED", "流程已结束")
            self._cancel(c, ctx, instance, reason, kind)
            if not instance.get("parent"):
                self.records.complete_workflow(c, ctx, instance["entity"], instance["record_id"], "cancelled", instance["id"], expected_version=record["data_version"])
            self._event(c, ctx, "platform.workflow.cancelled", instance, {"reason": reason, "kind": kind})
            return instance

    def migrate(self, ctx, instance_id, version, node_map=None):
        node_map = node_map or {}
        with self.repo.transaction() as c:
            self._require(c, ctx, "core.workflow:update")
            instance = self._get(c, ctx, "instances", instance_id)
            self._record(c, ctx, instance)
            if instance["state"] != "running": raise PlatformError(409, "INSTANCE_CLOSED", "只能迁移进行中流程")
            if instance.get("parent") or any(not t.get("completed") for t in instance["tokens"].values()) or any(n["type"] in {"ai", "subprocess"} and n["id"] in instance["active"] for n in self._def(c, ctx, instance)["nodes"]):
                raise PlatformError(409, "MIGRATION_UNSAFE", "存在并行、AI或子流程待执行，当前不能迁移")
            target = self._get(c, ctx, "definitions", f"{instance['key']}:{version}")
            if target["status"] == "draft": raise PlatformError(409, "MIGRATION_UNSAFE", "目标版本尚未发布")
            old_nodes = {n["id"]: n for n in self._def(c, ctx, instance)["nodes"]}
            new_nodes = {n["id"]: n for n in target["nodes"]}
            for id_ in instance["active"]:
                old, new = old_nodes[id_], new_nodes.get(node_map.get(id_, id_))
                if not new or {k: v for k, v in old.items() if k not in {"id", "name", "x", "y"}} != {k: v for k, v in new.items() if k not in {"id", "name", "x", "y"}}:
                    raise PlatformError(409, "MIGRATION_UNSAFE", "活动节点语义或审批人有变化，需完成后迁移")
            before = instance["version"]
            instance["version"] = version
            instance["active"] = [node_map.get(n, n) for n in instance["active"]]
            for task in self._scan(c, ctx, "tasks"):
                if task["instance_id"] == instance_id and task["state"] in {"open", "waiting"}:
                    task["node_id"] = node_map.get(task["node_id"], task["node_id"])
                    self._save(c, ctx, "tasks", task)
            self._log(instance, "migrate", ctx, detail=f"v{before} → v{version}")
            self._save(c, ctx, "instances", instance)
            self._event(c, ctx, "platform.workflow.migrated", instance, {"from": before, "to": version, "map": node_map})
            return instance

    def tick(self, ctx, *, c=None):
        with nullcontext(c) if c is not None else self.repo.transaction() as c:
            self._require(c, ctx, "core.job:update")
            counts = {"reminded": 0, "escalated": 0}
            instant = datetime.fromisoformat(self.clock().replace("Z", "+00:00"))
            for task in self._scan(c, ctx, "tasks"):
                if task["state"] != "open": continue
                task, instance = self._locked_task(c, ctx, task["id"])
                if task["state"] != "open" or instance["state"] != "running" or task["generation"] != instance["generation"]:
                    continue
                node = next(n for n in self._def(c, ctx, instance)["nodes"] if n["id"] == task["node_id"])
                if task.get("due_at") and datetime.fromisoformat(task["due_at"].replace("Z", "+00:00")) <= instant and not task.get("escalated"):
                    task["escalated"] = True
                    self._save(c, ctx, "tasks", task)
                    targets = self._resolve(c, ctx, node["escalateTo"], instance, self._record(c, ctx, instance, internal=True)) if node.get("escalateTo") else []
                    targets = [t for t in targets if t not in {instance["started_by"], task["assignee_id"]}]
                    if targets:
                        self._reassign(c, ctx, task, instance, targets[0], "审批超时自动升级")
                    else:
                        for user in {task["assignee_id"], instance["started_by"]}: self._notify(c, ctx, user, "overdue", instance, "overdue:" + task["id"])
                    self._log(instance, "escalate", ctx, node=task["node_id"], detail="审批超时")
                    counts["escalated"] += 1
                else:
                    opened_at = task.get("opened_at") or task["created_at"]
                    elapsed = (instant - datetime.fromisoformat(opened_at.replace("Z", "+00:00"))).total_seconds()
                    bucket = int(elapsed // ((node.get("remindHours") or 24) * 3600))
                    if bucket <= task["reminders"]:
                        continue
                    task["reminders"] = bucket
                    self._save(c, ctx, "tasks", task)
                    self._notify(c, ctx, task["assignee_id"], "reminder", instance, f"remind:{task['id']}:{bucket}")
                    self._log(instance, "remind", ctx, node=task["node_id"], detail=str(bucket))
                    counts["reminded"] += 1
                self._save(c, ctx, "instances", instance)
            return counts

    def dispatch_ai(self, ctx, dispatch_id):
        """Called after commit. Adapter must create_once using persisted key."""
        with self.repo.transaction() as c:
            self._require(c, ctx, "core.job:update")
            dispatch = self._get(c, ctx, "ai_dispatches", dispatch_id)
            instance = self._get(c, ctx, "instances", dispatch["instance_id"])
            if instance["state"] != "running" or dispatch["generation"] != instance["generation"]: raise PlatformError(409, "INSTANCE_CLOSED", "派发已失效")
            if dispatch["state"] == "dispatched": return dispatch
            if dispatch["state"] not in {"pending", "blocked"}: raise PlatformError(409, "AI_DISPATCH_CLOSED", "AI派发已结束")
            record = self._record(c, ctx, instance)
            self._require(c, ctx, instance["entity"] + ":read", record)
            if not self.ai_adapter:
                dispatch.update(state="blocked", reason="AI_RUNTIME_UNAVAILABLE")
            else:
                try:
                    # Adapter receives current context, source fingerprint and explicit
                    # dispatch key. It owns current grant/model admission checks.
                    result = self.ai_adapter.dispatch(ctx, dispatch, record)
                    if not result.get("runtime_task_id"): raise PlatformError(409, "AI_RUNTIME_UNAVAILABLE", "适配器未返回持久任务")
                    dispatch.update(state="dispatched", runtime_task_id=result["runtime_task_id"], reason=None)
                except PlatformError as error:
                    dispatch.update(state="blocked", reason=error.code)
            self._save(c, ctx, "ai_dispatches", dispatch)
            self._event(c, ctx, "platform.workflow.ai_dispatch_observed", dispatch, {"state": dispatch["state"], "runtime_task_id": dispatch.get("runtime_task_id")})
            return dispatch

    def observe_ai(self, ctx, dispatch_id):
        """Read authoritative task state through adapter; callers cannot forge results."""
        with self.repo.transaction() as c:
            self._require(c, ctx, "core.job:update")
            dispatch = self._get(c, ctx, "ai_dispatches", dispatch_id)
            instance = self._get(c, ctx, "instances", dispatch["instance_id"])
            if dispatch["state"] == "completed": return dispatch
            if not self.ai_adapter or dispatch["state"] != "dispatched": raise PlatformError(409, "AI_NOT_DISPATCHED", "没有可核对的AI任务")
            if instance["state"] != "running" or instance["generation"] != dispatch["generation"]: raise PlatformError(409, "INSTANCE_CLOSED", "流程已结束或已退回")
            record = self._record(c, ctx, instance)
            self._require(c, ctx, instance["entity"] + ":read", record)
            result = self.ai_adapter.observe(ctx, dispatch)
            if result.get("state") != "completed": return {**dispatch, "observation": result}
            if result.get("runtime_task_id") != dispatch["runtime_task_id"]: raise PlatformError(409, "AI_CORRELATION_MISMATCH", "AI任务关联不匹配")
            if fingerprint(record) != dispatch["record_fingerprint"]: raise PlatformError(409, "AI_SOURCE_CHANGED", "AI执行期间业务记录已变化，需重新复核")
            review = result.get("review", {})
            if review.get("risk") not in {"low", "medium", "high"} or not isinstance(review.get("sources"), list): raise PlatformError(422, "AI_RESULT_INVALID", "AI结果缺少风险和证据")
            instance["vars"]["ai"] = review
            instance["active"] = [n for n in instance["active"] if n != dispatch["node_id"]]
            instance["blocked"] = None
            self._log(instance, "ai", ctx, node=dispatch["node_id"], detail=review.get("summary", ""), evidence=review["sources"])
            for edge in self._def(c, ctx, instance)["edges"]:
                if edge["from"] == dispatch["node_id"]: self._run(c, ctx, instance, edge["to"], dispatch.get("token"))
            dispatch["state"] = "completed"
            self._save(c, ctx, "ai_dispatches", dispatch)
            self._save_progress(c, ctx, instance)
            self._event(c, ctx, "platform.workflow.ai_completed", dispatch, {"runtime_task_id": dispatch["runtime_task_id"], "evidence": review["sources"]})
            return dispatch

    def inbox(self, ctx):
        tasks = self.tasks(ctx)
        handoffs = self.notifications.list(ctx, unread_only=True, kind="handoff", limit=50)
        return {"tasks": tasks, "handoffs": handoffs["items"], "returned": []}
