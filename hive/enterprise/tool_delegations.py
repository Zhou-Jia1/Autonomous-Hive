"""Self-only, narrowing enterprise task authority with transactional fences.

The host must take authority_guard(exclusive=True) for task/grant authority
mutations before locking their rows. This module does not patch those hosts.
"""
import time

from hive.enterprise.processes import DEFINITIONS
from hive.enterprise.records import stable_id
from hive.enterprise.revenue_base import ReadProjection
from hive.enterprise.supplier_governance_contract import OPERATION_SOURCE, POLICIES, SOURCE_KEYS
from hive.enterprise.supplier_state import SupplierState
from hive.enterprise.tool_invocation import (
    authority_guard,
    input_digest,
    require_minted,
    require_user_control,
)
from hive.enterprise.tool_models import (
    DelegationCreate,
    DelegationNarrow,
    DerivedResourceBinding,
    DerivedSourceValidation,
    ResourceBindings,
)
from hive.identity import active_principal, membership_guard
from hive.mcp_client import tool_allowed
from hive.store import AccessError, ConflictError, Principal, utc_now

DELEGATIONS = "enterprise_task_delegations"
PROTOCOL = "enterprise_task_delegation_v1"
RESOURCE_BINDINGS = "enterprise_tool_resource_bindings"
PROTECTION_PROTOCOL = "enterprise_task_protection_v1"


