"""Private original intents and hooks for an actual domain transaction.

These helpers are inert for ordinary user calls. Agent calls require a sealed
adapter scope; host services must declare and implement EFFECTS_PROTOCOL.
"""

from contextlib import contextmanager
from contextvars import ContextVar
from copy import deepcopy
from dataclasses import dataclass, field

from hive.enterprise.records import RECORDS, lock_key, stable_id
from hive.enterprise.revenue_base import ReadProjection
from hive.enterprise.supplier_governance_base import SupplierGovernanceBase
from hive.enterprise.supplier_governance_contract import APPLY_ACTION, COMMANDS, CREATE_ACTION, POLICIES
from hive.enterprise.tool_delegations import RESOURCE_BINDINGS, EnterpriseDelegationService
from hive.enterprise.tool_invocation import current_invocation, input_digest, require_minted
from hive.enterprise.tool_models import TOOL_INPUTS, DerivedResourceBinding, DerivedSourceValidation
from hive.store import AccessError, ConflictError, Principal, utc_now

INTENTS = "enterprise_tool_intents"
PROTOCOL = "enterprise_tool_intent_v1"
EFFECTS_PROTOCOL = "enterprise_tool_effects_v1"
ACTIONS = {"source.create", "source.apply", "materials.attach", "review.submit"}
_EFFECT = ContextVar("enterprise_tool_effect", default=None)


def resources_from_refs(base, c, user, record_ids, fact_refs=(), *, unit_ids=()):
    """Current/first closure plus formally authorized historical issue scopes.

    A real frozen unassigned stamp is different from an old unstamped promise
    with unknown attribution. Never infer old scope from today's mapping.
    """
    from hive.enterprise.supplier_governance_contract import FACT_KINDS, ORIGIN_SCOPES
    from hive.enterprise.supplier_state import SupplierState

    state = SupplierState(base.store, base.materials)
    ids = set(base.context(c, user, record_ids, fact_refs))
    suppliers, purchases, scopes = set(), set(), set()
    seen_records, seen, pending = set(), set(), set(base.refs(fact_refs))
    issues = {"enterprise_purchase_order_issues", "enterprise_procurement_lot_order_issues"}
    while ids - seen_records or pending - seen:
        for identifier in sorted(ids - seen_records):
            row = base.record(c, user, identifier)
            seen_records.add(identifier)
            if row["object_key"] == "supplier":
                suppliers.add(identifier)
            if row["object_key"] == "purchase_request":
                purchases.add(identifier)
            # context has already authorized both record versions. Include the
            # fact references from both, not only the initial caller's list.
            historical = base.revision_record(c, user, row, base.first(c, user, row))
            pending.update(base.record_refs(row)[1])
            pending.update(base.record_refs(historical)[1])
        for kind, identifier in sorted(pending - seen):
            row = base.raw(c, user, kind, identifier)
            seen.add((kind, identifier))
            if kind in FACT_KINDS:
                if row.get("scope_key") is not None:
                    if not isinstance(row["scope_key"], str) or not row["scope_key"]:
                        raise ConflictError("治理事实缺少完整实际范围。")
                    scopes.add(row["scope_key"])
                if row.get("scope_keys") is not None:
                    if not isinstance(row["scope_keys"], list) or any(
                        not isinstance(key, str) or not key for key in row["scope_keys"]
                    ):
                        raise ConflictError("治理事实的实际范围集合不完整。")
                    scopes.update(row["scope_keys"])
            pending.update(base.refs(row.get("fact_refs", [])))
            if kind not in issues:
                continue
            # This validates the real issue/source marker and the exact frozen
            # mapping, policy, admission and current/first ACL. No current gate.
            basis = state.authorize_issue_basis(c, user, row)
            suppliers.add(row["supplier_id"])
            origins = state.issue_origins(row)
            purchases.update(origins)
            extra = set()
            if basis is not None:
                scopes.update(item["scope_key"] for item in basis["scopes"])
                for item in basis["origin_mappings"]:
                    if item["mapping_id"] is not None:
                        extra.update(
                            {
                                (ORIGIN_SCOPES, item["mapping_id"]),
                                (POLICIES, item["policy_id"]),
                                ("enterprise_supplier_admissions", item["admission_id"]),
                            }
                        )
            for purchase_id in sorted(origins):
                original = state.historical_mapping(c, user, purchase_id, row)
                if original is None:
                    if basis is None:
                        raise ConflictError("旧发行尚无首次正式范围指定，不能按空范围处理。")
                    # A checked new frozen-null origin stays unassigned even
                    # after a later formal mapping exists; it is not unknown.
                    continue
                extra.add((ORIGIN_SCOPES, original["id"]))
                extra.update(base.refs(original.get("historical_fact_refs", [])))
            if extra:
                ids.update(base.context(c, user, fact_refs=extra))
                pending.update(extra)
    return {
        "supplier_ids": sorted(suppliers),
        "purchase_ids": sorted(purchases),
        "scope_keys": sorted(scopes),
        "unit_ids": sorted(set(unit_ids)),
    }


