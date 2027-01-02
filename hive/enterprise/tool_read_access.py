"""Current access to a protected task universe, separate from execution leases.

Raw helpers only resolve identity/lineage and return no business payload. The
reentrant scope is restricted to exact internal evidence documents in one check.
"""
import math
import time
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime

from hive.transaction_primitives import COLUMNS
from hive.enterprise.tool_delegations import DELEGATIONS, PROTECTION_PROTOCOL, PROTOCOL, RESOURCE_BINDINGS
from hive.identity import active_principal
from hive.store import AccessError, ConflictError, NotFoundError

ROOT_FIELD = "enterprise_root_task_id"
POINTER = "enterprise_delegation_id"
MARKER = "enterprise_protection_protocol"
TAG_FIELDS = frozenset({ROOT_FIELD, POINTER, MARKER})
PROPOSAL_TASK_IMMUTABLE = frozenset({"enterprise_proposal_plan", "enterprise_proposal_plan_digest",
    "enterprise_proposal_prepare_protocol", "enterprise_proposal_request_fingerprint"})
EVENT_TAG = "_enterprise_task_protection"
_CHECKING = ContextVar("enterprise_read_check", default=())
_CONTROL = ContextVar("enterprise_delegation_control", default=None)


def authority_mutation_guard(store, connection, user):
    """Transaction-entry fence only; caller still performs its actual admission.

    Call before user/document/domain row locks, even when no delegation exists.
    Identity removal already holding membership EXCLUSIVE needs no reverse lock.
    """
    authority_mutation_guard_for_tenant(store,connection,user.tenant_id)


def authority_mutation_guard_for_tenant(store, connection, tenant_id):
    from hive.enterprise.tool_invocation import authority_guard
    from hive.identity import membership_guard
    membership_guard(store,connection,tenant_id)
    authority_guard(store,connection,tenant_id,"",exclusive=True)


def authority_admission_guard(store, connection, tenant_id):
    """Agent business entry before current_user(lock=True) or any domain lock."""
    from hive.enterprise.tool_invocation import authority_guard
    from hive.identity import membership_guard
    membership_guard(store,connection,tenant_id)
    authority_guard(store,connection,tenant_id,"",exclusive=False)


def _raw(store, c, kind, identifier, tenant_id):
    row = c.execute(f"SELECT {COLUMNS} FROM documents WHERE kind=? AND id=? AND tenant_id=?",
                    (kind, identifier, tenant_id)).fetchone()
    return store._document(row) if row else None


def _lineage(store, c, task_id, tenant_id):
    nodes, seen, current = [], set(), task_id
    while current:
        if current in seen:
            raise AccessError("任务保护链不完整。")
        seen.add(current)
        task = _raw(store, c, "tasks", current, tenant_id)
        if task is None:
            return nodes, None
        nodes.append(task)
        current = task.get("parent_id")
    return nodes, nodes[-1] if nodes else None


def _predates_binding(store,c,document,delegation):
    try:
        created = datetime.fromisoformat(document["created_at"])
        issued = datetime.fromisoformat(delegation["issued_at"])
        eligible = (created.tzinfo is not None and issued.tzinfo is not None and created <= issued
                    and not any(document.get(key) is not None for key in TAG_FIELDS))
        if not eligible:return False
        # Append-only server event metadata remembers an explicit promotion.
        # Stripping the document tags later cannot restore the legacy exception.
        import json
        for row in c.execute("SELECT payload FROM events WHERE tenant_id=? AND source_kind=? AND source_id=?",
                             (document["tenant_id"],document["kind"],document["id"])):
            if EVENT_TAG in json.loads(row["payload"]):return False
        return True
    except (KeyError,TypeError,ValueError):
        return False


