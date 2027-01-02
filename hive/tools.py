"""Scoped tools, persistent receipts, dehydrated responses and container execution."""

import asyncio
import hashlib
import ipaddress
import json
import os
import shutil
import socket
import time
import uuid
from itertools import islice
from pathlib import Path
from urllib.parse import urljoin, urlparse

import httpx
from jsonschema import Draft202012Validator, validate

from hive.assistant.tool_definitions import DEFINITIONS as ASSISTANT_DEFINITIONS
from hive.capability_catalog import metadata, search
from hive.coding.models import DEFINITIONS as CODING_DEFINITIONS
from hive.enterprise.tool_definitions import definitions as enterprise_definitions
from hive.enterprise.tool_models import TOOL_NAMES as ENTERPRISE_TOOL_NAMES
from hive.knowledge import Knowledge
from hive.materials import Materials
from hive.mcp_client import MCPError, MCPGateway, tool_allowed
from hive.models import CapabilityCreate
from hive.openapi import bind_request
from hive.security_workbench.tools import DEFINITIONS as SECURITY_DEFINITIONS
from hive.store import AccessError, ConflictError, NotFoundError
from hive.toolkits import DEFINITIONS, LocalTools
from hive.web import failure as web_failure
from hive.web import host_matches
from hive.web import summary as web_summary
from hive.web_routing import WebRouter


class ToolError(RuntimeError):
    pass


BUILTINS = [
    {
        "name": "evidence.search",
        "read_only": True,
        "description": "Search full text of successful archived web and OCR sources in this root task, including cancelled older branches. No new web requests. Returns source IDs, source dates and matching excerpts; use these to avoid rediscovering the same evidence.",
        "input_schema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "minLength": 1, "maxLength": 1000},
                "max_results": {"type": "integer", "minimum": 1, "maximum": 10},
                "source_task_id": {"type": "string"},
            },
            "required": ["query"],
            "additionalProperties": False,
        },
    },
    {
        "name": "image.ocr",
        "description": "Read text and word bounding boxes from a public image URL or an image in this task workspace using local OCR. Supports Chinese and English language packs on Windows. Archive source pixels and SHA-256; verify numeric tables, units and alignment before using as evidence. No private URL access or credentials.",
        "read_only": True,
        "input_schema": {
            "type": "object",
            "properties": {
                "url": {"type": "string", "maxLength": 2048},
                "path": {"type": "string", "minLength": 1, "maxLength": 500},
                "language": {"type": "string", "pattern": "^[a-zA-Z]{2,3}(-[a-zA-Z]{2,8}){0,2}$"},
            },
            "oneOf": [
                {"required": ["url"], "not": {"required": ["path"]}},
                {"required": ["path"], "not": {"required": ["url"]}},
            ],
            "additionalProperties": False,
        },
    },
    {
        "name": "web.search",
        "description": "Search the live public web without API keys. Use domains to prefer official sources. Read original pages to verify current facts and dates.",
        "input_schema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "minLength": 1, "maxLength": 2000},
                "max_results": {"type": "integer", "minimum": 1, "maximum": 10},
                "domains": {"type": "array", "maxItems": 10, "items": {"type": "string", "maxLength": 253}},
            },
            "required": ["query"],
            "additionalProperties": False,
        },
    },
    {
        "name": "web.read",
        "description": "Read a live public HTML/text page, including title, publisher date metadata, access time and source links. No login, credentials or private-network access. Use offset/limit to page through text; archived evidence is accessible via artifacts.read.",
        "input_schema": {
            "type": "object",
            "properties": {
                "url": {"type": "string", "maxLength": 2048},
                "offset": {"type": "integer", "minimum": 0},
                "limit": {"type": "integer", "minimum": 1, "maximum": 20000},
            },
            "required": ["url"],
            "additionalProperties": False,
        },
    },
    {
        "name": "files.read",
        "description": "Read a UTF-8 workspace file in bounded pages. Follow next_offset until total_characters; use terms to select matching lines. The source SHA identifies file changes.",
        "input_schema": {
            "type": "object",
            "properties": {
                "path": {"type": "string"},
                "offset": {"type": "integer", "minimum": 0},
                "limit": {"type": "integer", "minimum": 1, "maximum": 20000},
                "terms": {
                    "type": "array",
                    "maxItems": 10,
                    "items": {"type": "string", "minLength": 1, "maxLength": 200},
                },
            },
            "required": ["path"],
        },
    },
    {
        "name": "files.write",
        "description": "Write a UTF-8 file in this task workspace",
        "input_schema": {
            "type": "object",
            "properties": {"path": {"type": "string"}, "content": {"type": "string"}},
            "required": ["path", "content"],
        },
    },
    {"name": "files.list", "description": "List task workspace files", "input_schema": {"type": "object"}},
    {
        "name": "artifacts.read",
        "description": "Read artifact or operation evidence within this root task. Pages fit the model context; follow next_offset until total_characters. Do not reread the same offset or nest receipt reads. Failed tool receipts are not factual evidence.",
        "input_schema": {
            "type": "object",
            "properties": {
                "id": {"type": "string"},
                "offset": {"type": "integer", "minimum": 0},
                "limit": {"type": "integer", "minimum": 1, "maximum": 10000},
                "view": {"type": "string", "enum": ["json", "text", "links", "metadata", "progress"]},
                "terms": {
                    "type": "array",
                    "maxItems": 10,
                    "items": {"type": "string", "minLength": 1, "maxLength": 200},
                },
            },
            "required": ["id"],
        },
    },
    {
        "name": "http.request",
        "description": "HTTP request to an authorized host",
        "input_schema": {
            "type": "object",
            "properties": {"url": {"type": "string"}, "method": {"type": "string"}, "body": {}},
            "required": ["url"],
        },
    },
    {
        "name": "http.download",
        "description": "Stream a large authorized URL to a workspace file without model context expansion",
        "input_schema": {
            "type": "object",
            "properties": {"url": {"type": "string"}, "path": {"type": "string"}},
            "required": ["url", "path"],
        },
    },
    {
        "name": "json.query",
        "description": "Extract a dot-separated key path from JSON data. An empty path returns the entire input value.",
        "input_schema": {
            "type": "object",
            "properties": {
                "data": {},
                "path": {"type": "string", "description": "Dot-separated object keys or array indexes; use an empty string for the root value."},
            },
            "required": ["data", "path"],
        },
    },
    {
        "name": "python.run",
        "description": "Execute Python in a network-disabled Docker container",
        "input_schema": {"type": "object", "properties": {"code": {"type": "string"}}, "required": ["code"]},
    },
    {
        "name": "process.run",
        "description": "Run a command, build or test inside the isolated task workspace",
        "input_schema": {
            "type": "object",
            "properties": {
                "command": {"type": "array", "minItems": 1, "maxItems": 100, "items": {"type": "string"}}
            },
            "required": ["command"],
        },
    },
    {
        "name": "capabilities.propose",
        "description": "Create a candidate HTTP or Python tool with schemas and tests",
        "input_schema": {"type": "object"},
    },
]
BUILTINS.extend(DEFINITIONS)
BUILTINS.extend(CODING_DEFINITIONS)
BUILTINS.extend(ASSISTANT_DEFINITIONS)
BUILTINS.extend(SECURITY_DEFINITIONS)
BUILTINS.extend(enterprise_definitions())
next(item for item in BUILTINS if item["name"] == "capabilities.propose")["input_schema"] = (
    CapabilityCreate.model_json_schema()
)


def long_path(path):
    """Extended-length form on Windows so deep data directories never hit MAX_PATH (260).

    Task ids from idempotent creation are 64 hex characters; with tenant/task nesting a
    receipt path easily exceeds 260 characters under user profile directories.
    """
    if os.name != "nt":
        return path
    text = str(path)
    # Leave headroom: callers append file names (up to ~140 characters) to directories.
    if text.startswith("\\\\?\\") or len(text) < 110:
        return path
    return Path("\\\\?\\" + os.path.abspath(text))