def source_resources(base, c, user, source):
    payload = base.payload(source["object_key"], source["values"]["supplier_data"])
    request = payload["data"]["request"]
    data = request["data"]
    units = []
    if data["operation"] in {"category_define", "scope_policy"}:
        units.append(data["organization_unit_id"])
        first = base.revision_record(c, user, source, base.first(c, user, source))
        original = base.payload(first["object_key"], first["values"]["supplier_data"])
        units.append(original["data"]["request"]["data"]["organization_unit_id"])
    return resources_from_refs(
        base, c, user, {*payload["record_ids"], source["id"]}, payload["fact_refs"], unit_ids=units
    )


class EnterpriseToolIntents:
    def __init__(self, store):
        self.store = store
        self.base = SupplierGovernanceBase(store)
        self.delegations = EnterpriseDelegationService(
            store, derived_source_validator=self.validate_derived_source
        )

    @staticmethod
    def identifier(invocation, action, name):
        if action not in ACTIONS or not isinstance(name, str) or not name.strip() or len(name) > 100:
            raise ValueError("须使用明确且不超过100字符的原意图名。")
        return stable_id(
            invocation.tenant_id, invocation.root_task_id, invocation.delegation_id, action, name
        )

    def get(self, c, user, identifier):
        return self.store._get(ReadProjection(c), INTENTS, identifier, user)

    def find(self, c, user, invocation, action, name):
        identifier = self.identifier(invocation, action, name)
        row = (
            ReadProjection(c)
            .execute(
                "SELECT id FROM documents WHERE kind=? AND id=? AND tenant_id=?",
                (INTENTS, identifier, user.tenant_id),
            )
            .fetchone()
        )
        return self.get(c, user, identifier) if row else None

    def prepare(self, invocation, action, name, dto, domain_request, *, operation, resources, anchor=None):
        require_minted(invocation, self.store)
        identifier = self.identifier(invocation, action, name)
        digest = stable_id(dto)
        with self.store._transaction() as c:
            admitted = self.delegations.admit(
                c, invocation, tool_name=invocation.tool_name, operation=operation, **resources
            )
            user = admitted["user"]
            lock_key(self.store, c, identifier)
            row = self.find(c, user, invocation, action, name)
            if row:
                if row["dto_digest"] != digest:
                    raise ConflictError("原意图已用于不同内容、材料或业务版本。")
                self._check_owner(row, invocation)
                return row
            domain_key = stable_id("enterprise-tool-domain-key-v1", identifier)
            request = {**domain_request, "idempotency_key": domain_key}
            origin = {**invocation.provenance(), "intent_id": identifier, "intent_action": action}
            if action == "materials.attach":
                declared = request["material_origin"]
                origin["material_origin"] = {
                    "kind": declared["kind"],
                    "sha256": declared["expected_sha256"],
                    "bytes": declared["expected_bytes"],
                    "root_task_id": invocation.root_task_id,
                    "statement": "任务输入原件"
                    if declared["kind"] == "task_input"
                    else "工作区生成的提案说明，非官方、银行或外部认证证明。",
                }
            return self.store._create(
                c,
                INTENTS,
                {
                    "protocol": PROTOCOL,
                    "root_task_id": invocation.root_task_id,
                    "delegation_id": invocation.delegation_id,
                    "owner_identity_version": invocation.identity_version,
                    "intent_shortname": name,
                    "action": action,
                    "tool_name": invocation.tool_name,
                    "supplier_operation": operation,
                    "dto": dto,
                    "dto_digest": digest,
                    "request_digest": stable_id(request),
                    "request": request,
                    "domain_key": domain_key,
                    "domain_action": {
                        "source.create": CREATE_ACTION,
                        "source.apply": APPLY_ACTION,
                        "materials.attach": "record_material_upload",
                        "review.submit": "enterprise_process_start",
                    }[action],
                    "anchor_id": anchor,
                    "resources": resources,
                    "origin": origin,
                    "status": "prepared",
                    "committed": False,
                    "outcome": None,
                },
                user,
                "private",
                invocation.root_task_id,
                identifier,
            )

    @staticmethod
    def _check_owner(row, invocation):
        if (
            row.get("protocol") != PROTOCOL
            or row["tenant_id"] != invocation.tenant_id
            or row["owner_id"] != invocation.effective_user_id
            or row["scope"] != "private"
            or row["task_id"] != invocation.root_task_id
            or row["delegation_id"] != invocation.delegation_id
            or row["owner_identity_version"] != invocation.identity_version
        ):
            raise AccessError("原业务意图不属于当前执行绑定。")

    @contextmanager
    def effect_scope(self, invocation, intent, *, read_only=False):
        require_minted(invocation, self.store)
        self._check_owner(intent, invocation)
        if _EFFECT.get() is not None:
            raise AccessError("企业副作用不能替换嵌套原意图。")
        effect = _Effect(self, invocation, intent["id"], intent["action"], read_only=read_only)
        token = _EFFECT.set(effect)
        try:
            yield effect
        finally:
            _EFFECT.reset(token)

    def validate_derived_source(self, c, user, delegation, binding, source):
        row = self.get(c, user, binding["intent_id"])
        request = row.get("request", {})
        origin = row.get("origin")
        outcome = row.get("outcome") or {}
        if (
            not isinstance(origin, dict)
            or row.get("protocol") != PROTOCOL
            or row.get("action") != "source.create"
            or not row.get("committed")
            or row["delegation_id"] != delegation["id"]
            or row["scope"] != "private"
            or row["owner_id"] != user.user_id
            or row["task_id"] != delegation["root_task_id"]
            or row["owner_identity_version"] != binding["owner_identity_version"]
            or outcome.get("source_id") != source["id"]
            or outcome.get("result_kind") != RECORDS
            or outcome.get("result_id") != source["id"]
            or binding["request_digest"] != row["request_digest"]
            or row["request_digest"] != stable_id(request)
            or row.get("dto_digest") != stable_id(row.get("dto"))
            or source.get("execution_origin") != origin
            or origin.get("operation_id") != binding["origin_operation_id"]
        ):
            raise AccessError("派生来源没有一致的已提交原意图。")
        payload = self.base.payload(source["object_key"], source["values"]["supplier_data"])
        first = self.base.first(c, user, source)
        marker = {"protocol": "enterprise_tool_source_v1", "origin_digest": stable_id(origin)}
        if (
            payload["data"]["request"] != request
            or source["values"].get("request_digest") != row["request_digest"]
            or first.get("execution_origin") != origin
            or source.get("bridge_origin_required") != marker
            or first.get("bridge_origin_required") != marker
        ):
            raise AccessError("派生来源与原始请求或执行链不一致。")
        operation = self.base.raw(c, user, "operations", origin["operation_id"])
        try:
            original_dto = TOOL_INPUTS["enterprise.supplier.source.create"].model_validate(
                operation.get("arguments")
            )
        except ValueError:
            raise AccessError("原始操作没有正式治理DTO。") from None
        if (
            operation["owner_id"] != user.user_id
            or operation["scope"] != "private"
            or operation["task_id"] != origin.get("task_id")
            or operation.get("name") != "enterprise.supplier.source.create"
            or operation.get("operation_key") != origin.get("operation_key")
            or operation.get("input_digest") != origin.get("input_digest")
            or operation.get("input_digest") != input_digest(operation["name"], operation["arguments"])
            or operation.get("decision_id") != origin.get("decision_id")
            or original_dto.intent_id != row["intent_shortname"]
            or stable_id(original_dto.model_dump(exclude={"intent_id"})) != row["dto_digest"]
        ):
            raise AccessError("原始操作与持久意图不一致。")
        command_id = stable_id(
            user.tenant_id, "supplier-governance-command", CREATE_ACTION, row["domain_key"]
        )
        command = self.base.raw(c, user, COMMANDS, command_id)
        if (
            not command.get("generated")
            or command.get("fingerprint") != row["request_digest"]
            or command.get("source_id") != source["id"]
            or command.get("result_id") != source["id"]
            or command.get("result_kind") != RECORDS
            or command.get("action") != CREATE_ACTION
        ):
            raise AccessError("派生来源没有正式生成命令。")
        self.base.require_record_refs(c, user, source)
        return DerivedSourceValidation(
            source_id=source["id"],
            supplier_operation=row["supplier_operation"],
            **source_resources(self.base, c, user, source),
        )


