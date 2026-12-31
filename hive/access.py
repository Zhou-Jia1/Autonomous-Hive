"""Shared agent projections, tenant fences and coverage of task ancestors.

A Hive-only deployment cannot interpret access grants from other products.
Never project, adopt or execute such records as ordinary hive tasks.
"""
import hashlib
import json
import math
from hive.store import AccessError, ConflictError, NotFoundError

COLUMNS = "kind,id,tenant_id,owner_id,scope,task_id,data,version,created_at,updated_at"

class ReadProjection:
    """Keep trusted ACL/material readers from taking incidental business row locks.

    The PostgreSQL adapter translates SELECT * on documents to FOR UPDATE. Summary
    and visibility checks must instead read the same transaction without acquiring
    historical payer or sibling locks after the sorted write-lock set.
    """
    def __init__(self, connection):
        self.connection = connection

    def execute(self, query, parameters=()):
        query = query.strip()
        if query.startswith("SELECT * FROM documents WHERE"):
            query = query.replace("SELECT *", "SELECT " + COLUMNS, 1)
        return self.connection.execute(query, parameters)

def stable_id(*parts):
    return hashlib.sha256(
        json.dumps(parts, ensure_ascii=False, sort_keys=True, allow_nan=False).encode()
    ).hexdigest()

def lock_key(store, connection, key):
    if hasattr(store, "pool"):
        connection.execute("SELECT pg_advisory_xact_lock(hashtextextended(?,0))", (key,))

ROOT_FIELD = "enterprise_root_task_id"
POINTER = "enterprise_delegation_id"
MARKER = "enterprise_protection_protocol"
TAG_FIELDS = frozenset({ROOT_FIELD, POINTER, MARKER})
EVENT_TAG = "_enterprise_task_protection"

def authority_guard(store, connection, tenant_id, owner_id, *, exclusive=False):
    """Tenant bridge fence; team-grant changes can affect several task owners.

    owner_id is kept explicit for host call clarity, but v1 deliberately uses a
    shared tenant key to avoid a phantom affected-owner set during revocation.
    """
    if hasattr(store, "pool"):
        function = "pg_advisory_xact_lock" if exclusive else "pg_advisory_xact_lock_shared"
        connection.execute(f"SELECT {function}(hashtextextended(?,0))",
                           (f"hive:authority:{tenant_id}",))

def authority_mutation_guard(store, connection, user):
    """Transaction-entry fence only; caller still performs its actual admission.

    Call before user/document/domain row locks, even when no delegation exists.
    Identity removal already holding membership EXCLUSIVE needs no reverse lock.
    """
    authority_mutation_guard_for_tenant(store,connection,user.tenant_id)

def authority_mutation_guard_for_tenant(store, connection, tenant_id):
    from hive.identity import membership_guard
    membership_guard(store,connection,tenant_id)
    authority_guard(store,connection,tenant_id,"",exclusive=True)

def authority_admission_guard(store, connection, tenant_id):
    """Agent business entry before current_user(lock=True) or any domain lock."""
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
            raise AccessError("The task access chain is incomplete.")
        seen.add(current)
        task = _raw(store, c, "tasks", current, tenant_id)
        if task is None:
            return nodes, None
        nodes.append(task)
        current = task.get("parent_id")
    return nodes, nodes[-1] if nodes else None

def safe_agent_projection(store, c, user, agent):
    """Public profile plus current, readable mission detail; never stale genes.

    Runtime routing uses system_get/system_query and retains the original record.
    Unknown or unreadable context has a neutral viewer-unavailable state;
    this projection is never written back to the compute agent.
    """
    names = {"orchestrator":"Orchestrator","scout":"Scout","forager":"Forager","builder":"Builder",
             "guard":"Guard","keeper":"Keeper"}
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
                and not foreign("agents", agent)):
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

def foreign(kind, fields):
    return (kind.startswith(("enterprise_", "security_", "assistant_", "platform_"))
        or bool(TAG_FIELDS.intersection(fields))
        or any(k in fields for k in ("security_project_id", "security_scope_digest", "security_run_id",
            "assistant_session_id", "fulfillment_plan_id", "enterprise_proposal_plan", EVENT_TAG))
        or (kind == "tasks" and fields.get("execution_engine") in {
            "security","assistant","assistant_media","assistant_workspace"}))


def admit_record(kind, fields):
    if foreign(kind, fields):
        raise AccessError("This record belongs to an application outside this distribution. Standard Hive actions are unavailable.")


def require_task_read(store, c, user, task_id):
    if not task_id:
        return
    nodes, root = _lineage(store, c, task_id, user.tenant_id)
    if root is None:
        # A deleted task still has a tombstone that governs its event history.
        old = store._visibility(c, "tasks", task_id, user.tenant_id)
        if nodes or old is None or not store._readable(old, user):
            raise AccessError("Task scope unavailable.")
    for node in nodes:
        admit_record("tasks", node)
        if not store._readable(node, user):
            raise AccessError("You do not have permission to read the parent task.")


def document_readable(store, c, user, document):
    if foreign(document.get("kind",""), document):
        return False
    if user is None:
        return True
    if document.get("tenant_id") and not store._readable(document, user):
        return False
    identifier = document.get("parent_id") if document.get("kind") == "tasks" else document.get("task_id")
    if identifier:
        try:
            require_task_read(store,c,user,identifier)
        except (AccessError, ConflictError, NotFoundError):
            return False
    return True


def memory_compatible(store, c, user, card, task=None):
    if not document_readable(store,c,user,card) or card.get("security_namespace"):
        return False
    return not card.get("task_id") or card["task_id"] == (
        task if isinstance(task, str) else (task or {}).get("id"))


def capability_visible(store, user, task, capability):
    with store._read_snapshot() as c:
        if not document_readable(store,c,user,capability):
            return False
    return not capability.get("task_id") or capability["task_id"] == (task or {}).get("id")


def task_capabilities(store, user, task, capabilities):
    return [item for item in capabilities if capability_visible(store,user,task,item)]