class Tools:
    def __init__(self, store, data_dir, vault=None):
        self.store = store
        self.data_dir = Path(data_dir).resolve()
        self.vault = vault
        self.public_dns_cache = {}
        self.mcp = MCPGateway(store, vault, self.data_dir, self.checked_ip)
        self.materials = Materials(store, self)
        self.knowledge = Knowledge(store, self.data_dir)
        from hive.coding.service import CodingService
        self.coding = CodingService(store, vault, self.data_dir)

    def workspace(self, task):
        root = (self.data_dir / "workspaces" / task["tenant_id"] / task["id"]).resolve()
        root.mkdir(parents=True, exist_ok=True)
        return root

    def scoped_path(self, task, name):
        root = self.workspace(task)
        candidate = (root / name).resolve()
        if not candidate.is_relative_to(root) or candidate == root:
            raise ToolError("Path must name a file inside the task workspace")
        relative = candidate.relative_to(root)
        if relative.parts[0] == ".receipts":
            directory = self.data_dir / "receipts" / task["tenant_id"] / task["id"]
            external = (directory / Path(*relative.parts[1:])).resolve()
            if not external.is_relative_to(directory.resolve()):
                raise ToolError("Receipt path is outside its archive")
            if long_path(external).exists():
                return long_path(external)
        return candidate

    def authorized(self, principal, task, name):
        from hive.security_workbench.integration import admit_tool
        admit_tool(self, principal, task, name)
        if name in ENTERPRISE_TOOL_NAMES or task.get("enterprise_protection_protocol"):
            from hive.identity import active_principal

            with self.store._read_snapshot() as connection:
                principal = active_principal(self.store, connection, principal)
        else:
            principal = self.store.principal(principal.user_id)
        current = self.store.get("tasks", task["id"], principal)
        if current["status"] in {"paused", "cancelled", "failed"}:
            raise ToolError("Task execution is paused or terminated")
        if current.get("lease_epoch") != task.get("lease_epoch"):
            raise ToolError("Worker execution lease has been superseded")
        if current.get("tool_scope") is not None and name not in current["tool_scope"]:
            raise ToolError("该工具不在当前工蜂的任务范围内。")
        if current.get("grant_id") != task.get("grant_id"):
            raise ToolError("工蜂授权已变更，请重新获取任务。")
        if name in {"enterprise.supplier.source.create", "enterprise.supplier.source.apply",
                    "enterprise.materials.attach", "enterprise.review.submit"} and self._proposal_model_phase(principal, current):
            raise ToolError("生成阶段只能读取业务资料，正式业务写入须等待独立验证后的提案阶段。")
        if current.get("fulfillment_plan_id") or current.get("parent_id"):
            from hive.enterprise.fulfillment import FulfillmentService

            with self.store._read_snapshot() as connection:
                FulfillmentService(self.store).admit_task(connection, principal, current)
        if not task.get("grant_id"):
            raise ToolError("Task requires an active authorization")
        grant = self.store.get("grants", task["grant_id"], principal)
        if grant.get("revoked") or (grant.get("expires_at") and grant["expires_at"] <= time.time()):
            raise ToolError("Authorization is revoked or expired")
        if not tool_allowed(name, grant["tools"]):
            raise ToolError(f"Authorization does not include {name}")
        policy = self._assistant_policy(principal, current)
        if policy:
            snapshot, current_tools, expected = policy
            if (snapshot and not tool_allowed(name, snapshot)) or (current_tools and not tool_allowed(name, current_tools)):
                raise ToolError("此工具超出了当前助理的能力范围。")
            if expected:
                from hive.assistant.service import grant_digest
                if expected != grant_digest(grant):
                    raise ToolError("原助理任务的授权范围已经变化，请在新消息中继续。")
        return grant

    def _assistant_policy(self, principal, task):
        root = self.store.get("tasks", task["root_id"], principal) if task.get("root_id") and task["root_id"] != task["id"] else task
        session_id = root.get("assistant_session_id")
        if not session_id:
            return None
        session = self.store.get("assistant_sessions", session_id, principal)
        profile = self.store.get("assistant_profiles", session["assistant_id"], principal)
        if not profile.get("enabled", True):
            raise ToolError("当前助理已经停用。")
        return root.get("assistant_tools_snapshot", []), profile.get("tools", []), root.get("assistant_grant_digest")

    def _proposal_model_phase(self, principal, task):
        if not task.get("enterprise_delegation_id"):
            return False
        root_id = task.get("enterprise_root_task_id") or task["id"]
        root = self.store.get("tasks", root_id, principal)
        return bool(root.get("enterprise_proposal_plan") and root.get("enterprise_proposal_state") == "modeling")

    def definitions(self, principal, task=None):
        from hive.enterprise.tool_capabilities import task_capabilities

        items = (
            [metadata(item, "builtin") for item in BUILTINS]
            + [metadata(item, "mcp") for item in self.mcp.definitions(principal, task)]
            + [metadata(item, "custom") for item in task_capabilities(self.store, principal, task,
                self.store.query("capabilities", principal, limit=5000))]
        )
        for item in items:
            if item["name"].startswith("assistant.desktop"):
                service = getattr(self.store, "_assistant_service", None)
                manager = getattr(service, "desktops", None) if service else None
                ready = bool(manager and task and task.get("assistant_session_id"))
                item["requirements"] = [{"name": "数字助理执行电脑与会话上下文", "ready": ready}]
                item["available"] = ready
                item["availability"] = "ready" if ready else "dependency_missing"
            if item["name"] == "coding.run":
                readiness = self.coding.health()
                item["requirements"] = [{"name": "Docker 并行编码执行器", "ready": readiness["ready"]}]
                item["available"] = readiness["ready"]
                item["availability"] = "ready" if readiness["ready"] else "dependency_missing"
        if task is not None:
            names = set()
            model_phase = self._proposal_model_phase(principal, task)
            if task.get("enterprise_delegation_id"):
                from hive.enterprise.tool_delegations import EnterpriseDelegationService

                binding = EnterpriseDelegationService(self.store).get(principal, task["enterprise_delegation_id"])
                if not binding.get("revoked"):
                    names = set(binding["tool_names"])
            for item in items:
                if item["name"] in ENTERPRISE_TOOL_NAMES and item["name"] not in names:
                    item.update(available=False, availability="business_delegation_missing")
                    item["requirements"].append({"name": "本任务企业业务委托", "ready": False})
                if model_phase and item["name"] in {"enterprise.supplier.source.create", "enterprise.supplier.source.apply",
                                                     "enterprise.materials.attach", "enterprise.review.submit"}:
                    item.update(available=False, availability="awaiting_verified_proposal")
                    item["requirements"].append({"name": "独立验证后的业务提案阶段", "ready": False})
        return items

    def available(self, principal, task):
        if not task.get("grant_id"):
            return []
        grant = self.store.get("grants", task["grant_id"], principal)
        if grant.get("revoked") or (grant.get("expires_at") and grant["expires_at"] <= time.time()):
            return []
        allowed = grant.get("tools", [])
        definitions = self.definitions(principal, task)
        policy = self._assistant_policy(principal, task)
        from hive.security_workbench.integration import bound_root
        security_bound = bound_root(self.store, principal, task) is not None
        scope = None if task.get("tool_scope") is None else set(task["tool_scope"])
        return [item for item in definitions if item["available"] and tool_allowed(item["name"], allowed)
                and (scope is None or item["name"] in scope)
                and (item["name"].startswith("security.") == security_bound)
                and (not policy or ((not policy[0] or tool_allowed(item["name"], policy[0]))
                                    and (not policy[1] or tool_allowed(item["name"], policy[1]))))]

    def catalogue(self, principal, task):
        definitions = self.available(principal, task)
        if len(definitions) > 24 and any(item["name"] == "capabilities.search" for item in definitions):
            core = {
                "capabilities.search",
                "files.read",
                "files.write",
                "files.list",
                "artifacts.read",
                "web.search",
                "web.read",
                "materials.list",
                "materials.copy",
                "knowledge.search",
                "knowledge.read",
            }
            mounted = set(task.get("discovered_tools", [])[-16:])
            relevant = {item["name"] for item in search(definitions, task["goal"], limit=8)}
            definitions = [item for item in definitions if item["name"] in core | mounted | relevant]
        return [{key: item[key] for key in ("name", "description", "input_schema")} for item in definitions]

    def _finish_operation(self, operation, changes):
        """Persist an admitted call's outcome without granting further execution rights.

        Suspension can revoke the caller while a remote request is in flight. This
        narrow runtime-only path accepts facts for the existing operation, never a
        new operation or task action. Identity and inputs must remain unchanged.
        """
        allowed = {"status", "receipt", "error", "execution_outcome"}
        if operation.get("kind") != "operations" or set(changes) - allowed:
            raise ValueError("工具回执只能更新既有操作的执行结果。")
        if changes.get("status") not in {"completed", "failed", "unknown"}:
            raise ValueError("工具回执的目标状态无效。")
        identity = (
            "id", "tenant_id", "owner_id", "scope", "task_id", "name", "operation_key",
            "arguments", "input_digest", "grant_version", "step", "decision_id", "replay_safe",
            "capability_id", "capability_version", "mcp_server_id", "mcp_tool_name", "server_version",
            "lease_epoch", "task_goal_version", "policy_version", "owner_identity_version", "grant_id",
        )

        def finish(current):
            if any(current.get(field) != operation.get(field) for field in identity):
                raise ConflictError("工具操作的身份或输入已改变，拒绝登记结果。")
            if current["status"] in {"completed", "failed"}:
                if all(current.get(field) == value for field, value in changes.items()):
                    return {}
                raise ConflictError("已确认的工具回执不能被另一结果覆盖。")
            if current["status"] not in {"started", "unknown"}:
                raise ConflictError("工具操作当前状态不能登记执行结果。")
            return changes

        return self.store.system_mutate("operations", operation["id"], operation["tenant_id"], finish)

    def _notify_operation(self, operation, event_type, payload):
        """Notification failure must never replace or erase a durable receipt."""
        summary = {
            "tool": operation["name"], "operation_id": operation["id"],
            "status": "completed" if event_type == "tool.completed" else "failed",
        }
        if payload.get("execution_outcome"):
            summary["execution_outcome"] = payload["execution_outcome"]
        try:
            self.store.system_emit(
                operation["tenant_id"], operation["owner_id"], event_type, summary,
                task_id=operation["task_id"], scope=operation["scope"],
            )
            return True
        except Exception:  # noqa: BLE001 - doc.changed still records the durable ledger transition
            return False

    def recover_enterprise_operation(self, operation, *, principal=None):
        """Trusted factual ledger repair only; never dispatch a business effect.

        Runtime callers already possess the registered operation. HTTP callers
        must first pass the current owner/task read gate. The return is an
        internal operation document, not an HTTP/model response by itself.
        """
        from hive.enterprise.tool_outcomes import IDENTITY, inspect_outcome, restore_reference

        if operation.get("name") not in ENTERPRISE_TOOL_NAMES:
            raise ToolError("此操作不是正式企业工具。")
        facts = inspect_outcome(self.store, operation)
        if facts.state == "committed" and facts.reference is None and principal is not None:
            try:
                facts = restore_reference(self.store, operation, principal)
            except (AccessError, ConflictError, NotFoundError, ValueError):
                pass  # current loss never erases the already proved historical commit
        def repair(current,connection):
            if any(current.get(key) != operation.get(key) for key in IDENTITY):
                raise ConflictError("原企业操作的身份或输入已经变化。")
            # system_mutate holds the actual operation row lock. Re-read facts
            # without any business/authority lock so a newer real completion
            # cannot be overwritten by a previously observed unknown snapshot.
            facts = inspect_outcome(self.store, current, connection=connection)
            if current.get("execution_outcome") == "not_dispatched" and facts.state == "unknown":
                return {}  # only the host's actual pre-dispatch boundary proves this case
            if facts.reference:
                receipt = {"enterprise_reference": facts.reference, "operation_id": current["id"],
                    "summary": json.dumps(facts.reference, ensure_ascii=False), "archive_unavailable": True}
                changes = {"status": "completed", "receipt": receipt, "error": None,
                    "execution_outcome": "confirmed_domain_commit" if facts.state == "committed" else "confirmed_protected_read"}
            else:
                outcome = "domain_committed_reference_unavailable" if facts.state == "committed" else "unconfirmed"
                changes = {"status": "unknown", "error": "原企业操作尚需核对实际受保护结果，不会重复执行。",
                           "execution_outcome": outcome}
            if facts.reference and current.get("status") == "completed":
                reference = current.get("receipt", {}).get("enterprise_reference")
                if reference and reference == facts.reference:
                    # Keep the real immutable archive/hash. Older normal host
                    # completions did not store a separate proof classification.
                    annotation = {}
                    if current.get("execution_outcome") not in {
                            "confirmed_domain_commit","confirmed_protected_read","confirmed_original_review_process"}:
                        annotation["execution_outcome"] = changes["execution_outcome"]
                    if current.get("error") is not None:
                        annotation["error"] = None
                    return annotation
            if current["status"] not in {"started", "unknown", "failed", "completed"}:
                raise ConflictError("原企业操作状态不适合事实恢复。")
            if not facts.reference and current.get("status") == "completed":
                # A legacy self-reported completion is not permission to replay
                # ordinary output as an enterprise result.
                changes["receipt"] = {"operation_id": current["id"], "summary": "未取得正式企业结果证明。",
                                       "protected_access": "unavailable"}
            return {key:value for key,value in changes.items() if current.get(key) != value}

        # Same narrow system-ledger semantics as system_mutate, with its current
        # connection passed into the proof read. No second pool connection is
        # requested while holding the operation row lock.
        with self.store._transaction() as connection:
            self.store._system_admit(connection, operation["tenant_id"])
            row = connection.execute("SELECT * FROM documents WHERE kind=? AND id=? AND tenant_id=?",
                ("operations", operation["id"], operation["tenant_id"])).fetchone()
            if row is None:
                raise NotFoundError("原企业操作不存在。")
            current = self.store._document(row)
            changes = repair(current, connection)
            if not changes:
                return current
            actor = self.store._system_principal(current["tenant_id"], current["owner_id"])
            return self.store._update(connection, current, actor, changes)

    async def execute(
        self, principal, task, name, arguments, operation_key, candidate=None, decision_id=None
    ):
        grant = self.authorized(principal, task, name)
        definition = next((item for item in BUILTINS if item["name"] == name), None)
        custom = None
        mcp = next((item for item in self.mcp.definitions(principal, task) if item["name"] == name), None)
        if mcp:
            self.mcp.validate_call(principal, task, grant, mcp)
            definition = mcp
        if definition is None:
            from hive.enterprise.tool_capabilities import capability_visible, task_capabilities

            matches = task_capabilities(self.store, principal, task, self.store.query(
                "capabilities", principal, filters={"name": name, "status": "active"}, limit=5000
            ))
            if not candidate and len(matches) > 1:
                raise ToolError(
                    "Multiple visible active capabilities share this name; use distinct identifiers"
                )
            custom = candidate or next(iter(matches), None)
            if custom is None:
                raise ToolError(f"Unknown active capability {name}")
            custom = self.store.get("capabilities", custom["id"], principal)
            if not capability_visible(self.store, principal, task, custom):
                raise ToolError("此能力不属于当前业务任务。")
            definition = custom
        validate(arguments, definition["input_schema"])
        digest = hashlib.sha256(
            json.dumps({"tool": name, "arguments": arguments}, sort_keys=True).encode()
        ).hexdigest()
        operation, created = self.store.create_once(
            "operations",
            {
                "name": name,
                "operation_key": operation_key,
                "arguments": arguments,
                "status": "started",
                "grant_version": grant["version"],
                "input_digest": digest,
                "step": task.get("step", 0),
                "decision_id": decision_id,
                **({"lease_epoch": task.get("lease_epoch", 0),
                    "task_goal_version": task.get("goal_version", 1),
                    "policy_version": task.get("policy_version", 1),
                    "owner_identity_version": principal.identity_version,
                    "grant_id": grant["id"]} if name in ENTERPRISE_TOOL_NAMES else {}),
                **(
                    {"capability_id": custom["id"], "capability_version": custom["version"]} if custom else {}
                ),
                **(
                    {
                        "mcp_server_id": mcp["mcp_server_id"],
                        "mcp_tool_name": mcp["mcp_tool_name"],
                        "server_version": mcp["server_version"],
                        "retrieval_role": mcp.get("retrieval_role"),
                    }
                    if mcp
                    else {}
                ),
                "replay_safe": name
                in {
                    "files.read",
                    "files.list",
                    "json.query",
                    "artifacts.read",
                    "http.download",
                    "web.search",
                    "web.read",
                }
                or bool(definition.get("read_only"))
                or bool(
                    custom
                    and custom["executor_kind"] == "http"
                    and custom["configuration"].get("method", "POST").upper() in {"GET", "HEAD"}
                )
                or (name == "http.request" and arguments.get("method", "GET").upper() in {"GET", "HEAD"}),
            },
            principal,
            f"{task['id']}:{operation_key}",
            scope=task["scope"],
            task_id=task["id"],
            guard={
                "task_id": task["id"],
                "lease_epoch": task.get("lease_epoch", 0),
                "status": task["status"],
            },
        )
        if not created:
            if operation.get("input_digest") != digest:
                raise ToolError("Operation key was previously used with different inputs")
            if name in ENTERPRISE_TOOL_NAMES:
                operation = await asyncio.to_thread(self.recover_enterprise_operation, operation, principal=principal)
                if operation["status"] == "completed" and operation.get("receipt", {}).get("enterprise_reference"):
                    return await asyncio.to_thread(self.resolve_receipt, principal, task, operation["receipt"])
                raise ToolError("原企业操作尚未取得正式结果证明；已保留原键，不会重复执行。")
            if operation["status"] == "completed":
                return await asyncio.to_thread(self.resolve_receipt, principal, task, operation["receipt"])
            if name == "coding.run" and operation["status"] in {"started", "unknown"}:
                result = await asyncio.to_thread(self.coding.operation_result, principal, task["id"], operation_key)
                if result is not None:
                    receipt = await asyncio.to_thread(self.archive, task, operation["id"], result)
                    receipt["operation_id"] = operation["id"]
                    self._finish_operation(operation, {"status": "completed", "receipt": receipt,
                                                      "execution_outcome": "confirmed"})
                    self._notify_operation(operation, "tool.completed", {"execution_outcome": "confirmed"})
                    return await asyncio.to_thread(self.resolve_receipt, principal, task, receipt)
            if name in {"security.check.execute", "security.verification.execute"} and operation["status"] in {"started", "unknown"}:
                from hive.security_workbench.tools import operation_result
                result = await asyncio.to_thread(operation_result, self.store._security_service,
                                                principal, task, operation_key, arguments, name=name)
                if result is not None:
                    receipt = await asyncio.to_thread(self.archive, task, operation["id"], result)
                    receipt["operation_id"] = operation["id"]
                    self._finish_operation(operation, {"status": "completed", "receipt": receipt,
                                                       "execution_outcome": "confirmed"})
                    self._notify_operation(operation, "tool.completed", {"execution_outcome": "confirmed"})
                    return await asyncio.to_thread(self.resolve_receipt, principal, task, receipt)
            if (
                operation["status"] == "failed"
                and (name in {"web.read", "web.search", "image.ocr"} or (mcp and mcp.get("retrieval_role")))
                and operation.get("receipt")
            ):
                return operation["receipt"]
            raise ToolError("Previous operation has an unconfirmed outcome; reconciliation is required")
        # The account or task lease may change after the durable intent was
        # registered. Refuse effects at this last admission boundary, while still
        # recording that this intent never reached the executor.
        try:
            grant = self.authorized(principal, task, name)
        except Exception as exc:
            self._finish_operation(operation, {
                "status": "failed", "error": str(exc)[:1500], "execution_outcome": "not_dispatched",
            })
            self._notify_operation(operation, "tool.failed", {
                "tool": name, "operation_id": operation["id"], "error": str(exc)[:1500],
                "execution_outcome": "not_dispatched",
            })
            raise
        committed = False
        try:
            if name in ENTERPRISE_TOOL_NAMES:
                dispatch = asyncio.to_thread(self._dispatch_enterprise, principal, task, operation, arguments)
            else:
                dispatch = self._dispatch(principal, task, grant, name, arguments, custom, operation_key)
            result = await asyncio.wait_for(dispatch, timeout=grant.get("tool_timeout_seconds", 120))
            if custom:
                validate(result, custom["output_schema"])
            if mcp and mcp.get("output_schema"):
                validate(result.get("structuredContent"), mcp["output_schema"])
            receipt = await asyncio.to_thread(self.archive, task, operation["id"], result)
            if name in {"web.search", "web.read"}:
                receipt["summary"] = web_summary(result)
            if name in {"artifacts.read", "files.read"}:
                receipt["summary"] = json.dumps(result, ensure_ascii=False)
            if name == "evidence.search":
                compact = {**result, "results": [dict(item) for item in result["results"]]}
                while len(json.dumps(compact, ensure_ascii=False).encode()) > 2800:
                    if len(compact["results"]) > 1:
                        compact["results"].pop()
                    elif compact["results"] and len(compact["results"][0].get("excerpt", "")) > 50:
                        item = compact["results"][0]
                        item["excerpt"] = item["excerpt"][: len(item["excerpt"]) // 2]
                        item["details_in_receipt"] = True
                    else:
                        compact = {
                            "results": [
                                {"source_id": item["source_id"], "task_id": item["task_id"]}
                                for item in compact["results"]
                            ],
                            "guidance": "Read the source receipt using artifacts.read view=text and terms.",
                        }
                        break
                receipt["summary"] = json.dumps(compact, ensure_ascii=False)
            if name == "image.ocr":
                compact = {
                    key: result.get(key)
                    for key in (
                        "engine",
                        "language",
                        "source_url",
                        "path",
                        "text_path",
                        "sha256",
                        "width",
                        "height",
                        "evidence_note",
                    )
                }
                compact.update(text_excerpt=result["text"][:1200], text_characters=len(result["text"]))
                while len(json.dumps(compact, ensure_ascii=False).encode()) > 3000:
                    compact["text_excerpt"] = compact["text_excerpt"][: len(compact["text_excerpt"]) // 2]
                    if not compact["text_excerpt"]:
                        compact = {
                            "text_path": result["text_path"],
                            "guidance": "Read compact transcription with files.read; full word coordinates remain in this operation receipt.",
                        }
                        break
                receipt["summary"] = json.dumps(compact, ensure_ascii=False)
            if name in {"capabilities.propose", "capabilities.evaluate"}:
                receipt["summary"] = json.dumps(
                    {key: result.get(key) for key in ("id", "name", "status", "validation_receipt")},
                    ensure_ascii=False,
                )
            receipt["operation_id"] = operation["id"]
            self._finish_operation(operation, {"status": "completed", "receipt": receipt})
            committed = True
            self._notify_operation(
                operation,
                "tool.completed",
                {"tool": name, "receipt": receipt, "operation_id": operation["id"]},
            )
            return await asyncio.to_thread(self.resolve_receipt, principal, task, receipt)
        except asyncio.CancelledError:
            if committed:
                raise
            if name in ENTERPRISE_TOOL_NAMES:
                self.recover_enterprise_operation(operation)
                raise
            # Cancellation cannot prove that an admitted executor had no effect,
            # including a thread or subprocess which may outlive the coroutine.
            self._finish_operation(operation, {
                "status": "unknown", "error": "工具调用中断，必须核对实际执行结果。",
                "execution_outcome": "unconfirmed",
            })
            raise
        except Exception as exc:
            if committed:
                return {**receipt, "summary": "正式执行结果已保留，回执读取中断，请核对原意图状态。",
                        "protected_access": "projection_error"}
            if name in ENTERPRISE_TOOL_NAMES:
                recovered = await asyncio.to_thread(self.recover_enterprise_operation, operation, principal=principal)
                if recovered["status"] == "completed" and recovered.get("receipt", {}).get("enterprise_reference"):
                    self._notify_operation(operation, "tool.completed", {"execution_outcome": recovered.get("execution_outcome")})
                    return await asyncio.to_thread(self.resolve_receipt, principal, task, recovered["receipt"])
                raise
            retrieval = bool(mcp and mcp.get("retrieval_role"))
            if (name in {"web.search", "web.read", "image.ocr"} or retrieval) and isinstance(
                exc, (httpx.HTTPError, ValueError, TimeoutError, OSError, MCPError, ToolError)
            ):
                result = web_failure(
                    ValueError(str(exc)) if isinstance(exc, MCPError) else exc, name, arguments
                )
                compact = web_summary(result)
                if retrieval and isinstance(exc, MCPError) and exc.result is not None:
                    result["remote_result"] = exc.result
                receipt = await asyncio.to_thread(self.archive, task, operation["id"], result)
                receipt.update(summary=compact, operation_id=operation["id"])
                self._finish_operation(
                    operation,
                    {"status": "failed", "error": result["error"]["message"], "receipt": receipt},
                )
                self._notify_operation(
                    operation,
                    "tool.failed",
                    {
                        "tool": name,
                        "operation_id": operation["id"],
                        "receipt": receipt,
                        "error": result["error"]["message"],
                        "code": result["error"]["code"],
                    },
                )
                return receipt
            # Retain started state for uncertain external writes, avoiding a blind retry.
            uncertain = (
                name == "security.check.execute"
                or (name == "security.verification.execute"
                    and not isinstance(exc, (AccessError, ConflictError, NotFoundError, ValueError)))
                or
                (bool(mcp) and (not isinstance(exc, MCPError) or exc.uncertain))
                or (isinstance(exc, TimeoutError) and not operation.get("replay_safe", False))
                or (name == "http.request" and arguments.get("method", "GET").upper() not in {"GET", "HEAD"})
                or bool(
                    custom
                    and custom["executor_kind"] == "http"
                    and custom["configuration"].get("method", "POST").upper() not in {"GET", "HEAD"}
                )
            )
            self._finish_operation(operation, {
                "status": "unknown" if uncertain else "failed", "error": str(exc)[:1500],
                **({"execution_outcome": "unconfirmed"} if uncertain else {}),
            })
            raise

    @staticmethod
    def receipt_name(operation_id):
        """Stable on-disk receipt name that stays well inside Windows' 260-character MAX_PATH.

        Short identifiers are kept verbatim (existing pointers remain valid); long ones such
        as ``gene-<sha256>-<sha256>`` keep a readable prefix plus a digest of the full id.
        """
        operation_id = str(operation_id)
        if len(operation_id) <= 64:
            return operation_id
        digest = hashlib.sha256(operation_id.encode("utf-8")).hexdigest()[:40]
        prefix = operation_id.split("-", 1)[0][:16]
        return f"{prefix}-{digest}"

    def _dispatch_enterprise(self, principal, task, operation, arguments):
        from hive.enterprise.tool_adapters import EnterpriseToolAdapters
        from hive.enterprise.tool_invocation import EnterpriseInvocationService

        if not task.get("enterprise_delegation_id"):
            raise ToolError("此任务尚未绑定企业业务委托。")
        invocation = EnterpriseInvocationService(self.store).mint(
            principal, task["id"], operation["id"], task["enterprise_delegation_id"])
        from hive.enterprise.tool_outcomes import INVOCATION

        def preserve(current):
            saved = current.get(INVOCATION)
            if saved is not None and saved != invocation.provenance():
                raise ConflictError("原操作不能改换服务器调用来源。")
            return {} if saved is not None else {INVOCATION: invocation.provenance()}

        self.store.system_mutate("operations", operation["id"], operation["tenant_id"], preserve)
        return EnterpriseToolAdapters(self.store, task_materials=self.materials,
            workspace_resolver=self.workspace,
            spool_root=self.data_dir / "enterprise_tool_spool").execute(invocation, arguments)

    def resolve_receipt(self, principal, task, receipt):
        if not isinstance(receipt, dict) or "enterprise_reference" not in receipt:
            return receipt
        from hive.enterprise.tool_receipts import EnterpriseReceiptResolver

        return EnterpriseReceiptResolver(self.store).safe_receipt(principal, task, receipt)

    def archive(self, task, operation_id, result):
        directory = long_path(self.data_dir / "receipts" / task["tenant_id"] / task["id"])
        directory.mkdir(parents=True, exist_ok=True)
        raw = json.dumps(result, ensure_ascii=False, default=str, sort_keys=True).encode("utf-8")
        operation_id = self.receipt_name(operation_id)
        path = directory / f"{operation_id}.json"
        if path.exists() and path.read_bytes() != raw:
            raise ToolError("An archived receipt cannot be replaced with different content")
        if not path.exists():
            temporary = directory / f".pending-{uuid.uuid4().hex}"
            try:
                with temporary.open("xb") as stream:
                    stream.write(raw)
                    stream.flush()
                    os.fsync(stream.fileno())
                os.link(temporary, path)
            except FileExistsError:
                if path.read_bytes() != raw:
                    raise ToolError("Concurrent archive writes produced different content") from None
            finally:
                temporary.unlink(missing_ok=True)
        receipt = {
            "pointer": f".receipts/{operation_id}.json",
            "sha256": hashlib.sha256(raw).hexdigest(),
            "bytes": len(raw),
            "summary": raw[:3000].decode("utf-8", errors="replace"),
        }
        if (isinstance(result, dict) and result.get("protocol") == "enterprise_receipt_v1"
                and result.get("protected") is True):
            receipt["enterprise_reference"] = dict(result)
        return receipt

    async def _dispatch(self, principal, task, grant, name, arguments, custom, operation_key):
        if name.startswith("security."):
            from hive.security_workbench.tools import dispatch
            return await dispatch(self, principal, task, name, arguments, operation_key)
        if name.startswith("assistant.desktop"):
            return await asyncio.to_thread(self._dispatch_desktop, principal, task, name, arguments, operation_key)
        if name.startswith("coding."):
            return await asyncio.to_thread(self._dispatch_coding, principal, task, name, arguments, operation_key)
        if name == "evidence.search":
            from hive.evidence import search_archives

            return await asyncio.to_thread(
                search_archives,
                self,
                principal,
                task,
                arguments["query"],
                arguments.get("max_results", 5),
                arguments.get("source_task_id"),
            )
        if name == "image.ocr":
            from hive.ocr import read_image

            return await read_image(self, task, grant, arguments, operation_key)
        if name == "materials.list":
            return {"materials": await asyncio.to_thread(self.materials.list, principal, task)}
        if name == "materials.copy":
            return await asyncio.to_thread(
                self.materials.copy, principal, task, arguments["id"], arguments.get("path")
            )
        if name == "knowledge.search":
            return {
                "matches": await asyncio.to_thread(
                    self.knowledge.search, principal, arguments["query"], arguments.get("limit", 5), task
                )
            }
        if name == "knowledge.read":
            return await asyncio.to_thread(self.knowledge.read, principal, arguments["id"], task)
        if name == "capabilities.evaluate":
            result = await self.evaluate(principal, arguments["id"], task)
            return {
                key: result.get(key) for key in ("id", "name", "status", "evaluations", "validation_receipt")
            }
        if name == "capabilities.search":
            matches = search(
                self.available(principal, task),
                arguments["query"],
                arguments.get("category"),
                arguments.get("limit", 5),
            )
            names = [item["name"] for item in matches]

            def mount(current):
                if current.get("lease_epoch") != task.get("lease_epoch") or current["status"] in {
                    "paused",
                    "cancelled",
                    "failed",
                }:
                    raise ToolError("Worker execution lease has been superseded")
                selected = list(dict.fromkeys([*current.get("discovered_tools", []), *names]))[-40:]
                return {"discovered_tools": selected}

            self.store.mutate("tasks", task["id"], principal, mount)
            return {
                "tools": [
                    {key: item[key] for key in ("name", "title", "description", "category", "input_schema")}
                    for item in matches
                ],
                "mounted": names,
                "authorized_tools": len(self.available(principal, task)),
            }
        if any(item["name"] == name for item in DEFINITIONS):
            return await asyncio.to_thread(LocalTools(self, task).execute, name, arguments)
        if name.startswith("mcp."):
            definition = next(
                (item for item in self.mcp.definitions(principal, task) if item["name"] == name), None
            )
            if not definition:
                raise MCPError("MCP 工具已经停用或不再向此工蜂开放。", uncertain=False)
            return await self.mcp.call(principal, task, grant, definition, arguments, self.workspace(task))
        if name in {"web.search", "web.read"}:
            return await WebRouter(self).call(principal, task, grant, name, arguments, operation_key)
        if custom:
            config = custom["configuration"]
            if custom["executor_kind"] == "python":
                return await self.run_python(task, config["code"], arguments)
            url, body, headers = bind_request(config, arguments)
            headers.update(self.credential_headers(principal, grant, config.get("credential_id")))
            result = await self.request(
                grant,
                url,
                config.get("method", "POST"),
                body,
                operation_key,
                headers,
            )
            if config.get("parse_json"):
                result["data"] = json.loads(result["content"])
            return result
        if name == "files.read":
            path = self.scoped_path(task, arguments["path"])
            if path.stat().st_size > 5_000_000:
                raise ToolError("File exceeds the 5 MB text read limit")
            from hive.evidence import project, text_page

            raw = await asyncio.to_thread(path.read_bytes)
            if Path(arguments["path"].replace("\\", "/")).parts[0] == ".receipts":
                try:
                    protected = json.loads(raw)
                except (ValueError, UnicodeDecodeError):
                    protected = None
                if isinstance(protected, dict) and protected.get("protocol") == "enterprise_receipt_v1":
                    return {**protected, "projection_view": {"id": arguments["path"], "view": "text",
                        "offset": arguments.get("offset", 0), "limit": arguments.get("limit", 2000),
                        "terms": arguments.get("terms")}}
            text = raw.decode("utf-8").replace("\r\n", "\n").replace("\r", "\n")
            content, matches = project({"content": text}, "text", arguments.get("terms"))
            return text_page(
                content,
                arguments.get("offset", 0),
                arguments.get("limit", 2000),
                path=arguments["path"],
                source_sha256=hashlib.sha256(raw).hexdigest(),
                matches=matches[:8],
                matching_lines=len(matches),
            )
        if name == "files.write":
            relative = Path(arguments["path"].replace("\\", "/"))
            if ".receipts" in relative.parts or ".executions" in relative.parts:
                raise ToolError("Internal receipts and execution inputs are protected")
            path = self.scoped_path(task, arguments["path"])
            if len(arguments["content"].encode()) > 5_000_000:
                raise ToolError("File exceeds the 5 MB text write limit")
            path.parent.mkdir(parents=True, exist_ok=True)
            await asyncio.to_thread(path.write_text, arguments["content"], encoding="utf-8")
            return {"path": arguments["path"], "bytes": path.stat().st_size}
        if name == "files.list":
            files = (
                str(path.relative_to(self.workspace(task)))
                for path in self.workspace(task).rglob("*")
                if path.is_file()
                and not any(part.startswith(".") for part in path.relative_to(self.workspace(task)).parts)
            )
            return {"paths": list(islice(files, 1000))}
        if name == "artifacts.read":
            from hive.store import NotFoundError

            try:
                document = self.store.get("artifacts", arguments["id"], principal)
                value = document.get("output", {})
            except NotFoundError:
                try:
                    document = self.store.get("operations", arguments["id"], principal)
                    source = self.store.get("tasks", document["task_id"], principal)
                    pointer = document.get("receipt", {}).get("pointer")
                    value = self.read_receipt(source, document["receipt"]) if pointer else document
                except NotFoundError:
                    document = self.store.get("tasks", arguments["id"], principal)
                    value = {
                        key: document.get(key)
                        for key in (
                            "id",
                            "title",
                            "goal",
                            "status",
                            "progress",
                            "parent_review",
                            "goal_version",
                        )
                    }
            source = (
                document
                if document["kind"] == "tasks"
                else self.store.get("tasks", document["task_id"], principal)
            )
            if source.get("root_id", source["id"]) != task.get("root_id", task["id"]):
                raise ToolError("Evidence belongs to a different root task")
            if document["kind"] == "operations" and document.get("receipt", {}).get("enterprise_reference"):
                if arguments.get("view") == "progress":
                    raise ToolError("业务回执不是任务进度历史，请使用文本或结构化视图。")
                return {**document["receipt"]["enterprise_reference"], "projection_view": {
                    "id": document["id"], "view": arguments.get("view", "json"),
                    "offset": arguments.get("offset", 0), "limit": arguments.get("limit", 2000),
                    "terms": arguments.get("terms")}}
            from hive.evidence import project

            view = arguments.get("view", "json")
            if view == "progress":
                if document["kind"] != "tasks":
                    raise ToolError("Progress history requires a task ID")
                from hive.progress import history

                value = {
                    "content": "\n".join(
                        json.dumps(item, ensure_ascii=False)
                        for item in history(self.store, principal, document)
                    )
                }
            content, matches = project(value, view, arguments.get("terms"))
            offset, limit = arguments.get("offset", 0), arguments.get("limit", 2000)
            page = {
                "id": document["id"],
                "content": "",
                "offset": offset,
                "next_offset": min(offset, len(content)),
                "total_characters": len(content),
                **(
                    {
                        "source_id": document["id"],
                        "view": view,
                        "matches": matches[:8],
                        "matching_lines": len(matches),
                    }
                    if view != "json"
                    else {}
                ),
            }
            low, high = 0, len(content[offset : offset + limit])
            while low < high:
                middle = (low + high + 1) // 2
                candidate = {
                    **page,
                    "content": content[offset : offset + middle],
                    "next_offset": min(offset + middle, len(content)),
                }
                if len(json.dumps(candidate, ensure_ascii=False).encode()) <= 2800:
                    low = middle
                else:
                    high = middle - 1
            return {
                **page,
                "content": content[offset : offset + low],
                "next_offset": min(offset + low, len(content)),
            }
        if name == "json.query":
            data = arguments["data"]
            for part in arguments["path"].split(".") if arguments["path"] else []:
                data = data[int(part)] if isinstance(data, list) else data[part]
            return {"value": data}
        if name == "http.request":
            return await self.request(
                grant,
                arguments["url"],
                arguments.get("method", "GET"),
                arguments.get("body"),
                operation_key,
                self.credential_headers(principal, grant, arguments.get("credential_id")),
            )
        if name == "http.download":
            relative = Path(arguments["path"].replace("\\", "/"))
            if ".receipts" in relative.parts or ".executions" in relative.parts:
                raise ToolError("Internal receipts and execution inputs are protected")
            target = self.scoped_path(task, arguments["path"])
            return await self.request(
                grant,
                arguments["url"],
                "GET",
                None,
                operation_key,
                self.credential_headers(principal, grant, arguments.get("credential_id")),
                destination=target,
            )
        if name == "python.run":
            return await self.run_python(task, arguments["code"])
        if name == "process.run":
            return await self.run_container(task, arguments["command"])
        if name == "capabilities.propose":
            proposal = CapabilityCreate.model_validate(arguments)
            if proposal.scope == "team" and task["scope"] != "team":
                raise ToolError("Private tasks cannot publish team capabilities")
            Draft202012Validator.check_schema(proposal.input_schema)
            Draft202012Validator.check_schema(proposal.output_schema)
            from hive.capability_api import register_candidate

            return register_candidate(self.store, principal, proposal, BUILTINS, task=task)
        raise ToolError(f"Unsupported capability {name}")

    def _dispatch_coding(self, principal, task, name, arguments, operation_key):
        if name == "coding.run":
            source = self.coding.from_workspace(principal, task, arguments["repository"], operation_key)
            provider_id = task.get("provider_id")
            if not provider_id:
                providers = [item for item in self.store.query("providers", principal, limit=1000) if item.get("enabled", True)]
                if not providers:
                    raise ToolError("编码执行需要当前可见的模型连接。")
                provider_id = min(providers, key=lambda item: (-item.get("priority", 0), item["id"]))["id"]
            request = {"repository_id": source["id"], "goal": arguments["goal"], "grant_id": task["grant_id"],
                       "provider_id": provider_id, "phase": arguments.get("phase", "run"),
                       "plan": arguments.get("plan"), "setup_commands": arguments.get("setup_commands", [])}
            if task.get("execution_engine") == "assistant":
                session = self.store.get("assistant_sessions", task["assistant_session_id"], principal)
                return self.coding.create(principal, request, task["id"] + ":" + operation_key, assistant_session=session)
            return self.coding.create(principal, request, task["id"] + ":" + operation_key, task=task)
        run = self.coding._owned(principal, "coding_runs", arguments["run_id"])
        if run["task_id"] != task["id"] and run.get("origin_task_id") != task["id"]:
            raise ToolError("编码任务不属于当前工蜂。")
        if name == "coding.status":
            return self.coding.get(principal, run["id"])
        return self.coding.cancel(principal, run["id"], arguments.get("reason", "工蜂停止编码执行"))

    def _dispatch_desktop(self, principal, task, name, arguments, operation_key):
        service = getattr(self.store, "_assistant_service", None)
        manager = getattr(service, "desktops", None) if service else None
        session_id = task.get("assistant_session_id")
        if not manager or not session_id:
            raise ToolError("此任务没有数字助理执行电脑上下文。")
        service.get_session(principal, session_id)
        action = arguments["action"]
        identifier = arguments.get("desktop_id")
        if name == "assistant.desktop" and action == "create":
            return manager.create(principal, {"session_id": session_id, "task_id": task["id"]}, operation_key)
        if not identifier:
            raise ToolError("请先创建或指定执行电脑。")
        desktop = manager.get(principal, identifier)
        if desktop["session_id"] != session_id or desktop.get("task_id") not in {None, task["id"]}:
            raise ToolError("执行电脑不属于当前任务或会话。")
        if action == "status":
            return desktop
        if action == "close":
            return manager.close(principal, identifier)
        result = manager.command(principal, identifier, {"action": action, "arguments": arguments.get("arguments", {})}, operation_key)
        if action == "screen.capture" and result.get("result", {}).get("data_base64"):
            import base64
            image_result = result["result"]
            raw = base64.b64decode(image_result["data_base64"], validate=True)
            relative = "screenshots/" + result["id"] + ".png"
            target = long_path(self.scoped_path(task, relative))
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(raw)
            return {**result, "result": {"path": relative,
                                          "mime_type": "image/png", "bytes": len(raw),
                                          "sha256": hashlib.sha256(raw).hexdigest()}}
        return result

    def credential_headers(self, principal, grant, credential_id):
        if not credential_id:
            return {}
        if self.vault is None:
            raise ToolError("Credential vault is unavailable")
        if credential_id not in grant.get("credential_ids", []) and "*" not in grant.get(
            "credential_ids", []
        ):
            raise ToolError("Credential is outside the task authorization")
        credential = self.store.get("credentials", credential_id, principal)
        return json.loads(self.vault.open(credential["encrypted_headers"]))

    def read_receipt(self, task, receipt):
        raw = long_path(self.scoped_path(task, receipt["pointer"])).read_bytes()
        if hashlib.sha256(raw).hexdigest() != receipt.get("sha256"):
            raise ToolError("Archived evidence failed its SHA-256 integrity check")
        return raw.decode("utf-8")

    async def public_dns(self, hostname):
        cached = self.public_dns_cache.get(hostname)
        if cached and cached[0] > time.time():
            return cached[1]
        # Some local network proxies return benchmark-range synthetic DNS addresses.
        # Resolve the real public destination over authenticated HTTPS instead of
        # disabling the private-network boundary for those synthetic addresses.
        async with httpx.AsyncClient(timeout=8, trust_env=False) as client:
            response = await client.get("https://dns.google/resolve", params={"name": hostname, "type": "A"})
            response.raise_for_status()
            addresses = [
                answer["data"] for answer in response.json().get("Answer", []) if answer.get("type") == 1
            ]
        if not addresses or any(not ipaddress.ip_address(address).is_global for address in addresses):
            raise ToolError("Public DNS did not confirm a public destination")
        self.public_dns_cache[hostname] = (time.time() + 60, addresses)
        return addresses

    async def checked_ip(self, hostname, port, allow_private=False):
        addresses = await asyncio.to_thread(socket.getaddrinfo, hostname, port, type=socket.SOCK_STREAM)
        if not addresses:
            raise ToolError("The destination has no resolved addresses")
        resolved = [item[4][0] for item in addresses]
        try:
            ipaddress.ip_address(hostname)
            literal = True
        except ValueError:
            literal = False
        if (
            not allow_private
            and not literal
            and all(
                ipaddress.ip_address(address) in ipaddress.ip_network("198.18.0.0/15") for address in resolved
            )
        ):
            resolved = await self.public_dns(hostname)
        if not allow_private and any(not ipaddress.ip_address(address).is_global for address in resolved):
            raise ToolError("Private network access requires explicit authorization")
        return next(
            (address for address in resolved if ipaddress.ip_address(address).version == 4), resolved[0]
        )

    async def request(
        self,
        grant,
        url,
        method,
        body,
        operation_key,
        headers=None,
        destination=None,
        public_read=False,
        raw=False,
        redirects=0,
    ):
        parsed = urlparse(url)
        hostname = parsed.hostname or ""
        if (
            parsed.scheme not in ("http", "https")
            or parsed.username is not None
            or parsed.password is not None
        ):
            raise ToolError("HTTP capability requires a plain HTTP(S) URL")
        if public_read and (method.upper() != "GET" or body is not None or headers):
            raise ToolError("Public web reading cannot send credentials or write requests")
        if not public_read and not any(host_matches(hostname, domain) for domain in grant.get("domains", [])):
            raise ToolError(f"Host {hostname} is outside the authorization")
        port = parsed.port or (443 if parsed.scheme == "https" else 80)
        address = await self.checked_ip(
            hostname, port, not public_read and grant.get("allow_private_network", False)
        )
        # Connect to the checked address. Preserve HTTP authority and TLS certificate identity.
        pinned_url = httpx.URL(url).copy_with(host=address)
        async with (
            httpx.AsyncClient(timeout=30, follow_redirects=False, trust_env=False) as client,
            client.stream(
                method.upper(),
                pinned_url,
                json=body if body is not None else None,
                headers={**(headers or {}), "Idempotency-Key": operation_key, "Host": parsed.netloc},
                extensions={"sni_hostname": hostname},
            ) as response,
        ):
            if public_read and response.is_redirect:
                if redirects >= 5 or not response.headers.get("location"):
                    raise ToolError("Public page exceeded its redirect limit")
                return await self.request(
                    grant,
                    urljoin(url, response.headers["location"]),
                    "GET",
                    None,
                    operation_key,
                    public_read=True,
                    raw=raw,
                    redirects=redirects + 1,
                )
            if destination is not None:
                response.raise_for_status()
                destination.parent.mkdir(parents=True, exist_ok=True)
                temporary = destination.parent / f".download-{uuid.uuid4().hex}"
                digest, size = hashlib.sha256(), 0
                try:
                    with temporary.open("xb") as stream:
                        async for chunk in response.aiter_bytes(chunk_size=65536):
                            size += len(chunk)
                            if size > grant.get("max_download_bytes", 100_000_000):
                                raise ToolError("Download exceeded the authorization size budget")
                            digest.update(chunk)
                            await asyncio.to_thread(stream.write, chunk)
                    await asyncio.to_thread(temporary.replace, destination)
                finally:
                    temporary.unlink(missing_ok=True)
                return {
                    "status": response.status_code,
                    "url": url,
                    "bytes": size,
                    "sha256": digest.hexdigest(),
                    "file_name": destination.name,
                }
            content = bytearray()
            async for chunk in response.aiter_bytes():
                content.extend(chunk)
                if len(content) > 5_000_000:
                    raise ToolError("HTTP response exceeds 5 MB")
            response.raise_for_status()
            if raw:
                return {
                    "status": response.status_code,
                    "url": url,
                    "content_bytes": bytes(content),
                    "content_type": response.headers.get("content-type", "text/plain"),
                }
            return {
                "status": response.status_code,
                "url": url,
                "content": bytes(content).decode("utf-8", errors="replace"),
            }

    async def run_python(self, task, code, arguments=None):
        if not shutil.which("docker"):
            raise ToolError("Docker is required for isolated Python execution")
        run_id = hashlib.sha256(f"{time.time_ns()}".encode()).hexdigest()[:16]
        directory = self.workspace(task) / ".executions" / run_id
        directory.mkdir(parents=True)
        (directory / "main.py").write_text(code, encoding="utf-8")
        (directory / "input.json").write_text(json.dumps(arguments or {}), encoding="utf-8")
        output = await self.run_container(task, ["python", "-I", "/work/main.py"], directory, run_id)
        if output["returncode"]:
            raise ToolError(output["stderr"][:2000])
        try:
            return json.loads(output["stdout"])
        except ValueError:
            return {"stdout": output["stdout"], "stderr": output["stderr"]}

    async def run_container(self, task, command, directory=None, run_id=None):
        if not shutil.which("docker"):
            raise ToolError("Docker is required for isolated process execution")
        if not command or not all(isinstance(part, str) and part for part in command):
            raise ToolError("A command must contain nonempty argument strings")
        run_id = run_id or hashlib.sha256(f"{time.time_ns()}".encode()).hexdigest()[:16]
        container = f"hive-{run_id}"
        identity = f"{os.getuid()}:{os.getgid()}" if hasattr(os, "getuid") else "65534:65534"
        work_mount = ["-v", f"{directory}:/work:ro"] if directory else []
        process = await asyncio.create_subprocess_exec(
            "docker",
            "run",
            "--rm",
            "--pull=never",
            "--name",
            container,
            "--network",
            "none",
            "--read-only",
            "--cap-drop=ALL",
            "--security-opt=no-new-privileges",
            "--pids-limit",
            "64",
            "--memory",
            "256m",
            "--cpus",
            "1",
            "--user",
            identity,
            "--tmpfs",
            "/tmp:rw,noexec,nosuid,size=32m",
            *work_mount,
            "-v",
            f"{self.workspace(task)}:/workspace:rw",
            "-w",
            "/workspace",
            os.environ.get("HIVE_EXECUTOR_IMAGE", os.environ.get("HIVE_PYTHON_IMAGE", "python:3.12-slim")),
            *command,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        readers = [
            asyncio.create_task(self.read_bounded(process.stdout)),
            asyncio.create_task(self.read_bounded(process.stderr)),
        ]
        try:

            async def collect():
                output = await asyncio.gather(*readers)
                await process.wait()
                return output

            stdout, stderr = await asyncio.wait_for(collect(), timeout=60)
        except (TimeoutError, asyncio.CancelledError, ToolError):
            for reader in readers:
                reader.cancel()
            await asyncio.gather(*readers, return_exceptions=True)
            await self.stop_container(process, container)
            raise
        return {
            "returncode": process.returncode,
            "stdout": stdout.decode(errors="replace"),
            "stderr": stderr.decode(errors="replace"),
        }

    @staticmethod
    async def stop_container(process, container):
        # A failed daemon must not pin a cancelled worker indefinitely. Drain
        # remaining CLI output without retaining it or starting another reader.
        async def discard(stream):
            while await stream.read(65536):
                pass

        drains = [asyncio.create_task(discard(stream)) for stream in (process.stdout, process.stderr)]
        killer = None
        try:
            killer = await asyncio.wait_for(
                asyncio.create_subprocess_exec(
                    "docker",
                    "kill",
                    container,
                    stdout=asyncio.subprocess.DEVNULL,
                    stderr=asyncio.subprocess.DEVNULL,
                ),
                timeout=5,
            )
            await asyncio.wait_for(killer.wait(), timeout=5)
        except (TimeoutError, OSError):
            pass
        finally:
            for command in (killer, process):
                if command is not None and command.returncode is None:
                    try:
                        command.kill()
                    except ProcessLookupError:
                        pass
            waiters = [asyncio.create_task(command.wait()) for command in (killer, process) if command]
            try:
                await asyncio.wait_for(asyncio.gather(*waiters, *drains), timeout=5)
            except TimeoutError:
                pass

    @staticmethod
    async def read_bounded(stream, maximum=1_000_000):
        result = bytearray()
        while chunk := await stream.read(65536):
            result.extend(chunk)
            if len(result) > maximum:
                raise ToolError("Process output exceeded its 1 MB limit")
        return bytes(result)

    async def evaluate(self, principal, capability_id, task):
        from hive.enterprise.tool_capabilities import evaluation_candidate, protected_capability_task

        capability = self.store.get("capabilities", capability_id, principal)
        capability = evaluation_candidate(self.store, principal, task, capability)
        capability_id = capability["id"]
        self.store.update("capabilities", capability_id, principal, {})
        cases = capability.get("test_cases", [])
        if not cases:
            raise ToolError("At least one input and expected-output test case is required")
        self.authorized(principal, task, capability["name"])
        configuration_digest = hashlib.sha256(
            json.dumps(
                {
                    key: capability[key]
                    for key in (
                        "executor_kind",
                        "configuration",
                        "test_cases",
                        "input_schema",
                        "output_schema",
                    )
                },
                sort_keys=True,
            ).encode()
        ).hexdigest()
        results = []
        for index, case in enumerate(cases):
            current = self.store.get("capabilities", capability_id, principal)
            if current.get("status") == "revoked":
                raise ToolError("Capability was revoked during evaluation")
            if "input" not in case or "expected" not in case:
                raise ToolError("Each test case requires input and expected fields")
            validate(case["input"], capability["input_schema"])
            key = f"capability-test:{capability_id}:{configuration_digest}:{index}"
            receipt = await self.execute(
                principal, task, capability["name"], case["input"], key, candidate=capability
            )
            output = json.loads(self.read_receipt(task, receipt))
            validate(output, capability["output_schema"])
            results.append(
                {"passed": output == case["expected"], "expected": case["expected"], "actual": output}
            )
        passed = all(result["passed"] for result in results)
        receipt = self.archive(task, f"capability-{capability_id}-{capability['version']}", results)
        if protected_capability_task(self.store, principal, task) is None:
            principal = self.store.principal(principal.user_id)

        def publish(current):
            if current.get("status") == "revoked":
                return {}
            fingerprint = hashlib.sha256(
                json.dumps(
                    {
                        key: current[key]
                        for key in (
                            "executor_kind",
                            "configuration",
                            "test_cases",
                            "input_schema",
                            "output_schema",
                        )
                    },
                    sort_keys=True,
                ).encode()
            ).hexdigest()
            if fingerprint != configuration_digest:
                raise ToolError("Capability changed during evaluation; validate the new configuration")
            return {
                "status": "active" if passed else "candidate",
                "evaluations": results,
                "validation_receipt": receipt,
            }

        return self.store.mutate("capabilities", capability_id, principal, publish)
