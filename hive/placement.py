"""Checkpoint-only transfer of ordinary work within one trusted storage deployment."""

import json
import time

from hive.queries import SPECIALIST_ENGINES
from hive.store import AccessError, ConflictError

# A preference, not a second lease. A missing target must not strand work.
TRANSFER_WINDOW = 60


def public_workers(store):
    """Return live task consumers without paths, authentication data or user work."""
    return [
        {key: node[key] for key in ("worker_id", "capacity", "active_workers", "draining", "pool")}
        for node in store.worker_snapshots()
        if node.get("placement_protocol") == 1
    ]


def eligible(task):
    return (
        task.get("execution_engine") not in SPECIALIST_ENGINES
        and not task.get("security_project_id")
        and not task.get("enterprise_root_task_id")
        and not task.get("enterprise_delegation_id")
        and not task.get("enterprise_proposal_plan")
        and not task.get("enterprise_protection_protocol")
        and task.get("mode") != "colony"
        and task.get("pending_mode") != "colony"
    )


def check_target(task, worker_id, now):
    if (task.get("handoff_to") and task["handoff_to"] != worker_id
            and task.get("handoff_until", 0) > now):
        raise ConflictError("任务已指定下一次接管节点")


def request_handoff(store, principal, task_id, target, expected_version):
    if type(expected_version) is not int or expected_version < 1:
        raise ValueError("请提供当前任务版本")
    if not isinstance(target, str) or not target:
        raise ValueError("请选择有效工作节点")
    from hive.enterprise.tool_read_access import authority_mutation_guard

    with store._transaction() as c:
        actor = store._admit(c, principal)
        authority_mutation_guard(store, c, actor)
        current = store._get(c, "tasks", task_id, actor, write=True)
        if current["owner_id"] != actor.user_id or not eligible(current):
            raise AccessError("仅可转移本人有权执行的普通任务")
        if current["version"] != expected_version or current["status"] not in {"running", "queued"}:
            raise ConflictError("任务已变化，请刷新后重试")
        now = time.time()
        row = c.execute("SELECT metrics FROM runtime_nodes WHERE id=? AND expires_at>?", (target, now)).fetchone()
        if row is None:
            raise ConflictError("目标节点已离线")
        node = json.loads(row["metrics"])
        if getattr(store, "cluster", None):
            live = c.execute("""SELECT 1 FROM hive_members WHERE node_id=? AND generation=?
                               AND expires_at>EXTRACT(EPOCH FROM clock_timestamp()) FOR SHARE""",
                             (node.get("node_id"), node.get("node_generation"))).fetchone()
            if not live:
                raise ConflictError("接管节点的集群租约已失效")
        if (node.get("placement_protocol") != 1 or node.get("worker_id") != target
                or node.get("draining") is not False or node.get("pool") not in {"general", "tasks"}):
            raise ConflictError("目标节点当前不接收任务")
        if current.get("lease_owner") == target and current.get("lease_until", 0) > now:
            raise ConflictError("该节点已持有当前任务")
        # Never revoke a live lease. The existing turn may have an external effect
        # in flight. Heartbeats keep this preference alive until its checkpoint.
        saved = store._update(c, current, actor, {
            "handoff_to": target,
            "handoff_state": "requested",
            "handoff_until": max(now, current.get("lease_until") or 0) + TRANSFER_WINDOW,
        }, expected_version)
        return {"id": task_id, "version": saved["version"], "target": target,
                "state": "requested", "handoff_until": saved["handoff_until"]}
