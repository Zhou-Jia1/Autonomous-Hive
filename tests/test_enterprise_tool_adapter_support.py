"""Real public services and persisted decisions; no approved/fact SQL inserts."""

import uuid
from types import SimpleNamespace

import pytest
from test_supplier_support import new_purchase
from test_supplier_support import supplier_context as supplier_fixture

from hive.enterprise.supplier_governance_contract import OPERATION_SOURCE
from hive.enterprise.tool_adapters import RESULT_REFS, EnterpriseToolAdapters
from hive.enterprise.tool_delegations import EnterpriseDelegationService
from hive.enterprise.tool_intents import INTENTS
from hive.enterprise.tool_invocation import EnterpriseInvocationService, input_digest
from hive.enterprise.tool_models import TOOL_NAMES
from hive.tools import Tools

supplier_context = supplier_fixture
key = lambda: uuid.uuid4().hex


@pytest.fixture
def adapter_case(supplier_context):
    c = supplier_context
    user = c.store.principal(c.user.user_id)
    purchase = new_purchase(c)
    definition = c.processes.create_definition(
        user,
        {
            "name": "本人固定的实际逐人标准审核",
            "nodes": [
                {
                    "id": "review",
                    "type": "approval",
                    "approval": "all",
                    "assignee_ids": [user.user_id],
                    "next": "end",
                },
                {"id": "end", "type": "end"},
            ],
        },
    )
    grant = c.store.create(
        "grants", {"name": "精确企业工具授权", "tools": list(TOOL_NAMES), "revoked": False}, user
    )
    task = c.store.create(
        "tasks",
        {
            "title": "本人私有企业提案",
            "goal": "真实供应商提案",
            "mode": "hybrid",
            "status": "paused",
            "grant_id": grant["id"],
            "goal_version": 1,
            "policy_version": 1,
            "step": 0,
            "lease_epoch": 1,
        },
        user,
    )
    delegation_service = EnterpriseDelegationService(c.store)
    delegation = delegation_service.create(
        user,
        {
            "root_task_id": task["id"],
            "tool_names": list(TOOL_NAMES),
            "supplier_operations": list(OPERATION_SOURCE),
            "resource_bindings": {
                "supplier_ids": [c.supplier["id"]],
                "purchase_ids": [purchase["id"]],
                "unit_ids": [c.unit["id"]],
                "unit_root_operations": ["category_define", "scope_policy"],
            },
            "source_scope": "team",
            "review_definition_id": definition["id"],
            "allow_descendants": False,
            "reason": "本人按当前资料明确授权，审批仍独立进行",
            "idempotency_key": key(),
        },
    )
    c.store.update("tasks", task["id"], user, {"status": "running"})
    tools = Tools(c.store, c.store.data_dir)
    adapter = EnterpriseToolAdapters(
        c.store,
        supplier=c.governance,
        record_materials=c.materials,
        processes=c.processes,
        task_materials=tools.materials,
        workspace_resolver=tools.workspace,
    )

    def mint(tool, arguments):
        current = c.store.get("tasks", task["id"], user)
        decision = c.store.create(
            "decisions",
            {
                "status": "recorded",
                "goal_version": 1,
                "policy_version": 1,
                "step": 0,
                "decision": {"action": "tool", "tool": tool, "arguments": arguments},
            },
            user,
            task_id=task["id"],
        )
        operation = c.store.create(
            "operations",
            {
                "name": tool,
                "arguments": arguments,
                "operation_key": key(),
                "input_digest": input_digest(tool, arguments),
                "decision_id": decision["id"],
                "status": "started",
                "step": 0,
                "grant_version": grant["version"],
                "grant_id": grant["id"],
                "lease_epoch": current["lease_epoch"],
                "task_goal_version": 1,
                "policy_version": 1,
                "owner_identity_version": user.identity_version,
            },
            user,
            task_id=task["id"],
        )
        return EnterpriseInvocationService(c.store).mint(user, task["id"], operation["id"], delegation["id"])

    def run(tool, arguments):
        return adapter.execute(mint(tool, arguments), arguments)

    def intent(receipt):
        reference = c.store.get(RESULT_REFS, receipt["reference_id"], user)
        return c.store.get(INTENTS, reference["selector"]["intent_id"], user)

    def registration(name="register-a"):
        args = {
            "intent_id": name,
            "request": {
                "reason": "实际内部登记提案，不是官方认证",
                "data": {
                    "operation": "registration",
                    "supplier_id": c.supplier["id"],
                    "jurisdiction": "LOCAL",
                    "identity_value": "DECLARED-" + key(),
                    "legal_name": "内部资料声明主体",
                    "submitted_date": c.today,
                    "responsible_user_id": user.user_id,
                },
            },
        }
        return args

    return SimpleNamespace(**locals())
