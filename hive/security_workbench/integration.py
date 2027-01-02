"""Scope lookup shared by Hive tools, task reads and inherited memories."""

from __future__ import annotations

from hive.store import AccessError


def bound_root(store, principal, task, *, c=None):
    """Resolve server-written task bindings without invoking read hooks again."""
    if task is None:
        return None
    if c is None:
        with store._read_snapshot() as connection:
            return bound_root(store, principal, task, c=connection)
    current, visited = dict(task), set()
    while current:
        if current.get("security_project_id"):
            if (
                current.get("tenant_id") != principal.tenant_id
                or current.get("owner_id") != principal.user_id
            ):
                raise AccessError("安全任务属于另一个身份范围。")
            return current
        identifier = current.get("root_id") or current.get("parent_id")
        if not identifier or identifier == current.get("id"):
            return None
        if identifier in visited:
            raise AccessError("安全任务依赖存在循环。")
        visited.add(identifier)
        row = c.execute(
            "SELECT * FROM documents WHERE kind='tasks' AND id=? AND tenant_id=?",
            (identifier, principal.tenant_id),
        ).fetchone()
        if row is None:
            return None
        current = store._document(row)
    return None


def admit_tool(tools, principal, task, name):
    root = bound_root(tools.store, principal, task)
    if root is None:
        if name.startswith("security."):
            raise AccessError("安全工具需要绑定明确的安全测试运行。")
        return None
    service = getattr(tools.store, "_security_service", None)
    if service is None:
        raise AccessError("安全测试领域服务尚未加载。")
    service.admit_task(principal, task, tool=name)
    if not name.startswith("security."):
        raise AccessError("安全测试工蜂只能使用当前安全能力切片；不能用普通网络或命令工具绕过项目范围。")
    return root


def memory_compatible(store, c, principal, memory, task):
    """Keep raw task experience inside a currently admitted company/department."""
    target = bound_root(store, principal, task, c=c) if task else None
    sources = memory.get("source_task_ids") or [memory.get("source_task_id")]
    bindings = []
    for identifier in sources:
        if not identifier:
            continue
        row = c.execute(
            "SELECT * FROM documents WHERE kind='tasks' AND id=? AND tenant_id=?",
            (identifier, principal.tenant_id),
        ).fetchone()
        if row is not None:
            binding = bound_root(store, principal, store._document(row), c=c)
            if binding:
                bindings.append(binding)
    if not bindings and target is None:
        return True
    if target is None or not bindings:
        return False
    service = getattr(store, "_security_service", None)
    if service is None:
        return False
    try:
        target_project = service.project(principal, target["security_project_id"], c=c)
        namespace = _namespace(target_project)
        for binding in bindings:
            project = service.project(principal, binding["security_project_id"], c=c)
            if _namespace(project) != namespace:
                return False
        return True
    except (AccessError, ValueError):
        return False


def _namespace(project):
    context = project.get("context") or project.get("organization_context") or {}
    return (project["tenant_id"], project["owner_id"], context.get("company_id"), context.get("dept_id"))
