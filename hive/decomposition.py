"""Validate and publish one decision's ordinary child tasks as a single unit."""

import hashlib
import json
import time
import unicodedata

from hive.access import lock_key
from hive.access import authority_mutation_guard, require_task_read
from hive.models import TaskCreate, WorkflowCreate
from hive.store import AccessError, ConflictError
from hive.task_creation import initial_task_record


def _goal(value):
    text = unicodedata.normalize("NFKC", value).casefold()
    text = " ".join(text.replace("\u200b", "").split()).rstrip(".。!！?？").strip()
    if not text:
        raise ValueError("A subtask needs a goal.")
    return text


def _digest(data):
    value = json.dumps(data, sort_keys=True, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
    return hashlib.sha256(value.encode()).hexdigest()


def _work(record):
    # Titles are presentation, never a way to mint additional workers.
    return _digest([_goal(record["goal"]), record.get("output_schema", {"type": "object"}),
                    sorted(set(record.get("acceptance", []))), record.get("workflow_step"),
                    sorted(record.get("depends_on", [])), record.get("mode"), record.get("tool_scope")])


def _prepare(runtime, principal, task, children):
    if not children:
        raise ValueError("A decomposition batch needs at least one subtask.")
    if any(child.get("id") for child in children):
        WorkflowCreate(name="Subplan", steps=children)
    parent_scope = task.get("tool_scope")
    available = None
    batch = {}
    generation = task.get("goal_version", 1)
    for child in children:
        requested = child.get("tools")
        if requested is not None:
            requested = sorted(set(requested))
            if requested and available is None:
                available = {item["name"] for item in runtime.tools.available(principal, task)}
            if not set(requested).issubset(available or ()) or any("*" in name for name in requested):
                raise AccessError("Subtasks can only use specific tools available under the parent grant.")
        scope = parent_scope if requested is None else requested
        request = TaskCreate(
            title=child.get("title", child.get("id", "Subtask")), goal=child["goal"],
            mode="orchestrated" if task["mode"] == "orchestrated" else child.get("mode", "hive"),
            scope=task["scope"], priority=task.get("priority", 0), grant_id=task.get("grant_id"),
            provider_id=task.get("provider_id"), mcp_server_ids=task.get("mcp_server_ids"),
            knowledge_source_ids=task.get("knowledge_source_ids"), acceptance=child.get("acceptance", []),
            output_schema=child.get("output_schema", {"type": "object"}),
            token_budget=task["token_budget"], max_steps=task["max_steps"],
        )
        extra = {
            "parent_id": task["id"], "root_id": task.get("root_id") or task["id"],
            "workflow_step": child.get("id"), "depends_on": child.get("depends_on", []),
            "status": "waiting_dependencies" if child.get("depends_on") else "queued",
            "goal_version": generation, "parent_goal_version": generation, "parent_goal": task["goal"],
            "is_workflow_step": bool(child.get("id")),
        }
        if scope is not None:
            extra["tool_scope"] = scope
        _, record = initial_task_record(request, extra=extra)
        batch.setdefault(_work(record), record)
    return batch


def _ancestor_goals(store, c, principal, parent):
    seen, goals = set(), set()
    current = parent
    while True:
        if current["id"] in seen or current["owner_id"] != principal.user_id:
            raise AccessError("The parent task lineage is invalid or belongs to another user.")
        seen.add(current["id"])
        goals.add(_goal(current["goal"]))
        if not current.get("parent_id"):
            if current["id"] != (parent.get("root_id") or parent["id"]):
                raise AccessError("Root task ID does not match the parent chain.")
            return goals
        current = store._get(c, "tasks", current["parent_id"], principal)


def _admit_resources(store, c, principal, parent):
    if parent.get("grant_id"):
        grant = store._get(c, "grants", parent["grant_id"], principal)
        if grant.get("revoked") or (grant.get("expires_at") and grant["expires_at"] <= time.time()):
            raise AccessError("The parent task grant was revoked or expired.")
    if parent.get("provider_id"):
        store._get(c, "providers", parent["provider_id"], principal)
    for server_id in parent.get("mcp_server_ids") or []:
        store._get(c, "mcp_servers", server_id, principal)
    for source_id in parent.get("knowledge_source_ids") or []:
        source = store._get(c, "knowledge_sources", source_id, principal)
        if parent["scope"] == "team" and source["scope"] != "team":
            raise AccessError("Shared tasks can reference only shared knowledge sources")


def spawn_ordinary(runtime, principal, task, children):
    """Return False for domains with their own admission and task creation contracts."""
    if any(task.get(field) for field in ("security_project_id", "enterprise_delegation_id",
                                         "enterprise_protection_protocol", "fulfillment_plan_id")):
        return False
    store = runtime.store
    batch = _prepare(runtime, principal, task, children)
    with store._transaction() as c:
        authority_mutation_guard(store, c, principal)
        principal = store._admit(c, principal)
        store._check_guard(c, principal, {"task_id": task["id"], "lease_epoch": task["lease_epoch"]})
        parent = store._get(c, "tasks", task["id"], principal, write=True)
        if parent.get("lease_owner") and parent["lease_owner"] != runtime.worker_id:
            raise ConflictError("Only the node holding the parent lease can spawn work.")
        require_task_read(store, c, principal, parent["id"])
        if any(parent.get(key) != task.get(key) for key in (
            "owner_id", "root_id", "parent_id", "step", "goal", "goal_version", "policy_version",
            "grant_id", "provider_id", "scope", "tool_scope", "mode", "mcp_server_ids", "knowledge_source_ids",
            "max_steps", "token_budget", "priority", "assistant_api_format",
        )):
            raise ConflictError("The parent task changed. Decompose it again.")
        ancestors = _ancestor_goals(store, c, principal, parent)
        if any(_goal(record["goal"]) in ancestors for record in batch.values()):
            raise ValueError("A child must contribute a distinct subgoal, including from its ancestors")
        _admit_resources(store, c, principal, parent)
        generation = parent.get("goal_version", 1)
        prefix = f"{parent['id']}:{parent['step']}:{generation}:"
        existing, replay = set(), set()
        # The parent fence serializes competing batches, including differently ordered retries.
        rows = c.execute(
            "SELECT * FROM documents WHERE kind='tasks' AND tenant_id=? AND owner_id=? AND "
            + store._json_field("parent_id") + "=?",
            (principal.tenant_id, principal.user_id, store._query_argument(parent["id"], True)),
        )
        for row in rows:
            sibling = store._document(row)
            if sibling.get("parent_goal_version", 1) != generation or sibling.get("is_verifier"):
                continue
            key = sibling.get("spawn_fingerprint") or _work(sibling)
            if (sibling.get("spawn_key") or "").startswith(prefix):
                replay.add(key)
            existing.add(key)
        if replay:
            if not replay.issubset(batch) or not set(batch).issubset(existing):
                raise ConflictError("This step already submitted different subtasks.")
            return True
        fresh = [(key, record) for key, record in batch.items() if key not in existing]
        if not fresh:
            raise ValueError("Subtask already exists. Reuse the existing result or change its goal with revise.")
        for index, (fingerprint, record) in enumerate(fresh):
            record.update(spawn_key=prefix + str(index), spawn_fingerprint=fingerprint)
            identifier = hashlib.sha256(store._json(
                [principal.tenant_id, principal.user_id, "tasks", record["spawn_key"]]
            ).encode()).hexdigest()
            lock_key(store, c, identifier)
            store._create(c, "tasks", record, principal, parent["scope"], None, identifier)
        return True
