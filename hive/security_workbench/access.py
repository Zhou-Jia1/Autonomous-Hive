"""Current security authority closure for generic task, artifact and event reads.

The hook uses only explicit tenant/owner raw queries, never Store.get, so installing
it in Store cannot recurse through project -> Store.get -> hook.
"""

import json

from hive.store import AccessError, ConflictError, NotFoundError

from .policy import current_grant, project_access, scope_digest
from .repository import EVIDENCE, REPORTS, RUNS, owned, raw, trusted_write


def _protected_task(document):
    return bool(
        document.get("security_project_id")
        or document.get("security_run_id")
        or document.get("engine") == "security"
        or document.get("execution_engine") == "security"
    )


def check_create(store, c, kind, data, actor, scope, task_id, document_id=None):
    protected = kind.startswith("security_") or (kind == "tasks" and _protected_task(data))
    parents = []
    if kind == "tasks":
        for identifier in {data.get("parent_id"), data.get("root_id")} - {None, document_id}:
            try:
                parent = raw(store, c, actor, "tasks", identifier)
                _, parent_protected = _project_id(store, c, actor, parent)
                protected = protected or parent_protected
                if parent_protected:
                    parents.append(parent)
            except NotFoundError:
                continue
    if kind == "memories":
        memory_project, memory_protected = _project_id(
            store, c, actor, {**data, "kind": kind, "task_id": task_id}
        )
        if memory_protected and not memory_project:
            raise AccessError("安全记忆的全部来源必须在相同组织上下文内且当前可读。")
        protected = protected or memory_protected
    if task_id:
        _, task_protected = _project_id(store, c, actor, {"kind": kind, "task_id": task_id})
        protected = protected or task_protected
    if protected and (not trusted_write(store) or scope != "private"):
        raise AccessError("安全对象及任务绑定只能由安全领域服务创建，且必须私有。")
    if kind == "tasks" and protected:
        _check_native_creation(store, c, actor, data, document_id, parents)
    elif (
        task_id
        and task_protected
        and kind != "memories"
        and not kind.startswith("security_")
        and not _fenced_model_audit(kind, data)
    ):
        _admit_positive_creation(store, c, actor, raw(store, c, actor, "tasks", task_id))


def _fenced_model_audit(kind, data):
    """Retaining an already received model bill is not permission to advance work."""
    if kind != "operations" or data.get("name") != "provider.request" or data.get("replay_safe") is not True:
        return False
    key = data.get("operation_key", "")
    return isinstance(key, str) and (
        (key.startswith("fenced-model:") and data.get("execution_outcome") == "retained_after_fence")
        or (key.startswith("model-error:") and data.get("status") == "failed")
    )


def _admit_positive_creation(store, c, actor, task):
    service = getattr(store, "_security_service", None)
    if service is None:
        raise AccessError("安全派生产物缺少当前领域服务。")
    project_id, protected = _project_id(store, c, actor, task)
    if not protected or not project_id:
        raise AccessError("安全派生产物缺少有效的来源项目。")
    binding, seen = task, set()
    while not binding.get("security_run_id"):
        identifier = binding.get("root_id") if binding.get("root_id") != binding.get("id") else None
        identifier = identifier or binding.get("parent_id")
        if not identifier or identifier in seen:
            raise AccessError("安全派生产物缺少有效的来源运行。")
        seen.add(identifier)
        binding = raw(store, c, actor, "tasks", identifier)
    service.repo.lock(c, actor, "project:" + project_id)
    service.repo.lock(c, actor, "run:" + binding["security_run_id"])
    context = service.admit_task(actor, task, c=c)
    if context is None:
        raise AccessError("安全派生产物不能脱离来源运行。")
    run = context["run"]
    root = owned(store, c, actor, "tasks", run["task_id"])
    if run["status"] != "running" or root["status"] != "running":
        raise ConflictError("安全运行或正式根任务未在执行，不能创建正向派生产物。")
    return context