def protection_metadata(store, c, tenant_id, task_id):
    """Trusted linkage only. Never returns goal, receipt, arguments or source data."""
    nodes, root = _lineage(store, c, task_id, tenant_id)
    candidates = {task_id}
    candidates.update(n.get("root_id") or n["id"] for n in nodes)
    if root:
        candidates.add(root["id"])
    rows = []
    for candidate in sorted(candidates):
        rows.extend(c.execute(f"SELECT {COLUMNS} FROM documents WHERE kind=? AND tenant_id=? AND "
                              + store._json_text_field("root_task_id") + "=?",
                              (DELEGATIONS, tenant_id, candidate)))
    delegates = {row["id"]: store._document(row) for row in rows}
    tagged = any(n.get(MARKER) is not None or n.get(POINTER) is not None for n in nodes)
    if not tagged and not delegates:
        return None
    if root is None or len(delegates) != 1:
        raise AccessError("任务保护依据不可用。")
    delegation = next(iter(delegates.values()))
    if delegation.get("root_task_id") != root["id"]:
        raise AccessError("任务保护主链不一致。")
    for node in nodes:
        marked = (node.get(MARKER) == PROTECTION_PROTOCOL and node.get(POINTER) == delegation["id"]
                  and node.get(ROOT_FIELD) == root["id"])
        legacy_child = node["id"] != root["id"] and _predates_binding(store,c,node,delegation)
        if ((not marked and not legacy_child) or node["scope"] != "private" or node["owner_id"] != root["owner_id"]
                or (node.get("root_id") is not None and node["root_id"] != root["id"])):
            raise AccessError("任务保护标记不能缺失、变更或扩大。")
    return {"root_id": root["id"], "delegation_id": delegation["id"], "owner_id": root["owner_id"],
            "protocol": PROTECTION_PROTOCOL, "tenant_id": tenant_id}


def _reentrant(store, user, document):
    identity = (id(store), user.tenant_id, user.user_id)
    return any(entry[0] == identity and (document["kind"], document["id"]) in entry[1]
               for entry in _CHECKING.get())


def require_task_read(store, c, user, task_id):
    """Authorize history in any task state; current permission is still required."""
    meta = protection_metadata(store, c, user.tenant_id, task_id)
    if meta is None:
        return None
    user = active_principal(store, c, user)
    root = _raw(store, c, "tasks", meta["root_id"], user.tenant_id)
    delegation = _raw(store, c, DELEGATIONS, meta["delegation_id"], user.tenant_id)
    if (root is None or delegation is None or user.user_id != meta["owner_id"]
            or delegation.get("protocol") != PROTOCOL or delegation["owner_id"] != user.user_id
            or delegation["scope"] != "private" or delegation["task_id"] != root["id"]
            or delegation.get("owner_user_id") != user.user_id
            or delegation.get("owner_identity_version") != user.identity_version
            or delegation.get("revoked") or delegation.get("task_goal_version") != root.get("goal_version", 1)
            or delegation.get("grant_id") != root.get("grant_id")
            or (delegation.get("expires_at") is not None and delegation["expires_at"] <= time.time())):
        raise AccessError("此任务业务资料当前不可读取。")
    nodes, _ = _lineage(store, c, task_id, user.tenant_id)
    for index, node in enumerate(nodes):
        if node.get("grant_id") != delegation["grant_id"]:
            raise AccessError("任务授权绑定已经变化。")
        if index + 1 < len(nodes) and (
                not delegation.get("allow_descendants")
                or node.get("parent_goal_version") != nodes[index+1].get("goal_version", 1)):
            raise AccessError("任务子树授权或目标代际已经变化。")
    bindings = [store._document(row) for row in c.execute(
        f"SELECT {COLUMNS} FROM documents WHERE kind=? AND tenant_id=? AND task_id=?",
        (RESOURCE_BINDINGS, user.tenant_id, root["id"]))]
    allowed = {(DELEGATIONS, delegation["id"])}
    for bound in bindings:
        if bound.get("delegation_id") != delegation["id"]:
            raise AccessError("任务派生来源绑定不一致。")
        allowed.add((RESOURCE_BINDINGS, bound["id"]))
        allowed.add(("enterprise_tool_intents", bound.get("intent_id")))
    token = _CHECKING.set((*_CHECKING.get(), ((id(store), user.tenant_id, user.user_id), frozenset(allowed))))
    try:
        from hive.enterprise.tool_delegations import EnterpriseDelegationService
        from hive.enterprise.tool_intents import EnterpriseToolIntents
        intents = EnterpriseToolIntents(store)
        service = EnterpriseDelegationService(store, derived_source_validator=intents.validate_derived_source)
        service._grant(c, user, root, delegation.get("tool_names", []))
        service._bindings(c, user, delegation["resource_bindings"])
        if delegation.get("review_binding"):
            current = service._review(c, user, delegation["review_binding"]["id"], delegation["source_scope"])
            if current != delegation["review_binding"]:
                raise AccessError("任务固定审核依据已经变化。")
        for binding in bindings:
            service._derived_source(c, user, delegation, binding["resource_id"])
        if any(key in root for key in PROPOSAL_TASK_IMMUTABLE):
            from hive.enterprise.proposal_tasks import require_prepared_task_read

            require_prepared_task_read(store, c, user, root, delegation)
    except (KeyError, TypeError, ValueError):
        raise AccessError("此任务业务资料当前不可读取。") from None
    finally:
        _CHECKING.reset(token)
    return {**meta, "root_task_id": meta["root_id"], "owner_identity_version": delegation["owner_identity_version"],
            "root": root, "delegation": delegation, "user": user}


