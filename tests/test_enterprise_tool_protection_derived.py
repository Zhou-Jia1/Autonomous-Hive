import pytest
from test_enterprise_tool_adapter_support import adapter_case as adapter_fixture
from test_enterprise_tool_adapter_support import supplier_context as supplier_fixture
from test_supplier_support import decimal_case as decimal_fixture
from test_supplier_support import decimal_pg_url as postgres_fixture

from hive.auth import Auth
from hive.enterprise.tool_adapters import RESULT_REFS
from hive.enterprise.tool_intents import INTENTS
from hive.enterprise.tool_read_access import require_task_read
from hive.store import AccessError

adapter_case = adapter_fixture
supplier_context = supplier_fixture
decimal_case = decimal_fixture
decimal_pg_url = postgres_fixture


def test_real_committed_source_binding_is_readable_without_internal_recursion(adapter_case):
    c = adapter_case
    receipt = c.run("enterprise.supplier.source.create",c.registration("real-derived-reader"))
    intent = c.intent(receipt)
    assert intent["committed"]
    source = c.c.records.get(c.user,intent["outcome"]["source_id"])
    with c.c.store._read_snapshot() as connection:
        current = require_task_read(c.c.store,connection,c.user,c.task["id"])
    assert current["delegation_id"] == c.delegation["id"]
    assert c.c.store.get(RESULT_REFS,receipt["reference_id"],c.user)["task_id"] == c.task["id"]
    # Formal team business records retain their ordinary enterprise audience.
    reviewer,_ = Auth(c.c.store).register("reader@derived-protection.test","read protection password","资料审核人",
                                          invite_token=Auth(c.c.store).invite(c.user))
    assert c.c.records.get(reviewer,source["id"])["id"] == source["id"]
    c.c.store.update("grants",c.grant["id"],c.user,{"revoked":True})
    for kind,identifier in ((RESULT_REFS,receipt["reference_id"]),(INTENTS,intent["id"]),("tasks",c.task["id"])):
        with pytest.raises(AccessError):c.c.store.get(kind,identifier,c.user)
    assert c.c.records.get(reviewer,source["id"])["id"] == source["id"]


def test_unknown_or_corrupt_committed_chain_denies_all_old_task_payload(adapter_case):
    c = adapter_case
    receipt = c.run("enterprise.supplier.source.create",c.registration("unknown-derived-reader"))
    intent = c.intent(receipt)
    # Deliberately corrupt a private test database's immutable chain. No public
    # tool/route is given a way to overwrite the intent or forge a business fact.
    with c.c.store._transaction() as connection:
        row = connection.execute("SELECT data FROM documents WHERE kind=? AND id=?",(INTENTS,intent["id"])).fetchone()
        import json
        data = json.loads(row["data"])
        data["outcome"]["source_id"] = "HIDDEN-other-result"
        connection.execute("UPDATE documents SET data=? WHERE kind=? AND id=?",(c.c.store._json(data),INTENTS,intent["id"]))
    with pytest.raises(AccessError) as error:
        c.c.store.get(RESULT_REFS,receipt["reference_id"],c.user)
    assert "HIDDEN" not in str(error.value)
    assert c.c.store.query(INTENTS,c.user,limit=1) == []