def _check_native_creation(store, c, actor, data, document_id, parents):
    service = getattr(store, "_security_service", None)
    if service is None:
        raise AccessError("安全任务创建缺少当前领域服务。")
    if parents:
        contexts = [_admit_positive_creation(store, c, actor, parent) for parent in parents]
        run = contexts[0]["run"]
        if any(context["run"]["id"] != run["id"] for context in contexts):
            raise AccessError("安全子任务的父任务与根任务必须属于同一次运行。")
        expected = {
            "security_project_id": run["project_id"],
            "security_run_id": run["id"],
            "security_generation": run["generation"],
            "security_scope_digest": run["scope_digest"],
            "root_id": run["task_id"],
        }
        if any(data.get(field) != value for field, value in expected.items()):
            raise ConflictError("安全子任务不能伪造或继承旧运行代际、范围与根任务。")
        if not data.get("parent_id") or data["parent_id"] not in {parent["id"] for parent in parents}:
            raise AccessError("安全子任务必须绑定当前可执行的真实父任务。")
        return
    # The native domain creates the real root before its run document in the
    # same transaction. Only that exact, private initial root can bootstrap.
    if (
        not document_id
        or data.get("root_id") != document_id
        or data.get("parent_id")
        or data.get("engine") != "security"
        or data.get("execution_engine") != "security"
        or data.get("security_generation") != 1
    ):
        raise AccessError("安全根任务只能由领域创建，子任务必须绑定真实父运行。")
    try:
        raw(store, c, actor, RUNS, data.get("security_run_id"))
    except NotFoundError:
        pass
    else:
        raise ConflictError("安全运行已存在，不能附加另一个根任务。")
    project = project_access(store, c, actor, data.get("security_project_id"), execute=True)
    grant = current_grant(store, c, actor, project["grant_id"], execute=True)
    expected = scope_digest(project, grant)
    if data.get("security_scope_digest") != expected or data.get("grant_id") != project["grant_id"]:
        raise AccessError("初始安全根任务必须绑定当前项目授权与范围快照。")


def check_update(store, c, document, actor, changes, scope):
    kind = document["kind"]
    if kind in {
        EVIDENCE,
        REPORTS,
        "security_regression_snapshots",
        "security_deployment_assessments",
        "security_regression_comparisons",
        "security_verification_results",
        "security_knowledge_reviews",
        "security_intelligence_imports",
        "security_intelligence_history",
        "security_intelligence_matches",
    }:
        raise AccessError("证据和报告不可修改；请保存新的独立记录。")
    protected = kind.startswith("security_") or (
        kind == "tasks" and (_protected_task(document) or _protected_task(changes))
    )
    _, ancestry_protected = _project_id(store, c, actor, document)
    protected = protected or ancestry_protected
    if kind == "memories":
        candidate_project, candidate_protected = _project_id(store, c, actor, {**document, **changes})
        if (candidate_protected and not candidate_project) or (
            ancestry_protected and not candidate_protected
        ):
            raise AccessError("安全记忆不能添加当前不可读或跨组织上下文的来源。")
        protected = protected or candidate_protected
    if protected and (not trusted_write(store) or scope != "private"):
        raise AccessError("安全对象只能由当前安全领域服务修改。")
    if kind == "tasks" and _protected_task(document):
        for field in (
            "security_project_id",
            "security_run_id",
            "security_scope_digest",
            "scope_digest",
            "root_id",
        ):
            if field in changes and field in document and changes[field] != document[field]:
                raise AccessError("已有安全任务不能替换来源项目、范围或根任务绑定。")


def check_delete(store, c, actor, document):
    _, protected = _project_id(store, c, actor, document)
    if protected or document.get("kind", "").startswith("security_"):
        raise AccessError("安全审计记录不支持通用删除；项目可归档，原始证据与回执必须保留。")


def _project_id(store, c, actor, doc):
    if doc.get("kind") == "security_projects":
        return doc["id"], True
    if doc.get("kind", "").startswith("security_"):
        return doc.get("project_id"), True
    if doc.get("kind") == "memories":
        project_id, protected = _memory_binding(store, c, actor, doc)
        if protected:
            return project_id, protected
    direct = doc.get("security_project_id")
    task_id = doc.get("id") if doc.get("kind") == "tasks" else doc.get("task_id")
    seen = set()
    while task_id:
        if task_id in seen:
            return None, True
        seen.add(task_id)
        try:
            task = raw(store, c, actor, "tasks", task_id)
        except NotFoundError:
            return (None, True) if direct else (None, False)
        if task["owner_id"] != actor.user_id and (
            direct or task.get("security_project_id") or task.get("engine") == "security"
        ):
            return None, True
        if task.get("security_project_id"):
            if direct and direct != task["security_project_id"]:
                return None, True
            direct = task["security_project_id"]
        next_id = task.get("root_id") if task.get("root_id") != task_id else None
        next_id = next_id or task.get("parent_id")
        if task.get("engine") == "security" and not direct:
            return None, True
        task_id = next_id
    return direct, bool(direct)