def document_readable(store, c, user, document):
    if user is None:
        return True  # trusted runtime enumeration is not a public data interface
    if document.get("kind") == "enterprise_processes":
        from hive.enterprise.proposal_process_reads import process_result_readable

        if not process_result_readable(store, c, user, document):
            return False
    control = _CONTROL.get()
    if (document.get("kind") == DELEGATIONS and document.get("owner_id") == user.user_id and control
            and control[:3] == (id(store),user.tenant_id,user.user_id)
            and document.get("task_id") == control[3] and (control[4] is None or document["id"] == control[4])):
        return True
    if "kind" in document and "id" in document and _reentrant(store, user, document):
        return True  # original Store owner/parent ACL still applies separately
    task_id = document.get("id") if document.get("kind") == "tasks" else document.get("task_id")
    task_id = task_id or document.get(ROOT_FIELD)
    if task_id is None:
        return not any(document.get(key) is not None for key in TAG_FIELDS)
    try:
        meta = require_task_read(store, c, user, task_id)
        if meta is None:
            return not any(document.get(key) is not None for key in TAG_FIELDS)
        if (document.get("kind") != "tasks" and any(document.get(key) != value for key, value in {
                ROOT_FIELD: meta["root_id"], POINTER: meta["delegation_id"], MARKER: PROTECTION_PROTOCOL}.items())
                and (document.get("scope") != "private" or document.get("owner_id") != user.user_id
                     or not _predates_binding(store,c,document,meta["delegation"]))):
            raise AccessError("派生记录的任务保护标记不一致。")
        return True
    except (AccessError, ConflictError, NotFoundError):
        return False


def control_metadata(store, c, user, task_id):
    """Authenticated owner control only; never a tool or a full task data read."""
    from hive.enterprise.tool_invocation import require_user_control
    require_user_control()
    user = active_principal(store, c, user)
    task = _raw(store, c, "tasks", task_id, user.tenant_id)
    if task is None:
        raise NotFoundError("任务不可用。")
    if task["owner_id"] != user.user_id:
        raise AccessError("仅当前任务本人可查看控制状态。")
    keys = {"id", "status", "mode", "root_id", "parent_id", "version", "lease_epoch", "goal_version",
            "policy_version", "enterprise_proposal_prepare_protocol", "enterprise_proposal_control_epoch",
            ROOT_FIELD, POINTER, MARKER}
    return {key: task[key] for key in keys if key in task}


@contextmanager
def delegation_control_scope(store, user, *, delegation_id=None, root_task_id=None):
    from hive.enterprise.tool_invocation import require_user_control
    require_user_control()
    if delegation_id is None and root_task_id is None:
        raise AccessError("控制读取须明确原委托或主任务。")
    with store._connect() as connection:
        user = active_principal(store,connection,user)
        if delegation_id:
            delegation = _raw(store,connection,DELEGATIONS,delegation_id,user.tenant_id)
            if delegation is None or delegation["owner_id"] != user.user_id:
                raise AccessError("原委托不可用于当前控制身份。")
            root = delegation.get("root_task_id")
            if root_task_id is not None and root_task_id != root:
                raise AccessError("控制委托与主任务不一致。")
            root_task_id = root
        task = _raw(store,connection,"tasks",root_task_id,user.tenant_id)
        if task is None or task["owner_id"] != user.user_id or task.get("parent_id"):
            raise AccessError("控制读取须为本人的明确主任务。")
    identity = (id(store),user.tenant_id,user.user_id,root_task_id,delegation_id)
    existing = _CONTROL.get()
    if existing is not None and existing != identity:
        raise AccessError("用户控制面不能改换身份。")
    token = _CONTROL.set(identity)
    try:
        yield
    finally:
        _CONTROL.reset(token)