@dataclass
class _Effect:
    intents: EnterpriseToolIntents
    invocation: object
    intent_id: str
    action: str
    read_only: bool = False
    admitted_connections: list = field(default_factory=list)
    committed: bool = False


def _effect(store, action=None):
    invocation = current_invocation()
    if invocation is None:
        return None
    effect = _EFFECT.get()
    if (
        effect is None
        or effect.intents.store is not store
        or effect.invocation != invocation
        or (action is not None and effect.action != action)
    ):
        raise AccessError("Agent 副作用缺少受保护原意图事务。")
    require_minted(invocation, store)
    return effect


def admit_tool_effect(c, store, user, *, action=None):
    invocation = current_invocation()
    if (
        invocation is not None
        and _EFFECT.get() is None
        and invocation.tool_name
        not in {
            "enterprise.supplier.source.create",
            "enterprise.supplier.source.apply",
            "enterprise.materials.attach",
            "enterprise.review.submit",
        }
    ):
        # Read/preview/status domain methods share Base.admit. The adapter
        # checks their actual bound resources both before and after the read.
        admitted = EnterpriseToolIntents(store).delegations.admit(
            c, invocation, tool_name=invocation.tool_name
        )
        if (user.user_id, user.tenant_id, user.identity_version) != (
            admitted["user"].user_id,
            admitted["user"].tenant_id,
            admitted["user"].identity_version,
        ):
            raise AccessError("领域读取身份与原调用不一致。")
        return admitted["user"]
    effect = _effect(store, action)
    if effect is None:
        return user
    intents = effect.intents
    admitted = intents.delegations.admit(c, effect.invocation, tool_name=effect.invocation.tool_name)
    current = admitted["user"]
    if (
        current.user_id != user.user_id
        or current.tenant_id != user.tenant_id
        or user.identity_version != current.identity_version
    ):
        raise AccessError("实际领域身份与原调用不一致。")
    if not effect.read_only:
        lock_key(store, c, effect.intent_id)
    row = intents.get(c, current, effect.intent_id)
    intents.delegations.admit(
        c,
        effect.invocation,
        tool_name=effect.invocation.tool_name,
        operation=row["supplier_operation"],
        **row["resources"],
    )
    intents._check_owner(row, effect.invocation)
    if row["request_digest"] != stable_id(row["request"]) or row["dto_digest"] != stable_id(row["dto"]):
        raise ConflictError("原意图内容摘要不一致。")
    if not effect.read_only and not row["committed"] and row["status"] != "dispatched":
        store._update(c, row, current, {"status": "dispatched"}, row["version"])
    if not any(old is c for old in effect.admitted_connections):
        effect.admitted_connections.append(c)
    return current