class EnterpriseDelegationService:
    def __init__(self, store, *, derived_source_validator=None):
        self.store = store
        self.state = SupplierState(store)
        if derived_source_validator is not None and not callable(derived_source_validator):
            raise TypeError("派生来源验证器须为可信服务函数。")
        self.derived_source_validator = derived_source_validator

    def _begin(self, c, user, *, exclusive=False):
        membership_guard(self.store, c, user.tenant_id)
        authority_guard(self.store, c, user.tenant_id, user.user_id, exclusive=exclusive)
        return active_principal(self.store, c, user)

    def _get(self, c, kind, identifier, user):
        return self.store._get(ReadProjection(c), kind, identifier, user)

    def _root(self, c, user, identifier):
        task = self._get(c, "tasks", identifier, user)
        if (task["owner_id"] != user.user_id or task["scope"] != "private" or task.get("parent_id")
                or (task.get("root_id") or identifier) != identifier):
            raise AccessError("企业委托仅适用于本人的私有主任务。")
        return task

    def _grant(self, c, user, task, names):
        if not task.get("grant_id"):
            raise AccessError("企业任务需要当前有效授权。")
        grant = self._get(c, "grants", task["grant_id"], user)
        if grant.get("revoked") or (grant.get("expires_at") is not None and grant["expires_at"] <= time.time()):
            raise AccessError("企业任务授权已失效。")
        if any(not tool_allowed(name, grant.get("tools", [])) for name in names):
            raise AccessError("任务授权未包含所选精确企业工具。")
        # A team grant is not an impersonation grant. Its owner must also remain
        # a current member, without replacing the task's effective identity.
        active_principal(self.store, ReadProjection(c), Principal(grant["owner_id"], user.tenant_id, "", ""))
        return grant

    def _review(self, c, user, definition_id, source_scope):
        if definition_id is None:
            return None
        definition = self._get(c, DEFINITIONS, definition_id, user)
        if definition.get("object_key") is not None and definition["object_key"] not in SOURCE_KEYS:
            raise AccessError("审批定义不适用于供应商治理。")
        graph = {n["id"]: n for n in definition.get("nodes", [])}
        current, visited, reviewers = definition.get("start_node"), set(), set()
        while current:
            if current in visited or current not in graph:
                raise AccessError("审批定义不是完整的人工审核链。")
            visited.add(current)
            node = graph[current]
            if node["type"] == "end":
                if node.get("outcome", "approved") != "approved" or not reviewers:
                    raise AccessError("审批链必须经过实际人工审核。")
                current = None
            elif (node["type"] == "approval" and node.get("approval", "any") == "all"
                  and node.get("assignee_ids") and not node.get("reject_next") and node.get("next")):
                reviewers.update(node["assignee_ids"])
                current = node["next"]
            else:
                raise AccessError("此委托只接受固定的逐人全部批准审核链。")
        if visited != set(graph) or not reviewers:
            raise AccessError("审批定义含未使用的节点。")
        for identifier in sorted(reviewers):
            active_principal(self.store, ReadProjection(c), Principal(identifier, user.tenant_id, "", ""))
        if source_scope == "private" and reviewers - {user.user_id}:
            raise AccessError("私有来源不能分派给其他用户。")
        return {"id": definition["id"], "version": definition["version"],
                "digest": stable_id(definition), "reviewer_user_ids": sorted(reviewers)}

    def _bindings(self, c, user, value):
        bindings = ResourceBindings.model_validate(value) if isinstance(value, dict) else value
        for identifier in bindings.supplier_ids:
            self.state.supplier(c, user, identifier)
        for identifier in bindings.purchase_ids:
            record = self.state.base.record(c, user, identifier)
            if record["object_key"] != "purchase_request":
                raise AccessError("原需求绑定类型不一致。")
            self.state.base.context(c, user, record_ids=[identifier])
        for identifier in bindings.source_ids:
            record = self.state.base.record(c, user, identifier)
            if record["object_key"] not in SOURCE_KEYS:
                raise AccessError("来源绑定类型不一致。")
            self.state.base.require_record_refs(c, user, record)
        for identifier in bindings.unit_ids:
            unit = self._get(c, "enterprise_units", identifier, user)
            if not unit.get("active", True):
                raise AccessError("组织绑定当前不可用。")
        for key in bindings.scope_keys:
            policies = self.state.base.rows(c, user, POLICIES, "scope_key", key)
            if not policies:
                raise AccessError("范围绑定没有正式治理依据。")
            for row in policies:
                self.state.policy(c, user, row["id"])
        return bindings

    def create(self, user, request):
        require_user_control()
        body = DelegationCreate.model_validate(request) if isinstance(request, dict) else request
        with self.store._transaction() as c:
            return self._create_in_connection(c, user, body)

    def _create_in_connection(self, c, user, request):
        """Trusted shared transaction; caller takes authority before any writes.

        Reenter the exact fence to keep this helper closed when called directly.
        No caller can use this method from an Agent execution ContextVar.
        """
        require_user_control()
        body = DelegationCreate.model_validate(request) if isinstance(request, dict) else request
        user = self._begin(c, user, exclusive=True)
        task = self._root(c, user, body.root_task_id)
        identifier = stable_id(user.tenant_id, user.user_id, "enterprise-delegation", task["id"],
                               body.idempotency_key)
        fingerprint = stable_id(body.model_dump())
        row = c.execute("SELECT id FROM documents WHERE kind=? AND id=? AND tenant_id=?",
                        (DELEGATIONS, identifier, user.tenant_id)).fetchone()
        if row:
            current = self._get(c, DELEGATIONS, identifier, user)
            if current.get("request_digest") != fingerprint:
                raise ConflictError("原请求标识已用于其他委托。")
            if (task.get("enterprise_delegation_id") != identifier
                    or task.get("enterprise_protection_protocol") != PROTECTION_PROTOCOL):
                raise ConflictError("原委托与任务保护绑定不一致。")
            return current
        if task.get("enterprise_delegation_id") is not None or task.get("enterprise_protection_protocol") is not None:
            raise ConflictError("此任务已有企业保护绑定，请建立新的私有任务。")
        if task["status"] not in {"paused", "queued"}:
            raise ConflictError("请先暂停任务再绑定企业授权。")
        self._grant(c, user, task, body.tool_names)
        if body.expires_at is not None and body.expires_at <= time.time():
            raise AccessError("委托截止时间已经过期。")
        self._bindings(c, user, body.resource_bindings)
        review = self._review(c, user, body.review_definition_id, body.source_scope)
        saved = self.store._create(c, DELEGATIONS, {
            "protocol": PROTOCOL, "root_task_id": task["id"], "task_goal_version": task.get("goal_version", 1),
            "owner_user_id": user.user_id, "owner_identity_version": user.identity_version,
            "grant_id": task["grant_id"], "tool_names": body.tool_names,
            "supplier_operations": body.supplier_operations,
            "resource_bindings": body.resource_bindings.model_dump(), "source_scope": body.source_scope,
            "review_binding": review, "allow_descendants": body.allow_descendants,
            "expires_at": body.expires_at, "revoked": False, "authority_epoch": 1,
            "issued_by": user.user_id, "issued_at": utc_now(), "reason": body.reason,
            "request_digest": fingerprint,
        }, user, "private", task["id"], identifier)
        self.store._update(c, task, user, {
            "enterprise_delegation_id": saved["id"],
            "enterprise_protection_protocol": PROTECTION_PROTOCOL,
        }, task["version"])
        return saved

    def get(self, user, identifier):
        require_user_control()
        with self.store._transaction() as c:
            user = self._begin(c, user)
            row = self._get(c, DELEGATIONS, identifier, user)
            if row["owner_id"] != user.user_id:
                raise AccessError("企业委托只对当前本人开放。")
            return row

    def narrow(self, user, identifier, request):
        require_user_control()
        body = DelegationNarrow.model_validate(request) if isinstance(request, dict) else request
        with self.store._transaction() as c:
            user = self._begin(c, user, exclusive=True)
            row = self._get(c, DELEGATIONS, identifier, user)
            if row["owner_id"] != user.user_id or row.get("revoked"):
                raise AccessError("当前委托不能办理收窄。")
            if body.version != row["version"]:
                raise ConflictError("委托版本已变化。")
            if (set(body.tool_names) - set(row["tool_names"])
                    or set(body.supplier_operations) - set(row["supplier_operations"])
                    or (body.allow_descendants and not row["allow_descendants"])
                    or any(set(getattr(body.resource_bindings, key)) - set(values)
                           for key, values in row["resource_bindings"].items())
                    or (row["expires_at"] is not None
                        and (body.expires_at is None or body.expires_at > row["expires_at"]))):
                raise AccessError("收窄操作不能扩大现有委托。")
            if set(body.resource_bindings.unit_root_operations) - set(body.supplier_operations):
                raise AccessError("单位操作不能超过收窄后的操作范围。")
            self._bindings(c, user, body.resource_bindings)
            return self.store._update(c, row, user, {
                **body.model_dump(exclude={"version"}), "authority_epoch": row["authority_epoch"] + 1,
            }, body.version)

    def revoke(self, user, identifier, version, reason):
        require_user_control()
        if type(version) is not int or version < 1 or not isinstance(reason, str) or not reason.strip():
            raise ValueError("撤销需要实际版本和原因。")
        if len(reason) > 2000:
            raise ValueError("撤销原因过长。")
        with self.store._transaction() as c:
            user = self._begin(c, user, exclusive=True)
            row = self._get(c, DELEGATIONS, identifier, user)
            if row["owner_id"] != user.user_id:
                raise AccessError("企业委托只允许本人撤销。")
            if row["version"] != version:
                raise ConflictError("委托版本已变化。")
            if row.get("revoked"):
                return row
            return self.store._update(c, row, user, {
                "revoked": True, "authority_epoch": row["authority_epoch"] + 1,
                "revoked_at": utc_now(), "revoked_by": user.user_id, "revoke_reason": reason.strip(),
            }, version)

    def _derived_source(self, c, user, row, identifier):
        if self.derived_source_validator is None:
            raise AccessError("派生业务来源尚未取得正式链验证。")
        binding_id = stable_id(user.tenant_id, row["root_task_id"], row["id"], "supplier_source", identifier)
        raw = self._get(c, RESOURCE_BINDINGS, binding_id, user)
        try:
            binding = DerivedResourceBinding.model_validate({key: raw[key] for key in DerivedResourceBinding.model_fields})
        except (KeyError, ValueError):
            raise AccessError("派生业务来源绑定格式无效。") from None
        if (raw["owner_id"] != user.user_id or raw["scope"] != "private" or raw["task_id"] != row["root_task_id"]
                or binding.tenant_id != user.tenant_id or binding.root_task_id != row["root_task_id"]
                or binding.delegation_id != row["id"] or binding.owner_user_id != user.user_id
                or binding.owner_identity_version != user.identity_version or binding.resource_id != identifier
                or binding.source_scope != row["source_scope"]
                or binding.supplier_operation not in row["supplier_operations"]):
            raise AccessError("派生业务来源绑定不一致。")
        source = self.state.base.record(c, user, identifier)
        if (source["owner_id"] != user.user_id or source["scope"] != binding.source_scope
                or source["object_key"] != OPERATION_SOURCE[binding.supplier_operation]):
            raise AccessError("派生业务来源实际归属不一致。")
        payload = self.state.base.payload(source["object_key"], source["values"].get("supplier_data"))
        if payload["data"]["request"]["data"]["operation"] != binding.supplier_operation:
            raise AccessError("派生业务来源实际操作不一致。")
        origin = source.get("execution_origin")
        if not isinstance(origin, dict) or any(origin.get(key) != expected for key, expected in {
                "intent_id": binding.intent_id, "operation_id": binding.origin_operation_id,
                "delegation_id": row["id"], "root_task_id": row["root_task_id"]}.items()):
            raise AccessError("派生业务来源缺少一致的执行链。")
        self.state.base.require_record_refs(c, user, source)
        # The callback must validate the real committed enterprise_tool_intents
        # document, immutable outcome, exact digest and generated domain command.
        # No callback means denial; truthy dicts/bools are deliberately insufficient.
        proof = self.derived_source_validator(c, user, row, binding.model_dump(), source)
        if not isinstance(proof, DerivedSourceValidation) or (
                proof.source_id != identifier or proof.supplier_operation != binding.supplier_operation):
            raise AccessError("派生业务来源没有完整的正式意图证明。")
        for key in ("supplier_ids", "purchase_ids", "scope_keys", "unit_ids"):
            if set(getattr(proof, key)) - set(row["resource_bindings"][key]):
                raise AccessError("派生来源主体超出当前委托。")
        if proof.unit_ids and binding.supplier_operation not in row["resource_bindings"]["unit_root_operations"]:
            raise AccessError("派生单位根操作已经不在当前委托。")
        return source

    def admit(self, c, invocation, *, tool_name, operation=None, supplier_ids=(), purchase_ids=(),
              scope_keys=(), source_ids=(), unit_ids=()):
        require_minted(invocation, self.store)
        actor = Principal(invocation.effective_user_id, invocation.tenant_id, "", "",
                          identity_version=invocation.identity_version)
        user = self._begin(c, actor)
        task = self._get(c, "tasks", invocation.task_id, user)
        root = self._root(c, user, invocation.root_task_id)
        row = self._get(c, DELEGATIONS, invocation.delegation_id, user)
        if (row.get("protocol") != PROTOCOL or row["owner_id"] != user.user_id
                or row.get("revoked") or row["authority_epoch"] != invocation.delegation_epoch
                or row["owner_identity_version"] != user.identity_version
                or row["root_task_id"] != root["id"] or row["task_goal_version"] != root.get("goal_version", 1)
                or root.get("lease_epoch", 0) != invocation.root_lease_epoch
                or root.get("policy_version", 1) != invocation.root_policy_version
                or row["grant_id"] != root.get("grant_id") or task.get("grant_id") != row["grant_id"]
                or invocation.grant_id != row["grant_id"]
                or any(document.get("enterprise_delegation_id") != row["id"]
                       or document.get("enterprise_protection_protocol") != PROTECTION_PROTOCOL
                       for document in (root, task))
                or task["owner_id"] != user.user_id or task["scope"] != "private"
                or task.get("goal_version", 1) != invocation.task_goal_version
                or task.get("policy_version", 1) != invocation.task_policy_version
                or task.get("lease_epoch", 0) != invocation.lease_epoch
                or task["status"] != "running" or root["status"] in {"paused", "cancelled", "failed", "completed"}
                or (row["expires_at"] is not None and row["expires_at"] <= time.time())):
            raise AccessError("企业执行绑定已经失效。")
        current, seen = task, set()
        while current["id"] != root["id"]:
            if not row["allow_descendants"] or current["id"] in seen or not current.get("parent_id"):
                raise AccessError("子任务不属于受权的私有任务树。")
            seen.add(current["id"])
            parent = self._get(c, "tasks", current["parent_id"], user)
            if (current.get("root_id") != root["id"] or current.get("parent_goal_version") != parent.get("goal_version", 1)
                    or parent["owner_id"] != user.user_id or parent["scope"] != "private"
                    or parent.get("grant_id") != row["grant_id"]
                    or parent.get("enterprise_delegation_id") != row["id"]
                    or parent.get("enterprise_protection_protocol") != PROTECTION_PROTOCOL
                    or parent["status"] in {"paused", "cancelled", "failed", "completed"}):
                raise AccessError("子任务代际或私有范围已经变化。")
            current = parent
        if tool_name != invocation.tool_name or tool_name not in row["tool_names"]:
            raise AccessError("委托未允许此工具。")
        grant = self._grant(c, user, task, [tool_name])
        recorded = self._get(c, "operations", invocation.operation_id, user)
        if (recorded["task_id"] != task["id"] or recorded["owner_id"] != user.user_id
                or recorded.get("name") != tool_name or recorded.get("operation_key") != invocation.operation_key
                or recorded.get("decision_id") != invocation.decision_id
                or recorded.get("input_digest") != invocation.input_digest
                or recorded.get("input_digest") != input_digest(tool_name, recorded.get("arguments"))
                or recorded.get("lease_epoch") != invocation.lease_epoch
                or recorded.get("task_goal_version") != invocation.task_goal_version
                or recorded.get("policy_version") != invocation.task_policy_version
                or recorded.get("owner_identity_version") != invocation.identity_version
                or recorded.get("grant_id") != invocation.grant_id
                or recorded.get("status") not in {"started", "unknown", "completed"}):
            raise AccessError("原操作来源已经变化。")
        record = self._get(c, "contributions" if invocation.decision_kind == "contribution" else "decisions",
                           invocation.decision_id, user)
        if record["version"] != invocation.decision_version or record["task_id"] != task["id"]:
            raise AccessError("原决策来源已经变化。")
        if operation is not None and operation not in row["supplier_operations"]:
            raise AccessError("委托未允许此治理操作。")
        requested = {"supplier_ids": supplier_ids, "purchase_ids": purchase_ids, "scope_keys": scope_keys,
                     "unit_ids": unit_ids}
        for key, identifiers in requested.items():
            if set(identifiers) - set(row["resource_bindings"][key]):
                raise AccessError("业务主体不在当前委托范围。")
        for identifier in source_ids:
            if identifier not in row["resource_bindings"]["source_ids"]:
                self._derived_source(c, user, row, identifier)
        if unit_ids and (operation is None or operation not in row["resource_bindings"]["unit_root_operations"]):
            raise AccessError("单位根操作未取得明确授权。")
        self._bindings(c, user, row["resource_bindings"])
        if row.get("review_binding"):
            current_review = self._review(c, user, row["review_binding"]["id"], row["source_scope"])
            if current_review != row["review_binding"]:
                raise AccessError("固定审批定义已经变化。")
        from hive.enterprise.proposal_adoption import proposal_execution_context
        from hive.enterprise.proposal_tasks import PROPOSAL_TASK_FIELDS

        if any(key in root for key in PROPOSAL_TASK_FIELDS):
            context = proposal_execution_context(self.store, ReadProjection(c), user, task, require_model_phase=False)
            if context is None:
                raise AccessError("企业提案工具缺少实际流程采用依据。")
            if root.get("enterprise_proposal_state") == "modeling":
                proposal_execution_context(self.store, ReadProjection(c), user, task, require_model_phase=True)
                if tool_name in {"enterprise.supplier.source.create", "enterprise.supplier.source.apply",
                                 "enterprise.materials.attach", "enterprise.review.submit"}:
                    raise AccessError("生成阶段只能读取业务资料，实际业务写入须等待强验证产物。")
            else:
                from hive.enterprise.proposal_worker import admit_proposal_operation

                admit_proposal_operation(self.store, c, user, task, record, recorded)
        return {"user": user, "task": task, "root": root, "delegation": row, "grant": grant}