def _controlled_task(store,c,user,document,control):
    return _controlled_task_identity(store,c,user.tenant_id,user.user_id,document,control)


def _controlled_task_identity(store,c,tenant_id,user_id,document,control):
    if document.get("kind") != "tasks" or document.get("owner_id") != user_id:
        return False
    if document["id"] == control[3]:
        return True
    nodes, root = _lineage(store,c,document["id"],tenant_id)
    if root:
        return root["id"] == control[3] and all(n["owner_id"] == user_id for n in nodes)
    # An orphan may still be safely stopped using its server-owned protection
    # binding. An arbitrary declared root_id alone never authorizes that action.
    if document.get(ROOT_FIELD) != control[3] or not document.get(POINTER):
        return False
    bound = _raw(store,c,DELEGATIONS,document[POINTER],tenant_id)
    return bound is not None and bound["owner_id"] == user_id and bound.get("root_task_id") == control[3]


def control_projection(store, user, document, connection=None):
    control = _CONTROL.get()
    if not control or control[:3] != (id(store),user.tenant_id,user.user_id):
        return None
    if connection is None:
        with store._connect() as c:
            permitted = _controlled_task(store,c,user,document,control)
    else:
        permitted = _controlled_task(store,connection,user,document,control)
    if not permitted:return None
    keys = {"id","kind","tenant_id","owner_id","scope","task_id","created_at","updated_at","version",
            "status","mode","root_id","parent_id","grant_id","goal_version","policy_version","lease_epoch",
            "enterprise_proposal_prepare_protocol","enterprise_proposal_control_epoch",
            ROOT_FIELD,POINTER,MARKER}
    return {key:value for key,value in document.items() if key in keys}


def control_update_document(store, c, user, document, changes, scope):
    if control_projection(store,user,document,c) is None:
        return document
    allowed = TAG_FIELDS | {"status","pre_pause_status","lease_epoch","lease_until","next_run_at",
                            "error","blocked_reason","cancel_requested","cancellation_kind","cancellation_reason",
                            "enterprise_proposal_control_epoch"}
    if set(changes)-allowed or scope != document["scope"]:
        raise AccessError("控制状态读取不能用于修改任务内容。")
    if any(key in changes and changes[key] is not None for key in ("error","blocked_reason")):
        raise AccessError("控制操作不能填充任务业务内容。")
    if "status" in changes and changes["status"] not in {"paused","cancelled","blocked"}:
        raise AccessError("受限控制通道仅允许停止或暂停执行。")
    if "cancellation_kind" in changes and changes["cancellation_kind"] not in {
            "owner_control","task_tree_control","enterprise_access_changed","business_process","authorization_changed"}:
        raise AccessError("控制取消类型须为固定服务动作。")
    if "cancellation_reason" in changes and changes["cancellation_reason"] not in CONTROL_REASONS:
        raise AccessError("控制取消原因须为固定安全摘要。")
    actual = _raw(store,c,"tasks",document["id"],user.tenant_id)
    if actual is None or actual["owner_id"] != user.user_id or actual["version"] != document["version"]:
        raise ConflictError("任务控制状态版本已变化。")
    epoch_key = "enterprise_proposal_control_epoch"
    if epoch_key in changes:
        from hive.enterprise.proposal_tasks import PREPARE_PROTOCOL

        previous = actual.get(epoch_key, 0)
        if (actual.get("enterprise_proposal_prepare_protocol") != PREPARE_PROTOCOL
                or actual.get("parent_id") or type(previous) is not int or previous < 0
                or type(changes[epoch_key]) is not int or changes[epoch_key] != previous + 1
                or changes.get("status") not in {"paused", "cancelled"}
                or changes.get("lease_epoch") != actual.get("lease_epoch", 0) + 1):
            raise AccessError("任务准备的停止代际只能随当前根任务的实际停止递增。")
    if "lease_epoch" in changes and (type(changes["lease_epoch"]) is not int
                                    or changes["lease_epoch"] < actual.get("lease_epoch",0)):
        raise AccessError("控制操作不能复活旧租约。")
    if "lease_until" in changes and (type(changes["lease_until"]) not in (int,float)
                                    or not math.isfinite(changes["lease_until"]) or changes["lease_until"] > time.time()):
        raise AccessError("受限控制不能延长执行租约。")
    return actual  # preserve all payload fields without returning them to caller