def tool_execution_origin(c, store):
    effect = _effect(store)
    if effect is None:
        return None
    if effect.read_only:
        raise AccessError("原意图状态恢复不能创建新的业务对象。")
    if not any(old is c for old in effect.admitted_connections):
        raise AccessError("必须先在领域事务内核验原意图。")
    user = Principal(
        effect.invocation.effective_user_id,
        effect.invocation.tenant_id,
        "",
        "",
        identity_version=effect.invocation.identity_version,
    )
    return deepcopy(effect.intents.get(c, user, effect.intent_id)["origin"])


def commit_tool_effect(c, store, user, *, action, source_id, result_kind, result_id, source_version):
    effect = _effect(store, action)
    if effect is None:
        return None
    if effect.read_only:
        raise AccessError("原意图只读恢复不能登记新副作用。")
    if not any(old is c for old in effect.admitted_connections):
        raise AccessError("企业结果必须在同一已准入事务提交。")
    intents = effect.intents
    row = intents.get(c, user, effect.intent_id)
    outcome = {
        "source_id": source_id,
        "source_version": source_version,
        "result_kind": result_kind,
        "result_id": result_id,
    }
    if row.get("committed"):
        if any(row["outcome"].get(k) != v for k, v in outcome.items() if k != "source_version"):
            raise ConflictError("原意图已有其他不可覆盖结果。")
        effect.committed = True
        return row
    source = intents.base.record(c, user, source_id)
    pending_binding = None
    if action == "source.create":
        if (
            result_kind != RECORDS
            or result_id != source_id
            or source.get("execution_origin") != row["origin"]
        ):
            raise ConflictError("来源必须与首次受保护执行来源同事务创建。")
        payload = intents.base.payload(source["object_key"], source["values"]["supplier_data"])
        if payload["data"]["request"] != row["request"]:
            raise ConflictError("正式来源与原意图不一致。")
        actual_resources = source_resources(intents.base, c, user, source)
        intents.delegations.admit(
            c,
            effect.invocation,
            tool_name=effect.invocation.tool_name,
            operation=row["supplier_operation"],
            **actual_resources,
        )
        command_id = stable_id(
            user.tenant_id, "supplier-governance-command", CREATE_ACTION, row["domain_key"]
        )
        cmd = intents.base.raw(c, user, COMMANDS, command_id)
        if (
            not cmd.get("generated")
            or cmd["result_id"] != source_id
            or cmd["fingerprint"] != row["request_digest"]
        ):
            raise ConflictError("来源缺少同事务正式生成回执。")
        binding = DerivedResourceBinding(
            protocol="enterprise_tool_resource_binding_v1",
            tenant_id=user.tenant_id,
            root_task_id=row["root_task_id"],
            delegation_id=row["delegation_id"],
            owner_user_id=user.user_id,
            owner_identity_version=user.identity_version,
            resource_kind="supplier_source",
            resource_id=source_id,
            intent_id=row["id"],
            origin_operation_id=row["origin"]["operation_id"],
            supplier_operation=row["supplier_operation"],
            source_scope=source["scope"],
            request_digest=row["request_digest"],
            created_at=utc_now(),
        ).model_dump()
        identifier = stable_id(
            user.tenant_id, row["root_task_id"], row["delegation_id"], "supplier_source", source_id
        )
        # Store metadata owns tenant_id, rather than a second shadow data field.
        binding.pop("tenant_id")
        binding.pop("created_at")
        pending_binding = (identifier, binding)
    else:
        actual = store._get(ReadProjection(c), result_kind, result_id, user)
        if (
            action in {"materials.attach", "review.submit"}
            and actual.get("execution_origin") != row["origin"]
        ):
            raise ConflictError("材料或流程缺少同事务执行来源。")
        if action == "materials.attach":
            from hive.enterprise.materials import MATERIALS, RecordMaterials

            if (
                result_kind != MATERIALS
                or actual.get("record_id") != source_id
                or result_id != RecordMaterials.identifier(user.tenant_id, source_id, row["domain_key"])
                or any(actual.get(k) != v for k, v in row["request"]["metadata"].items())
                or actual.get("name") != row["request"]["name"]
            ):
                raise ConflictError("实际材料与原意图的来源、字节或摘要不一致。")
        if action == "review.submit":
            from hive.enterprise.processes import PROCESSES

            if (
                result_kind != PROCESSES
                or actual.get("record_id") != source_id
                or actual.get("snapshot_version") != row["dto"]["source_version"]
                or actual.get("definition_id") != row["request"]["definition_id"]
            ):
                raise ConflictError("实际人工流程与原意图的来源版本不一致。")
        if action == "source.apply":
            command_id = stable_id(
                user.tenant_id, "supplier-governance-command", APPLY_ACTION, row["domain_key"]
            )
            cmd = intents.base.raw(c, user, COMMANDS, command_id)
            if cmd["result_id"] != result_id or cmd["result_kind"] != result_kind:
                raise ConflictError("生效结果缺少正式原命令。")
    saved = store._update(
        c,
        row,
        user,
        {
            "status": "waiting_review" if action == "review.submit" else "committed",
            "committed": True,
            "outcome": outcome,
            "committed_at": utc_now(),
        },
        row["version"],
    )
    # A task read gate must never observe an uncommitted intent behind a newly
    # inserted binding, even from another read in this same transaction.
    if pending_binding is not None:
        identifier, binding = pending_binding
        store._create(
            c, RESOURCE_BINDINGS, binding, user, "private", row["root_task_id"], identifier, trusted=True
        )
    effect.committed = True
    return saved
