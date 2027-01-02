"""Real PostgreSQL quote identity change before versionless submission."""
import copy
from concurrent.futures import ThreadPoolExecutor
from threading import Event

import pytest
from test_supplier_quote_gate import quote_request, snapshot
from test_supplier_support import decimal_case, decimal_pg_url, key, mapped_admission, register_supplier  # noqa: F401
from test_supplier_support import supplier_context as supplier_fixture

from hive.auth import Auth
from hive.enterprise.records import RecordService, stable_id
from hive.store import ConflictError

supplier_context = supplier_fixture


def test_actual_concurrent_quote_supplier_edit_is_relocked_before_versionless_submit(supplier_context, monkeypatch):
    c = supplier_context
    setup = mapped_admission(c)
    second = c.new_supplier(name="实际新增报价接续供应商")
    register_supplier(c, second)
    conditional = copy.deepcopy(setup.admission.create_body["data"])
    conditional.update(supplier_id=second["id"], decision="conditional",
                       limits=[{"operation": "quote_edit", "currency": "CNY", "maximum_amount": "50"}])
    c.gov_applied(conditional)
    auth = Auth(c.store)
    member, _ = auth.register(key()+"@host-review.test", "isolated host review password", "实际报价资料责任人",
                              invite_token=auth.invite(c.user))
    body = quote_request(c, setup)
    quote = c.records.create(member, body)
    c.gov_file(quote, actor=member)
    quote = c.records.get(member, quote["id"])
    definition = c.processes.create_definition(c.user, {"name": "报价接续实际人工审核", "object_key": "supplier_quote",
        "nodes": [{"id": "review", "type": "approval", "assignee_ids": [member.user_id], "next": "end"},
                  {"id": "end", "type": "end"}]})
    discovered, edited = Event(), Event()
    old_lock, old_require = RecordService._lock_supplier_quote, RecordService._require_supplier_quote
    observations = []

    def hold_after_discovery(service, connection, principal, record, values=None):
        if principal.user_id == member.user_id and record.get("id") == quote["id"]:
            assert record["values"]["supplier_id"] == c.supplier["id"]
            discovered.set()
            assert edited.wait(20), "the actual concurrent edit must commit before resuming submit"
        return old_lock(service, connection, principal, record, values)

    def inspect_before_gate(service, connection, principal, record, operation, values=None):
        if operation == "quote_submit" and principal.user_id == member.user_id:
            assert record["values"]["supplier_id"] == second["id"]
            if hasattr(c.store, "pool"):
                lock_id = stable_id(c.user.tenant_id, "supplier-governance-supplier-lock", second["id"])
                hashed = connection.execute("SELECT hashtextextended(?,0) AS h", (lock_id,)).fetchone()["h"] & ((1<<64)-1)
                held = connection.execute("SELECT COUNT(*) AS n FROM pg_locks WHERE pid=pg_backend_pid() "
                    "AND locktype='advisory' AND classid::bigint=? AND objid::bigint=? AND objsubid=1",
                    (hashed>>32, hashed & ((1<<32)-1))).fetchone()["n"]
                assert held == 1, "actual new supplier head must already be held before the write gate"
            observations.append("fresh_actual_supplier_rechecked_after_concurrent_commit")
        return old_require(service, connection, principal, record, operation, values)

    monkeypatch.setattr(RecordService, "_lock_supplier_quote", hold_after_discovery)
    monkeypatch.setattr(RecordService, "_require_supplier_quote", inspect_before_gate)
    if hasattr(c.store, "pool"):
        with ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(c.processes.start, member, {"record_id": quote["id"], "definition_id": definition["id"],
                                                            "idempotency_key": key()})
            try:
                assert discovered.wait(20)
                changed = c.records.edit(c.user, quote["id"], {"version": quote["version"],
                    "values": {**body["values"], "supplier_id": second["id"]}})
                before = snapshot(c)
            finally:
                edited.set()
            with pytest.raises(ConflictError, match="附条件"):
                future.result(timeout=25)
    else:
        # SQLite BEGIN IMMEDIATE serializes writers before discovery. Do not
        # invent the PostgreSQL interleaving by waiting inside its write lock.
        monkeypatch.setattr(RecordService, "_lock_supplier_quote", old_lock)
        changed = c.records.edit(c.user, quote["id"], {"version": quote["version"],
            "values": {**body["values"], "supplier_id": second["id"]}})
        before = snapshot(c)
        with pytest.raises(ConflictError, match="附条件"):
            c.processes.start(member, {"record_id": quote["id"], "definition_id": definition["id"],
                                      "idempotency_key": key()})
    assert observations == ["fresh_actual_supplier_rechecked_after_concurrent_commit"]
    assert snapshot(c) == before
    current = c.records.get(member, quote["id"])
    assert current["version"] == changed["version"] and current["values"]["supplier_id"] == second["id"]
    assert current["status"] == "draft" and current["active_process_id"] is None