CONTROL_REASONS = frozenset({"用户取消了此任务。","用户暂停了此任务。","主任务已取消。","主任务已暂停。",
    "业务流程已撤回。","当前授权已变化，执行已停止。","企业业务访问已变化，执行已停止。"})


def control_tree_metadata(store,c,user,root_task_id,*,after_id=None,limit=200):
    """Exact owner-only control lineage, keyset-paged after membership filtering."""
    from hive.enterprise.tool_invocation import require_user_control
    require_user_control()
    user = active_principal(store,c,user)
    control = _CONTROL.get()
    if not control or control[:4] != (id(store),user.tenant_id,user.user_id,root_task_id):
        raise AccessError("任务树控制读取需要明确的本人主任务范围。")
    if type(limit) is not int or not 1<=limit<=1000 or (after_id is not None and not isinstance(after_id,str)):
        raise ValueError("控制分页参数无效。")
    result, cursor, batch_size = [], after_id or "", max(64,limit+1)
    while len(result)<=limit:
        rows = list(c.execute(f"SELECT {COLUMNS} FROM documents WHERE kind='tasks' AND tenant_id=? "
                              "AND owner_id=? AND id>? ORDER BY id LIMIT ?",(user.tenant_id,user.user_id,cursor,batch_size)))
        for row in rows:
            task = store._document(row)
            projected = control_projection(store,user,task,c)
            if projected is not None:result.append(projected)
            if len(result)>limit:break
        if len(result)>limit or len(rows)<batch_size:break
        cursor = rows[-1]["id"]
    return {"tasks":result[:limit],"next_cursor":result[limit-1]["id"] if len(result)>limit else None}


def event_protection(store, c, tenant_id, task_id, source_kind, source_id):
    source = _raw(store, c, source_kind, source_id, tenant_id) if source_kind and source_id else None
    control = _CONTROL.get()
    if (source and control and control[:2] == (id(store),tenant_id)
            and _controlled_task_identity(store,c,tenant_id,control[2],source,control)):
        # Stopping a damaged owner task must not require repairing its markers.
        # Bind the resulting metadata event to the original protected root.
        rows = list(c.execute(f"SELECT {COLUMNS} FROM documents WHERE kind=? AND tenant_id=? AND "
                              + store._json_text_field("root_task_id") + "=?",(DELEGATIONS,tenant_id,control[3])))
        if len(rows) == 1:
            binding = store._document(rows[0])
            if binding["owner_id"] == control[2]:
                return {"root_id":control[3],"delegation_id":binding["id"],"protocol":PROTECTION_PROTOCOL}
    if source and source.get(MARKER) == PROTECTION_PROTOCOL:
        return {"root_id": source.get(ROOT_FIELD) or (source["id"] if source_kind == "tasks" else None),
                "delegation_id": source.get(POINTER), "protocol": PROTECTION_PROTOCOL}
    identifier = task_id or ((source.get("task_id") or (source["id"] if source_kind == "tasks" else None)) if source else None)
    return protection_metadata(store, c, tenant_id, identifier) if identifier else None


def memory_compatible(store, c, user, card, task=None):
    identifier = card.get("task_id") or card.get(ROOT_FIELD)
    try:
        meta = protection_metadata(store, c, user.tenant_id, identifier) if identifier else None
        if meta is None:
            return not any(card.get(key) is not None for key in TAG_FIELDS)
        if task is None:
            return False
        task_id = task if isinstance(task, str) else task["id"]
        current = require_task_read(store, c, user, task_id)
        return current is not None and (current["root_id"],current["delegation_id"]) == (meta["root_id"],meta["delegation_id"])
    except (AccessError, NotFoundError, ConflictError):
        return False


