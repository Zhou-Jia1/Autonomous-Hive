"""Read-only console identities for real task nodes, never executable agents."""

from __future__ import annotations

import hashlib
import time
from types import SimpleNamespace

from hive.work_screen import WorkScreen, _engine, _stage, _text


def current_tasks(store, actor):
    return WorkScreen(SimpleNamespace(store=store)).current_tasks(actor)


def root_ids(tasks):
    return {identifier: WorkScreen._root(identifier, tasks) for identifier in tasks}


def agent_id(tenant_id, task_id):
    # Native coding task ids can already be 64 characters. Never prefix them.
    digest = hashlib.sha256((tenant_id + "\0" + task_id).encode("utf-8")).hexdigest()
    return "native-" + digest[:48]


def title(task, limit=240):
    return _text(task.get("title") or task.get("goal") or "Worker node", limit)


def provenance(task, *, kind="native_task", root_id=None):
    return {"sourceKind": kind, "sourceTaskId": task["id"],
            "sourceRootTaskId": root_id or task.get("root_id") or task["id"],
            "sourceParentTaskId": task.get("parent_id"),
            "sourceEngine": _engine(task), "sourceStatus": str(task.get("status") or "queued")[:64]}


def project_agent(task, tenant_id, caste, *, root_id=None):
    now = time.time()
    status, stage = task.get("status", "queued"), _stage(task, now)
    if status == "running" and (task.get("lease_until") or 0) <= now:
        stage = "attention"
    state = ("paused" if status == "paused" else "blocked" if stage == "attention" else
             "waiting" if stage == "collaborating" else "acting" if stage == "running" else "idle")
    return {"id": agent_id(tenant_id, task["id"]), "name": title(task, 48),
            "caste": caste, "state": state, "taskId": task["id"],
            "load": 1.0 if state == "acting" else 0.0,
            "stats": {"done": int(status == "completed"), "failed": int(status == "failed"),
                      "tokens": max(0, task.get("tokens_used", 0) or 0)},
            **provenance(task, root_id=root_id)}
