"""Workflow graph validation and bounded, non-executable routing expressions."""
from __future__ import annotations

from .contracts import PlatformError
from .validation import compile_expression, evaluate

NODE_TYPES = {"start", "approval", "condition", "parallel", "join", "subprocess", "ai", "notify", "end"}
ASSIGNEES = {"user", "role", "position", "dept_head", "manager", "initiator", "field"}


def expression(source: str, scope: dict):
    return evaluate(source, scope)


def validate_definition(definition: dict, known: list[dict] | None = None) -> dict:
    errors, warnings = [], []
    nodes, edges = definition.get("nodes", []), definition.get("edges", [])
    if not isinstance(nodes, list) or not isinstance(edges, list) or len(nodes) > 200 or len(edges) > 1000:
        return {"errors": ["流程节点/连线格式或数量不正确"], "warnings": []}
    if any(not isinstance(n, dict) or not isinstance(n.get("id"), str) for n in nodes):
        return {"errors": ["节点必须具有字符串ID"], "warnings": []}
    if any(not isinstance(e, dict) for e in edges):
        return {"errors": ["连线格式不正确"], "warnings": []}
    by_id = {n["id"]: n for n in nodes}
    starts = [n for n in nodes if n.get("type") == "start"]
    if len(by_id) != len(nodes): errors.append("节点ID重复")
    if len(starts) != 1: errors.append("必须且只能有一个开始节点")
    if not any(n.get("type") == "end" for n in nodes): errors.append("至少需要一个结束节点")
    ids = [e.get("id") for e in edges]
    if len(set(ids)) != len(ids): errors.append("连线ID重复")
    if any(e.get("from") not in by_id or e.get("to") not in by_id for e in edges): errors.append("连线指向不存在节点")
    outgoing = {id_: [e for e in edges if e.get("from") == id_] for id_ in by_id}
    incoming = {id_: [e for e in edges if e.get("to") == id_] for id_ in by_id}
    for n in nodes:
        kind, id_ = n.get("type"), n["id"]
        out = outgoing[id_]
        if kind not in NODE_TYPES: errors.append(f"未知节点类型：{kind}")
        if kind != "end" and not out: errors.append(f"节点{id_}没有后续连线")
        if kind == "end" and out: errors.append(f"结束节点{id_}有后续连线")
        if kind not in {"end", "condition", "parallel"} and len(out) > 1: errors.append(f"节点{id_}需要显式并行网关")
        if kind == "approval" and (not isinstance(n.get("assignee"), dict) or n["assignee"].get("kind") not in ASSIGNEES): errors.append(f"审批节点{id_}缺少有效审批人")
        if kind == "approval" and n.get("mode", "any") not in {"any", "all", "sequential"}: errors.append(f"节点{id_}审批模式无效")
        for field in ("timeoutHours", "remindHours"):
            v = n.get(field)
            if v is not None and (isinstance(v, bool) or not isinstance(v, (int, float)) or v <= 0 or v > 87600): errors.append(f"节点{id_}的{field}无效")
        if kind == "approval" and not n.get("timeoutHours"): warnings.append(f"审批节点{id_}未设置超时")
        if n.get("rejectTo") and n["rejectTo"] not in by_id: errors.append(f"节点{id_}退回目标不存在")
        if kind == "condition":
            if len(out) < 2 or sum(bool(e.get("isDefault")) for e in out) != 1: errors.append(f"条件节点{id_}需要分支及唯一默认分支")
            for e in out:
                if not e.get("isDefault"):
                    try:
                        compile_expression(e.get("condition", ""))
                    except PlatformError:
                        errors.append(f"连线{e.get('id')}条件无效")
        if kind == "parallel" and len(out) < 2: errors.append(f"并行节点{id_}至少需要两条分支")
        if kind == "join" and len(incoming[id_]) < 2: errors.append(f"汇聚节点{id_}至少需要两条入线")
        if kind == "subprocess" and (not n.get("subprocess") or n["subprocess"] == definition.get("key")): errors.append(f"节点{id_}子流程无效或自调用")
    visiting, done = set(), set()
    def walk(id_):
        if id_ in visiting: return True
        if id_ in done: return False
        visiting.add(id_)
        cyclic = any(walk(e.get("to")) for e in outgoing.get(id_, []))
        visiting.remove(id_)
        done.add(id_)
        return cyclic
    if starts and walk(starts[0]["id"]): errors.append("流程连线存在环路，请使用显式退回目标")
    if len(done & by_id.keys()) != len(by_id): errors.append("流程存在不可达节点")
    # Require structured fork/join regions. Each branch must terminate at the same
    # join. The runtime counts distinct fork tokens, not static incoming edges.
    if not any("环路" in e for e in errors):
        def first_joins(id_, seen):
            if id_ in seen: return {None}
            n = by_id.get(id_, {})
            if n.get("type") == "join": return {id_}
            if n.get("type") == "end": return {None}
            result = set()
            for e in outgoing.get(id_, []): result |= first_joins(e.get("to"), seen | {id_})
            return result or {None}
        for n in nodes:
            if n.get("type") == "parallel":
                joins = [first_joins(e.get("to"), set()) for e in outgoing[n["id"]]]
                if not joins or any(len(j) != 1 or None in j for j in joins) or len(set.union(*joins)) != 1:
                    errors.append(f"并行节点{n['id']}各分支必须到达同一汇聚节点")
    known = known or []
    def calls(key, target, seen):
        if key == target: return True
        if key in seen: return False
        candidates = sorted([d for d in known if d.get("key") == key and d.get("status") == "published"], key=lambda d: d.get("version", 0), reverse=True)
        return bool(candidates and any(calls(n.get("subprocess"), target, seen | {key}) for n in candidates[0].get("nodes", []) if n.get("type") == "subprocess"))
    for n in nodes:
        if n.get("type") == "subprocess" and n.get("subprocess"):
            if not any(d.get("key") == n["subprocess"] and d.get("status") == "published" for d in known): errors.append(f"子流程{n['subprocess']}未发布")
            elif calls(n["subprocess"], definition.get("key"), set()): errors.append("子流程存在循环调用")
    return {"errors": errors, "warnings": warnings}