def safe_agent_projection(store, c, user, agent):
    """Public profile plus current, readable mission detail; never stale genes.

    Runtime routing uses system_get/system_query and retains the original record.
    Unknown or unreadable context has a neutral viewer-unavailable state;
    this projection is never written back to the compute agent.
    """
    names = {"orchestrator":"协调蜂","scout":"侦察蜂","forager":"采集蜂","builder":"构建蜂",
             "guard":"验证蜂","keeper":"记忆蜂"}
    caste = agent.get("caste") if agent.get("caste") in names else "forager"
    public = {key:agent[key] for key in ("id","kind","tenant_id","owner_id","scope","task_id","version",
                                        "created_at","updated_at","handle") if key in agent}
    public.update(name=names[caste],caste=caste,state="offline",detail=None,mission_id=None,focus_id=None,
                  focus_ops=[],turn_id=None,work=None,model=None,load=0.0,stats={"done":0,"failed":0,"tokens":0},
                  reputation={"alpha":1.0,"beta":1.0},thresholds={},paused=False,retired=False,retire_pending=False,
                  joined_at=None,last_active_at=None,lease_until=0,projection_restricted=True)
    if "version" in public:public["version"] = 0
    for key in ("created_at","updated_at"):
        if key in public:public[key] = None
    mission_id, focus_id = agent.get("mission_id"), agent.get("focus_id")
    if not mission_id:
        # A free team slot has a public availability state, but no task context.
        # Only emit an idle/paused label. Never reuse its last model, statistics,
        # private work, thresholds, timestamps, custom name or execution detail.
        if (agent.get("scope") == "team" and agent.get("tenant_id") == user.tenant_id
                and agent.get("state") in {"idle", "paused"} and not agent.get("retired")
                and not any(agent.get(key) for key in (
                    "task_id", "turn_id", "focus_id", "focus_ops", "work", "lease_until",
                    "projection_restricted", "retire_pending"))
                and not TAG_FIELDS.intersection(agent)
                and not any(key in agent for key in ("security_project_id", "security_scope_digest",
                    "security_run_id", "assistant_session_id", "fulfillment_plan_id", "enterprise_proposal_plan",
                    EVENT_TAG))):
            paused = bool(agent.get("paused")) or agent["state"] == "paused"
            public.update(state="paused" if paused else "idle", paused=paused, projection_restricted=False)
        return public
    try:
        nodes, root = _lineage(store,c,mission_id,user.tenant_id)
        if root is None or any(not store._readable(node,user) for node in nodes):
            return public
        require_task_read(store,c,user,mission_id)
        if focus_id:
            focus = _raw(store,c,"cells",focus_id,user.tenant_id)
            if focus:
                if focus.get("task_id") != mission_id or not store._readable(focus,user):
                    return public
                if not document_readable(store,c,user,focus):
                    return public
            else:
                path, parent = _lineage(store,c,focus_id,user.tenant_id)
                if (parent is None or parent["id"] != root["id"] or not path
                        or any(not store._readable(node,user) for node in path)):
                    return public
                require_task_read(store,c,user,focus_id)
    except (AccessError,NotFoundError,ConflictError):
        return public
    fields = {"state","detail","mission_id","focus_id","focus_ops","turn_id","work","model","load","stats",
              "reputation","thresholds","paused","retired","retire_pending","joined_at","last_active_at","lease_until"}
    public.update({key:agent[key] for key in fields if key in agent})
    for key in ("version","created_at","updated_at"):
        if key in agent:public[key] = agent[key]
    from hive.colony import WORK
    statistics = agent.get("stats") or {}
    public["stats"] = {key: value for key in ("done","failed","tokens","turns")
                       if type(value := statistics.get(key)) is int and value >= 0}
    counts = statistics.get("contributions") or {}
    public["stats"]["contributions"] = {key: value for key in WORK
        if type(value := counts.get(key)) is int and value >= 0}
    thresholds = agent.get("thresholds") or {}
    public["thresholds"] = {key: value for key in WORK if type(value := thresholds.get(key)) in (int,float)
                            and math.isfinite(value) and value >= 0}
    rep = agent.get("reputation") or {}
    public["reputation"] = {key: value if type(value := rep.get(key)) in (int,float)
                             and math.isfinite(value) and value > 0 else 1.0 for key in ("alpha","beta")}
    if not isinstance(public.get("detail"),str):public["detail"] = None
    if not isinstance(public.get("model"),str):public["model"] = None
    public["projection_restricted"] = False
    # Dynamic name/gene/specialisation and unknown attributes stay omitted even
    # when the current mission is readable; they may retain previous context.
    return public


