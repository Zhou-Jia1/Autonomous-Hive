"""A process cache cannot widen access to the private workers it adopted."""
from contextvars import ContextVar

from hive.enterprise.revenue_base import ReadProjection
from hive.store import AccessError, ConflictError, NotFoundError

_READING = ContextVar("prepared_process_read", default=())


def require_process_result_read(store, connection, user, process):
    from hive.enterprise.proposal_adoption import validate_publication_adoption
    from hive.enterprise.proposal_tasks import PROPOSAL_TASK_FIELDS
    from hive.enterprise.tool_read_access import _raw

    selections = process.get("prepared_ai_tasks", {})
    results = process.get("results", {})
    if not isinstance(selections, dict) or not isinstance(results, dict):
        raise AccessError("流程工蜂绑定不可完整核对。")
    references = dict(selections)
    for node, result in results.items():
        if isinstance(result, dict) and isinstance(result.get("task_id"), str):
            task = _raw(store, connection, "tasks", result["task_id"], user.tenant_id)
            if task is not None and any(key in task for key in PROPOSAL_TASK_FIELDS):
                if selections.get(node) != task["id"]:
                    raise AccessError("流程缓存的准备工蜂绑定已经变化。")
                references[node] = task["id"]
    if not references:
        return
    identity = (id(store), user.tenant_id, user.user_id, process["id"])
    if identity in _READING.get():
        return  # only this exact internal binding read; the outer closure still must pass
    token = _READING.set((*_READING.get(), identity))
    try:
        for node, identifier in references.items():
            if not isinstance(node, str) or not isinstance(identifier, str):
                raise AccessError("流程准备节点标识无效。")
            task = store._get(ReadProjection(connection), "tasks", identifier, user)
            binding = validate_publication_adoption(store, connection, user, task)
            if (binding is None or binding["process_id"] != process["id"] or binding["node_id"] != node
                    or task.get("enterprise_process_id") != process["id"]
                    or task.get("enterprise_process_node_id") != node
                    or process.get("proposal_adoption_ids", {}).get(node) != binding["id"]):
                raise AccessError("流程及实际准备工蜂的采用依据不一致。")
            result = results.get(node)
            if isinstance(result, dict) and result.get("task_id") != identifier:
                raise AccessError("流程缓存结果不属于原准备工蜂。")
    finally:
        _READING.reset(token)


def process_result_readable(store, connection, user, process):
    try:
        require_process_result_read(store, connection, user, process)
    except (AccessError, ConflictError, NotFoundError, KeyError, TypeError):
        return False
    return True
