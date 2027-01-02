import io
from concurrent.futures import ThreadPoolExecutor

import pytest
from test_enterprise_tool_adapter_support import adapter_case as adapter_fixture
from test_enterprise_tool_adapter_support import supplier_context  # noqa: F401
from test_enterprise_tool_adapters import attach, create
from test_supplier_support import decimal_case, decimal_pg_url  # noqa: F401

from hive.enterprise.tool_intents import INTENTS
from hive.store import AccessError, ConflictError

adapter_case = adapter_fixture


def test_unit_root_has_no_fake_anchor_and_current_unit_binding_is_required(adapter_case):
    c = adapter_case
    args = {
        "intent_id": "unit-category",
        "request": {
            "reason": "本人明确组织的内部供应品类提案",
            "data": {
                "operation": "category_define",
                "organization_unit_id": c.c.unit["id"],
                "code": "LOCAL-CATEGORY",
                "label": "实际本地设备类别",
                "rule_version": "internal_v1",
            },
        },
    }
    receipt = c.run("enterprise.supplier.source.create", args)
    intent = c.intent(receipt)
    assert intent["anchor_id"] is None and intent["request"]["anchor_id"] is None
    assert (
        c.run("enterprise.supplier.command.status", {"intent_id": "unit-category", "action": "create"})[
            "status"
        ]
        == "committed"
    )
    assert c.intent(c.run("enterprise.supplier.source.create", args))["origin"] == intent["origin"]
    c.delegation_service.narrow(
        c.user,
        c.delegation["id"],
        {
            "version": c.delegation["version"],
            "tool_names": ["enterprise.supplier.command.status", "enterprise.supplier.source.read"],
            "supplier_operations": ["category_define"],
            "resource_bindings": {},
            "allow_descendants": False,
            "expires_at": None,
            "reason": "本人撤回该组织操作与读取范围",
        },
    )
    with pytest.raises(AccessError):
        c.run("enterprise.supplier.command.status", {"intent_id": "unit-category", "action": "create"})
    with pytest.raises(AccessError):
        c.run("enterprise.supplier.source.read", {"source_id": intent["outcome"]["source_id"]})
    assert c.c.records.get(c.user, intent["outcome"]["source_id"])["id"] == intent["outcome"]["source_id"]


def test_action_namespaces_keep_short_intent_separate_and_changed_material_conflicts(adapter_case):
    c = adapter_case
    _, _, created, source = create(c, "same-shortname")
    args, _, attached, _ = attach(c, source, "same-shortname")
    assert created["id"] != attached["id"] and created["domain_key"] != attached["domain_key"]
    with pytest.raises(ConflictError):
        c.run(
            "enterprise.materials.attach",
            {**args, "origin": {**args["origin"], "display_name": "a-different-approved-purpose.txt"}},
        )
    assert len(c.c.store.list(INTENTS, c.user)) == 2
    assert len(c.c.materials.list(c.user, source["id"])) == 1


@pytest.mark.parametrize(
    "field", ["scope", "extra_values", "idempotency_key", "execution_origin", "tenant_id", "actor_kind"]
)
def test_model_cannot_supply_server_authority_or_domain_key_fields(adapter_case, field):
    c = adapter_case
    args = c.registration()
    args["request"][field] = "untrusted-model-value"
    with pytest.raises(ValueError):
        c.run("enterprise.supplier.source.create", args)
    assert not c.c.store.list(INTENTS, c.user)


def test_current_source_changed_before_submit_does_not_commit_a_different_snapshot(adapter_case, monkeypatch):
    c = adapter_case
    _, _, _, source = create(c)
    _, _, _, source = attach(c, source)
    args = {"intent_id": "stale-submit", "source_id": source["id"], "source_version": source["version"]}
    original = c.adapter.processes.start

    def user_changes_before_actual_transaction(*a, **kw):
        def human_upload():
            return c.c.materials.upload(
                c.user,
                source["id"],
                source["version"],
                "independent-user-file",
                "user-additional-evidence.txt",
                io.BytesIO(b"actual independent user extra evidence"),
            )

        with ThreadPoolExecutor(max_workers=1) as pool:
            pool.submit(human_upload).result(timeout=10)
        return original(*a, **kw)

    monkeypatch.setattr(c.adapter.processes, "start", user_changes_before_actual_transaction)
    with pytest.raises(ConflictError):
        c.run("enterprise.review.submit", args)
    assert c.c.records.get(c.user, source["id"])["status"] == "draft"
    assert c.c.records.get(c.user, source["id"])["version"] == source["version"] + 1
    assert not [p for p in c.c.store.list("enterprise_processes", c.user) if p["record_id"] == source["id"]]
    intents = [row for row in c.c.store.list(INTENTS, c.user) if row["action"] == "review.submit"]
    assert len(intents) == 1 and not intents[0]["committed"]
