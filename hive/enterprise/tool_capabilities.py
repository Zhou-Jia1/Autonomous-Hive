"""Keep executable knowledge derived from protected tasks inside its universe."""
from hive.enterprise.records import stable_id
from hive.enterprise.tool_read_access import (
    MARKER,
    POINTER,
    ROOT_FIELD,
    protection_metadata,
    require_task_read,
)
from hive.store import AccessError


def capability_visible(store, user, task, capability):
    if not any(capability.get(key) is not None for key in (MARKER, POINTER, ROOT_FIELD)):
        return True
    if task is None or not capability.get("task_id"):
        return task is None
    with store._read_snapshot() as connection:
        current = require_task_read(store, connection, user, task["id"])
        source = require_task_read(store, connection, user, capability["task_id"])
        return bool(current and source and current["root_id"] == source["root_id"]
                    and current["delegation_id"] == source["delegation_id"])


def protected_capability_task(store, user, task):
    if task is None:
        return None
    with store._read_snapshot() as connection:
        if protection_metadata(store, connection, user.tenant_id, task["id"]) is None:
            return None
        meta = require_task_read(store, connection, user, task["id"])
        return {**store._get(connection, "tasks", task["id"], user), "_bridge_root_id": meta["root_id"]}


def task_capabilities(store, user, task, capabilities):
    rows = [item for item in capabilities if capability_visible(store, user, task, item)]
    if task is None:
        return rows
    local_names = {item["name"] for item in rows if item.get(MARKER)}
    return [item for item in rows if item.get(MARKER) or item["name"] not in local_names]


def evaluation_candidate(store, user, task, capability):
    if not capability_visible(store, user, task, capability):
        raise AccessError("此执行能力属于其他受保护业务任务。")
    protected = protected_capability_task(store, user, task)
    if not protected or capability.get(MARKER):
        return capability
    # Evaluating inside a private universe can capture private expected/actual
    # outputs. Never write those results back into a shared or global candidate.
    values = {key: value for key, value in capability.items() if key not in {
        "id", "kind", "tenant_id", "owner_id", "scope", "task_id", "version", "created_at", "updated_at",
        "evaluations", "validation_receipt", "status",
    }}
    digest = stable_id(capability["id"], capability["version"], protected["_bridge_root_id"])
    values.update(name=capability["name"], status="candidate", evaluations=[],
                  source_capability_id=capability["id"], source_capability_version=capability["version"])
    saved, _ = store.create_once("capabilities", values, user, "protected-evaluation:" + digest,
        scope="private", task_id=protected["id"], guard={"task_id": protected["id"],
        "lease_epoch": protected.get("lease_epoch", 0), "status": protected["status"]})
    return saved
