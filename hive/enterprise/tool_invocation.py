"""Server-minted execution provenance; a ContextVar is not a user credential."""
import hashlib
import json
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field

from hive.enterprise.tool_models import TOOL_NAMES
from hive.identity import active_principal, membership_guard
from hive.store import AccessError

_SEAL = object()
_CURRENT = ContextVar("enterprise_invocation", default=None)


def input_digest(name, arguments):
    # Same canonical form as Tools.execute, including its existing separators.
    return hashlib.sha256(json.dumps({"tool": name, "arguments": arguments}, sort_keys=True).encode()).hexdigest()


def authority_guard(store, connection, tenant_id, owner_id, *, exclusive=False):
    """Tenant bridge fence; team-grant changes can affect several task owners.

    owner_id is kept explicit for host call clarity, but v1 deliberately uses a
    shared tenant key to avoid a phantom affected-owner set during revocation.
    """
    if hasattr(store, "pool"):
        function = "pg_advisory_xact_lock" if exclusive else "pg_advisory_xact_lock_shared"
        connection.execute(f"SELECT {function}(hashtextextended(?,0))",
                           (f"enterprise:bridge-authority:{tenant_id}",))


@dataclass(frozen=True, slots=True)
class EnterpriseInvocation:
    tenant_id: str
    effective_user_id: str
    identity_version: int
    task_id: str
    root_task_id: str
    root_lease_epoch: int
    root_policy_version: int
    task_goal_version: int
    task_policy_version: int
    lease_epoch: int
    operation_id: str
    operation_key: str
    tool_name: str
    input_digest: str
    decision_kind: str
    decision_id: str
    decision_version: int
    agent_id: str | None
    delegation_id: str
    delegation_epoch: int
    grant_id: str
    admitted_grant_version: int
    actor_kind: str = field(default="agent", init=False)
    _store_identity: int = field(default=0, repr=False)
    _seal: object = field(default=None, repr=False)

    def provenance(self):
        return {"protocol": "enterprise_invocation_v1", **{
            name: getattr(self, name) for name in self.__dataclass_fields__ if not name.startswith("_")}}


def require_minted(invocation, store=None):
    if (not isinstance(invocation, EnterpriseInvocation) or invocation._seal is not _SEAL
            or (store is not None and invocation._store_identity != id(store))):
        raise AccessError("企业调用缺少可信执行来源。")
    return invocation


def current_invocation():
    return _CURRENT.get()


def require_user_control():
    if _CURRENT.get() is not None:
        raise AccessError("Agent 执行通道不能办理用户授权或人工审批。")


@contextmanager
def invocation_scope(invocation):
    require_minted(invocation)
    previous = _CURRENT.get()
    if previous is not None and previous != invocation:
        raise AccessError("嵌套企业执行不能替换调用来源。")
    token = _CURRENT.set(invocation)
    try:
        yield invocation
    finally:
        _CURRENT.reset(token)


class EnterpriseInvocationService:
    def __init__(self, store):
        self.store = store

    def mint(self, user, task_id, operation_id, delegation_id):
        from hive.enterprise.tool_delegations import DELEGATIONS, EnterpriseDelegationService

        with self.store._transaction() as c:
            membership_guard(self.store, c, user.tenant_id)
            authority_guard(self.store, c, user.tenant_id, user.user_id)
            user = active_principal(self.store, c, user)
            task = self.store._get(c, "tasks", task_id, user)
            root = self.store._get(c, "tasks", task.get("root_id") or task_id, user)
            operation = self.store._get(c, "operations", operation_id, user)
            delegation = self.store._get(c, DELEGATIONS, delegation_id, user)
            if (task["owner_id"] != user.user_id or operation["owner_id"] != user.user_id
                    or operation["task_id"] != task_id or operation.get("name") not in TOOL_NAMES
                    or operation.get("input_digest") != input_digest(operation["name"], operation.get("arguments"))
                    or operation.get("lease_epoch") != task.get("lease_epoch", 0)
                    or operation.get("task_goal_version") != task.get("goal_version", 1)
                    or operation.get("policy_version") != task.get("policy_version", 1)
                    or operation.get("owner_identity_version") != user.identity_version
                    or operation.get("grant_id") != task.get("grant_id")
                    or type(operation.get("grant_version")) is not int or operation["grant_version"] < 1
                    or operation.get("step") != task.get("step", 0)):
                raise AccessError("企业操作来源不一致。")
            identifier = operation.get("decision_id")
            if not identifier:
                raise AccessError("企业操作须关联真实决策。")
            kind = "contributions" if task.get("mode") == "colony" else "decisions"
            if task.get("enterprise_proposal_plan") and task.get("enterprise_proposal_state") != "modeling":
                # A colony's post-model controller is a real host decision,
                # never a fabricated agent contribution. The full phase gate
                # below proves the current proposal, not merely this marker.
                kind = "decisions"
            record = self.store._get(c, kind, identifier, user)
            if task.get("mode") == "colony" and kind == "decisions":
                from hive.enterprise.proposal_worker import admit_proposal_operation

                admit_proposal_operation(self.store, c, user, task, record, operation)
            decision = record.get("contribution" if kind == "contributions" else "decision", {})
            if (record["task_id"] != task_id or record["owner_id"] != user.user_id
                    or record.get("status") != "recorded" or decision.get("action") != "tool"
                    or decision.get("tool") != operation["name"]
                    or decision.get("arguments") != operation.get("arguments")):
                raise AccessError("企业操作与实际决策不一致。")
            if kind == "decisions" and (record.get("goal_version", 1) != task.get("goal_version", 1)
                                        or record.get("policy_version", 1) != task.get("policy_version", 1)
                                        or record.get("step") != operation.get("step")):
                raise AccessError("企业决策代际已变化。")
            agent_id = record.get("agent_id") if kind == "contributions" else None
            if kind == "contributions":
                if (record.get("goal_version") != task.get("goal_version", 1)
                        or record.get("policy_version") != task.get("policy_version", 1)):
                    raise AccessError("工蜂贡献缺少当前目标代际来源。")
                agent = c.execute("SELECT id FROM documents WHERE kind='agents' AND id=? AND tenant_id=?",
                                  (agent_id, user.tenant_id)).fetchone()
                if not agent:
                    raise AccessError("企业调用没有真实工蜂来源。")
            invocation = EnterpriseInvocation(
                user.tenant_id, user.user_id, user.identity_version, task_id,
                task.get("root_id") or task_id, root.get("lease_epoch", 0),
                root.get("policy_version", 1), task.get("goal_version", 1), task.get("policy_version", 1),
                task.get("lease_epoch", 0),
                operation_id, operation["operation_key"], operation["name"], operation["input_digest"],
                "contribution" if kind == "contributions" else "decision", identifier, record["version"], agent_id,
                delegation_id, delegation["authority_epoch"], task.get("grant_id"), operation.get("grant_version"),
                _store_identity=id(self.store), _seal=_SEAL,
            )
            EnterpriseDelegationService(self.store).admit(c, invocation, tool_name=operation["name"])
            return invocation