def creation_tags(store, c, kind, fields, user, scope, task_id, document_id):
    """Derive server labels, including before the root pointer's atomic write."""
    if kind == "enterprise_proposal_handover_acceptances":
        from hive.enterprise.proposal_handover_acceptance import require_creation_scope
        require_creation_scope(store,c,user,scope,task_id,document_id,fields)
    expected = None
    if kind == DELEGATIONS and fields.get("protocol") == PROTOCOL:
        expected = {ROOT_FIELD: fields["root_task_id"], POINTER: document_id, MARKER: PROTECTION_PROTOCOL}
    else:
        parent_id = task_id or (fields.get("parent_id") if kind == "tasks" else None)
        if parent_id:
            meta = protection_metadata(store, c, user.tenant_id, parent_id)
            if meta:
                expected = {ROOT_FIELD: meta["root_id"], POINTER: meta["delegation_id"], MARKER: PROTECTION_PROTOCOL}
    if expected is None:
        if any(fields.get(key) is not None for key in TAG_FIELDS):
            raise AccessError("任务保护标记只能由服务端从正式绑定继承。")
        return fields
    if scope != "private" or user.user_id != (_raw(store, c, "tasks", expected[ROOT_FIELD], user.tenant_id) or {}).get("owner_id"):
        raise AccessError("受保护任务派生资料必须保持本人私有。")
    if any(key in fields and fields[key] != value for key, value in expected.items()):
        raise AccessError("不能更改继承的任务保护标记。")
    return {**fields, **expected}


def validate_changes(store, c, document, changes, scope, user=None):
    """Invariant-only write check; never takes reversed authority/domain locks."""
    if document.get("kind") == "enterprise_proposal_handover_acceptances":
        raise AccessError("交接验收记录为不可改写的认证事实。")
    if document.get("kind") == "tasks" and PROPOSAL_TASK_IMMUTABLE & set(changes):
        from hive.transaction_primitives import stable_id

        if any(key in changes and (key not in document or stable_id(changes[key]) != stable_id(document[key]))
                for key in PROPOSAL_TASK_IMMUTABLE):
            raise AccessError("任务准备的服务器输入证明不能由普通更新新增、移除或替换。")
    marker = document.get(MARKER)
    if (user is not None and not (TAG_FIELDS & set(changes))
            and control_projection(store,user,document,c) is not None):
        return changes  # narrow owner control already checked by control_update_document
    if marker is None and document.get("kind") == "tasks" and changes.get(POINTER):
        binding = _raw(store, c, DELEGATIONS, changes[POINTER], document["tenant_id"])
        if (document.get("parent_id") or binding is None or binding.get("protocol") != PROTOCOL
                or binding.get("root_task_id") != document["id"] or binding["owner_id"] != document["owner_id"]
                or binding["task_id"] != document["id"] or changes.get(MARKER) != PROTECTION_PROTOCOL
                or scope != "private"):
            raise AccessError("任务保护只能绑定同事务正式委托。")
        return {**changes, ROOT_FIELD: document["id"]}
    if marker is None:
        identifier = document["id"] if document.get("kind") == "tasks" else document.get("task_id")
        meta = protection_metadata(store,c,document["tenant_id"],identifier) if identifier else None
        if meta:
            delegation = _raw(store,c,DELEGATIONS,meta["delegation_id"],document["tenant_id"])
            if scope != "private" or not _predates_binding(store,c,document,delegation):
                raise AccessError("原任务资料的保护来源不一致。")
            expected = {ROOT_FIELD:meta["root_id"],POINTER:meta["delegation_id"],MARKER:PROTECTION_PROTOCOL}
            if any(key in changes and changes[key] != value for key,value in expected.items()):
                raise AccessError("原任务资料的保护标记不能改写。")
            document = {**document,**expected}
            changes = {**changes,**expected}
            marker = PROTECTION_PROTOCOL
        else:
            if any(key in changes for key in TAG_FIELDS):
                raise AccessError("普通更新不能声明任务保护身份。")
            return changes
    if marker != PROTECTION_PROTOCOL or scope != "private":
        raise AccessError("任务保护资料不能扩大共享范围。")
    immutable = TAG_FIELDS | {"root_id", "parent_id", "source_task_id"}
    if any(key in changes and changes[key] != document.get(key) for key in immutable):
        raise AccessError("任务保护来源和标记不能移除或替换。")
    if "source_task_ids" in changes:
        sources = changes["source_task_ids"]
        if (not isinstance(sources,list) or set(document.get("source_task_ids",[]))-set(sources)):
            raise AccessError("经验来源不能移除。")
        for identifier in sources:
            meta = protection_metadata(store,c,document["tenant_id"],identifier)
            if meta is None or (meta["root_id"],meta["delegation_id"]) != (document.get(ROOT_FIELD),document.get(POINTER)):
                raise AccessError("经验来源不能跨任务保护分区。")
    return changes
