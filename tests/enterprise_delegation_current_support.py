"""Current formal derived-source fixtures; trusted inspection and disk damage are explicit.

No helper inserts approved records, fake intents, or a positive resource binding.
The only raw UPDATE models negative physical corruption after a valid invocation
has already been minted. It is not a supported user or domain write channel.
"""
import json
import uuid

from test_supplier_support import attach_governance

from hive.enterprise.records import stable_id
from hive.enterprise.tool_adapters import RESULT_REFS, EnterpriseToolAdapters
from hive.enterprise.tool_api import EnterpriseToolControl
from hive.enterprise.tool_intents import INTENTS, EnterpriseToolIntents
from hive.tools import Tools


def inspect_document(c, kind, identifier):
    """Trusted test inspector only; never claim a revoked user's public read."""
    return c.store.system_get(kind, identifier, c.user.tenant_id)


def damage_document(c, kind, identifier, changes):
    """Negative-only physical fault, separate from ordinary update semantics."""
    assert kind in {"tasks", "enterprise_records", "enterprise_tool_resource_bindings", INTENTS}
    assert set(changes) <= {"scope", "owner_identity_version", "supplier_operation", "execution_origin",
                            "outcome", "request_digest", "source_scope", "enterprise_protection_protocol"}
    with c.store._transaction() as connection:
        row = connection.execute("SELECT * FROM documents WHERE kind=? AND id=? AND tenant_id=?",
                                 (kind, identifier, c.user.tenant_id)).fetchone()
        assert row is not None
        fields = json.loads(row["data"]) if isinstance(row["data"], str) else dict(row["data"])
        content = dict(changes)
        scope = content.pop("scope", row["scope"])
        fields.update(content)
        # Keep the physical version/event history unchanged deliberately. A
        # digest/provenance check must not accept this as a legitimate revision.
        connection.execute("UPDATE documents SET data=?,scope=? WHERE kind=? AND id=? AND tenant_id=?",
                           (c.store._json(fields), scope, kind, identifier, c.user.tenant_id))


def owner_metadata(c):
    return EnterpriseToolControl(c.store).status(c.user, c.task["id"])


def formal_derived_fixture(c):
    """Actual master original/manual approval -> minted adapter source.create.

    The source, initial revision, protected origin, committed intent, generated
    domain command, outcome and resource binding are written by the real hooks.
    No source approval/apply or paid model call is part of this draft-read test.
    """
    attach_governance(c)
    c.gov_file(c.supplier, content=b"Actual current delegation synthetic operating-master original")
    c.supplier = c.gov_approve(c.supplier)
    c.running()
    tools = Tools(c.store, c.store.data_dir)
    adapter = EnterpriseToolAdapters(c.store, supplier=c.governance, record_materials=c.materials,
        processes=c.processes, task_materials=tools.materials, workspace_resolver=tools.workspace)
    request = {"intent_id":"delegation-source-"+uuid.uuid4().hex,
        "request":{"reason":"Real formal adapter draft for current delegation integrity tests",
            "data":{"operation":"registration","supplier_id":c.supplier["id"],"jurisdiction":"LOCAL",
                "identity_value":"DECLARED-"+uuid.uuid4().hex,"legal_name":"Current synthetic supplier",
                "submitted_date":"2026-11-12","responsible_user_id":c.user.user_id}}}
    _, operation = c.intent(tool="enterprise.supplier.source.create", arguments=request)
    receipt = adapter.execute(c.mint(operation), request)
    reference = c.store.get(RESULT_REFS, receipt["reference_id"], c.user)
    intent = c.store.get(INTENTS, reference["selector"]["intent_id"], c.user)
    assert intent["protocol"] == "enterprise_tool_intent_v1" and intent["committed"] is True
    source = c.records.get(c.user, intent["outcome"]["source_id"])
    binding_id = stable_id(c.user.tenant_id, c.task["id"], c.delegation["id"], "supplier_source", source["id"])
    binding = c.store.get("enterprise_tool_resource_bindings", binding_id, c.user)
    assert source["scope"] == "private" and source["execution_origin"] == intent["origin"]
    assert source["execution_origin"]["protocol"] == "enterprise_invocation_v1"
    assert binding["intent_id"] == intent["id"] and binding["request_digest"] == intent["request_digest"]
    return source, binding, intent, EnterpriseToolIntents(c.store).validate_derived_source