def _memory_binding(store, c, actor, document):
    """Legacy task_id-less memories retain the entire source authority closure."""
    values = document.get("source_task_ids") or []
    malformed = not isinstance(values, list)
    identifiers = list(values) if isinstance(values, (list, dict)) else [values]
    if document.get("source_task_id"):
        identifiers.append(document["source_task_id"])
    if document.get("task_id"):
        identifiers.append(document["task_id"])
    if not identifiers:
        return None, False
    malformed = malformed or any(not isinstance(identifier, str) for identifier in identifiers)
    identifiers = list(dict.fromkeys(identifier for identifier in identifiers if isinstance(identifier, str)))
    sources = []
    # Discovery is tenant-explicit and bounded per statement, never truncated.
    # Missing legacy IDs alone cannot turn ordinary experience into protected data.
    for offset in range(0, len(identifiers), 400):
        batch = identifiers[offset : offset + 400]
        placeholders = ",".join("?" for _ in batch)
        sources.extend(
            store._document(row)
            for row in c.execute(
                "SELECT * FROM documents WHERE kind='tasks' AND tenant_id=? AND id IN (" + placeholders + ")",
                (actor.tenant_id, *batch),
            )
        )
    bindings, protected = [], False
    missing = len(sources) != len(identifiers)
    for source in sources:
        try:
            project_id, source_protected = _project_id(store, c, actor, source)
            protected = protected or source_protected
            missing = missing or (source_protected and not project_id)
            if project_id:
                bindings.append(project_id)
        except (AccessError, NotFoundError):
            missing = True
    if not protected:
        return None, False
    if missing or malformed or not bindings:
        return None, True
    namespaces = set()
    try:
        for source in sources:
            # A task read does not recurse to this memory; it checks its own current
            # assistant/business authority as well as the raw security ancestry.
            store._get(c, "tasks", source["id"], actor)
        for project_id in set(bindings):
            project = project_access(store, c, actor, project_id)
            context = project.get("context") or {}
            namespaces.add(
                (project["tenant_id"], project["owner_id"], context.get("company_id"), context.get("dept_id"))
            )
        if len(namespaces) != 1:
            return None, True
    except (AccessError, ConflictError, NotFoundError, ValueError):
        return None, True
    return bindings[0], True


def readable(store, c, actor, doc):
    """None leaves ordinary work alone; False denies protected work everywhere."""
    doc = dict(doc)
    try:
        if "data" in doc and "kind" in doc and "id" in doc:
            doc = store._document(doc)
        if doc.get("kind") == "security_credentials" and not trusted_write(store):
            return False
        project_id, protected = _project_id(store, c, actor, doc)
        if not protected:
            return None
        if not project_id:
            return False
        if doc.get("tenant_id", actor.tenant_id) != actor.tenant_id:
            return False
        if "owner_id" in doc and doc["owner_id"] != actor.user_id:
            return False
        project = project_access(store, c, actor, project_id)
        if doc.get("kind") == "security_deployment_assessments":
            current_grant(store, c, actor, project["grant_id"])
        return True
    except (AccessError, ConflictError, NotFoundError, ValueError, KeyError, TypeError):
        return False


def event_readable(store, c, actor, row):
    if row["source_kind"] and row["source_kind"].startswith("security_"):
        try:
            payload = json.loads(row["payload"])
            project_id = (
                row["source_id"] if row["source_kind"] == "security_projects" else payload.get("project_id")
            )
            if not project_id:
                doc = raw(store, c, actor, row["source_kind"], row["source_id"])
                project_id = doc.get("project_id")
            return readable(
                store,
                c,
                actor,
                {
                    "kind": "security_events",
                    "project_id": project_id,
                    "tenant_id": row["tenant_id"],
                    "owner_id": row["owner_id"],
                },
            )
        except (ValueError, NotFoundError, AccessError):
            return False
    return readable(store, c, actor, {"task_id": row["task_id"]}) if row["task_id"] else None
