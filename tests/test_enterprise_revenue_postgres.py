"""Revenue invariants against real PostgreSQL, with isolated schemas.

The controlled material helper tests the domain transaction and ACL contract. It is
not evidence of an actual file upload; the API/material tests exercise real files.
An absent PostgreSQL runtime is a test failure, never a skipped acceptance check.
"""

from __future__ import annotations

import os
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import dataclass
from decimal import Decimal

import psycopg
import pytest
from psycopg import sql
from psycopg.conninfo import make_conninfo

from hive.auth import Auth
from hive.enterprise.apps import APP_BY_KEY
from hive.enterprise.permissions import AccessPolicy
from hive.enterprise.processes import ProcessService
from hive.enterprise.records import RECORDS, RecordService
from hive.enterprise.revenue import RevenueService
from hive.enterprise.revenue_base import (
    ACCEPTANCES,
    COMMANDS,
    MATCHES,
    RECEIPTS,
    RECOGNITIONS,
    REVERSALS,
    SOURCES,
)
from hive.postgres import PostgresStore
from hive.store import AccessError, ConflictError, NotFoundError


@pytest.fixture(scope="module")
def revenue_pg_url(tmp_path_factory):
    database_url = os.environ.get("HIVE_TEST_DATABASE_URL")
    if database_url:
        yield database_url
        return
    import pgserver

    server = pgserver.get_server(
        tmp_path_factory.mktemp("revenue-postgres") / "pgdata", cleanup_mode="stop"
    )
    yield server.get_uri()


@pytest.fixture
def revenue_pg_store(tmp_path, revenue_pg_url):
    # Only this test's freshly generated schema is ever dropped.
    schema = "revenue_pg_" + uuid.uuid4().hex
    with psycopg.connect(revenue_pg_url, autocommit=True) as connection:
        connection.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(schema)))
    store = None
    try:
        scoped = make_conninfo(revenue_pg_url, options=f"-c search_path={schema}")
        store = PostgresStore(tmp_path, scoped)
        with store._connect() as connection:
            assert connection.execute("SELECT current_schema() AS schema").fetchone()["schema"] == schema
        yield store
    finally:
        if store is not None:
            store.close()
        with psycopg.connect(revenue_pg_url, autocommit=True) as connection:
            connection.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(sql.Identifier(schema)))


class ControlledFileHelper:
    """An explicit, deterministic material provider for domain-only tests."""

    def __init__(self, store):
        self.store = store
        self.files = {}

    def add(self, user, record, *, scope="team"):
        material = self.store.create("revenue_test_materials", {
            "file_id": "controlled-file-" + uuid.uuid4().hex,
            "sha256": "c" * 64, "bytes": 41, "name": "controlled-delivery.txt",
            "record_id": record["id"],
        }, user, scope=scope)
        identifier = material["id"]
        self.files[identifier] = material["id"]
        return identifier

    def verify(self, user, identifier):
        with self.store._connect() as connection:
            return self.get_locked(connection, user, identifier)

    def get_locked(self, connection, user, identifier):
        document_id = self.files.get(identifier)
        if document_id is None:
            raise NotFoundError("受控测试材料不存在。")
        return self.store._get(connection, "revenue_test_materials", document_id, user)


@dataclass
class RevenueCase:
    store: PostgresStore
    auth: Auth
    owner: object
    second: object
    member: object
    outsider: object
    records: RecordService
    processes: ProcessService
    definition: dict
    materials: ControlledFileHelper
    service: RevenueService

    def approve(self, record, actor=None):
        actor = actor or self.owner
        completed = self.processes.start(actor, {
            "record_id": record["id"], "definition_id": self.definition["id"],
            "idempotency_key": "approve-" + record["id"],
        })
        assert completed["status"] == "completed"
        return self.store.get(RECORDS, record["id"], actor)

    def create(self, key, values, *, actor=None, scope="team"):
        actor = actor or self.owner
        return self.approve(self.records.create(actor, {
            "object_key": key, "title": key + " " + uuid.uuid4().hex[:8],
            "scope": scope, "values": values,
        }), actor)

    def chain(self, *, amount=1000, actor=None, scope="team", contract=None, customer=None):
        actor = actor or self.owner
        customer = customer or self.create("customer", {
            "customer_code": uuid.uuid4().hex, "company_name": "PG受控付款主体",
        }, actor=actor, scope=scope)
        contract = contract or self.create("contract", {
            "counterparty": customer["values"]["company_name"], "amount": format(Decimal(str(amount)), "f"),
            "currency": "CNY", "terms": "固定成果交付后验收确认",
        }, actor=actor, scope=scope)
        obligation = self.create("contract_obligation", {
            "contract_id": contract["id"], "owner": "责任人", "requirement": "交付合同成果",
        }, actor=actor, scope=scope)
        project = self.create("project", {
            "manager": "项目负责人", "due_date": "2026-11-20", "scope": "合同成果交付",
        }, actor=actor, scope=scope)
        deliverable = self.create("deliverable", {
            "project_id": project["id"], "acceptance": "固定文件内容须可核对",
        }, actor=actor, scope=scope)
        material_id = self.materials.add(actor, deliverable, scope=scope)
        return {"customer": customer, "contract": contract, "obligation": obligation,
                "project": project, "deliverable": deliverable, "material_id": material_id}

    def acceptance_request(self, chain, key=None, actor=None):
        actor = actor or self.owner
        body = {"version": chain["deliverable"]["version"],
                "material_id": chain["material_id"], "accepted_date": "2026-11-10",
                "confirmed_by": "人工核验人", "evidence": "受控PG领域材料核验",
                "idempotency_key": key or uuid.uuid4().hex}
        for name in ("contract", "obligation", "project", "customer"):
            body[name + "_id"] = chain[name]["id"]
            body[name + "_version"] = self.store.get(RECORDS, chain[name]["id"], actor)["version"]
        return body

    def accept(self, chain, *, actor=None, key=None):
        actor = actor or self.owner
        body = self.acceptance_request(chain, key, actor)
        return self.service.accept_deliverable(actor, chain["deliverable"]["id"], body)

    def receivable(self, chain, amount=1000, *, actor=None, scope=None):
        return self.create("receivable", {
            "counterparty": chain["customer"]["values"]["company_name"],
            "amount": format(Decimal(str(amount)), "f"), "currency": "CNY", "due_date": "2026-11-20",
        }, actor=actor, scope=scope or chain["contract"]["scope"])

    def recognize_request(self, receivable, acceptance, key=None):
        return {"version": receivable["version"], "acceptance_id": acceptance["id"],
                "recognized_date": "2026-11-10", "evidence": "批准交付验收确认应收",
                "idempotency_key": key or uuid.uuid4().hex}

    def recognize(self, receivable, acceptance, *, actor=None, key=None):
        return self.service.recognize_receivable(actor or self.owner, receivable["id"],
            self.recognize_request(receivable, acceptance, key))

    def current(self, receivable, actor=None):
        return self.store.get(RECORDS, receivable["id"], actor or self.owner)

    def collection_request(self, chain, receivable, recognition, amount="600", *, key=None, source=None):
        return {"version": self.current(receivable)["version"], "recognition_id": recognition["id"],
                "source_system": "manual-pg-test", "source_reference": source or uuid.uuid4().hex,
                "customer_id": chain["customer"]["id"], "amount": amount, "currency": "CNY",
                "received_date": "2026-11-10", "evidence": "人工来源凭据，仅本地登记",
                "idempotency_key": key or uuid.uuid4().hex}

    def collect(self, chain, receivable, recognition, amount="600", *, actor=None, key=None, source=None):
        return self.service.record_collection(actor or self.owner,
            self.collection_request(chain, receivable, recognition, amount, key=key, source=source))


@pytest.fixture
def revenue_pg(revenue_pg_store):
    store = revenue_pg_store
    auth = Auth(store)
    owner, _ = auth.register("owner@revenue-pg.test", "revenue postgres password", "管理员")
    second, _ = auth.register("second@revenue-pg.test", "revenue postgres password", "第二管理员",
                              invite_token=auth.invite(owner))
    member, _ = auth.register("member@revenue-pg.test", "revenue postgres password", "普通成员",
                              invite_token=auth.invite(owner))
    outsider, _ = auth.register("outside@revenue-pg.test", "revenue postgres password", "另一租户")
    with store._transaction() as connection:
        connection.execute("UPDATE users SET role='admin' WHERE id=?", (second.user_id,))
    second = store.principal(second.user_id)
    records = RecordService(store)
    for key in ("crm", "contracts", "projects", "finance"):
        records.install(owner, APP_BY_KEY[key])
    processes = ProcessService(store, None)
    definition = processes.create_definition(owner, {
        "name": "PG测试业务批准", "nodes": [{"id": "end", "type": "end"}],
    })
    materials = ControlledFileHelper(store)
    return RevenueCase(store, auth, owner, second, member, outsider, records,
                       processes, definition, materials, RevenueService(store, materials))


def simultaneous(*operations):
    gate = threading.Barrier(len(operations))

    def attempt(operation):
        gate.wait(timeout=5)
        try:
            return operation()
        except ConflictError as error:
            return error

    with ThreadPoolExecutor(max_workers=len(operations)) as pool:
        futures = [pool.submit(attempt, operation) for operation in operations]
        return [future.result(timeout=20) for future in futures]


def successful(results):
    return [result for result in results if not isinstance(result, Exception)]


def durable_snapshot(case):
    """Compare every persisted fact, command, business revision and event."""
    with case.store._read_snapshot() as connection:
        documents = [tuple(row.values()) for row in connection.execute(
            "SELECT kind,id,data,version,updated_at FROM documents WHERE tenant_id=? ORDER BY kind,id",
            (case.owner.tenant_id,),
        )]
        events = [tuple(row.values()) for row in connection.execute(
            "SELECT id,event_type,payload FROM events WHERE tenant_id=? ORDER BY id", (case.owner.tenant_id,),
        )]
    return documents, events


def prepared(case, *, amount=1000, actor=None, scope="team", contract=None):
    actor = actor or case.owner
    chain = case.chain(amount=amount, actor=actor, scope=scope, contract=contract)
    acceptance = case.accept(chain, actor=actor)["acceptance"]
    receivable = case.receivable(chain, amount, actor=actor)
    recognition = case.recognize(receivable, acceptance, actor=actor)["recognition"]
    return chain, acceptance, receivable, recognition


def test_postgres_same_key_two_actors_produce_one_immutable_acceptance(revenue_pg):
    case = revenue_pg
    chain = case.chain()
    body = case.acceptance_request(chain, "shared-acceptance")
    results = simultaneous(*(
        lambda actor=actor: case.service.accept_deliverable(actor, chain["deliverable"]["id"], body)
        for actor in (case.owner, case.second)
    ))
    assert len(successful(results)) == 2
    assert sum(result["replayed"] for result in results) == 1
    assert len({result["acceptance"]["id"] for result in results}) == 1
    assert len(case.store.list(ACCEPTANCES, case.owner)) == 1
    assert len(case.store.list(COMMANDS, case.owner)) == 1


def test_postgres_contract_cap_serializes_different_receivables(revenue_pg):
    case = revenue_pg
    chain = case.chain(amount=1000)
    acceptance = case.accept(chain)["acceptance"]
    other_chain = case.chain(actor=case.second, contract=chain["contract"], customer=chain["customer"])
    other_acceptance = case.accept(other_chain, actor=case.second)["acceptance"]
    assert chain["project"]["id"] != other_chain["project"]["id"]
    receivables = [case.receivable(item, 600, actor=actor)
                   for item, actor in zip((chain, other_chain), (case.owner, case.second), strict=True)]
    bodies = [case.recognize_request(record, accepted)
              for record, accepted in zip(receivables, (acceptance, other_acceptance), strict=True)]
    results = simultaneous(*(
        lambda actor=actor, record=record, body=body: case.service.recognize_receivable(actor, record["id"], body)
        for actor, record, body in zip((case.owner, case.second), receivables, bodies, strict=True)
    ))
    assert len(successful(results)) == 1
    assert len(case.store.list(RECOGNITIONS, case.owner)) == 1
    assert case.service.summary(case.owner, chain["contract"]["id"])["totals"]["recognized_amount"] == "600"


def test_postgres_source_tuple_is_unique_across_actors_keys_and_receivables(revenue_pg):
    case = revenue_pg
    chain, _, receivable, recognition = prepared(case, amount=2000)
    first = case.collection_request(chain, receivable, recognition, source="same-local-reference")
    second = {**first, "idempotency_key": "different-command-key"}
    results = simultaneous(
        lambda: case.service.record_collection(case.owner, first),
        lambda: case.service.record_collection(case.second, second),
    )
    assert len(successful(results)) == 1
    assert len(case.store.list(RECEIPTS, case.owner)) == 1
    with pytest.raises(ConflictError):
        case.collect(chain, receivable, recognition, source="same-local-reference")
    other_chain = case.chain(amount=2000)
    other_acceptance = case.accept(other_chain)["acceptance"]
    other_record = case.receivable(other_chain, 1000)
    other_recognition = case.recognize(other_record, other_acceptance)["recognition"]
    with pytest.raises(ConflictError):
        case.collect(other_chain, other_record, other_recognition, source="same-local-reference")
    assert len(case.store.list(RECEIPTS, case.owner)) == 1
    assert len(case.store.list(SOURCES, case.owner)) == 1


def test_postgres_same_collection_command_is_tenant_idempotent(revenue_pg):
    case = revenue_pg
    chain, _, receivable, recognition = prepared(case)
    body = case.collection_request(chain, receivable, recognition, key="same-collection-command")
    results = simultaneous(*(
        lambda actor=actor: case.service.record_collection(actor, body)
        for actor in (case.owner, case.second)
    ))
    assert len(successful(results)) == 2
    assert sum(result["replayed"] for result in results) == 1
    assert len({result["receipt"]["id"] for result in results}) == 1
    assert len(case.store.list(RECEIPTS, case.owner)) == 1
    assert len(case.store.list(SOURCES, case.owner)) == 1


def test_postgres_two_six_hundred_matches_cannot_exceed_one_thousand(revenue_pg):
    case = revenue_pg
    chain, _, receivable, recognition = prepared(case)
    receipts = [case.collect(chain, receivable, recognition, source="partial-" + str(index))["receipt"]
                for index in range(2)]
    version = case.current(receivable)["version"]
    results = simultaneous(*(
        lambda actor=actor, receipt=receipt: case.service.reconcile_collection(actor, receipt["id"], {
            "version": version, "idempotency_key": "match-" + actor.user_id,
        })
        for actor, receipt in zip((case.owner, case.second), receipts, strict=True)
    ))
    assert len(successful(results)) == 1
    assert len(case.store.list(MATCHES, case.owner)) == 1
    summary = case.service.summary(case.owner, receivable["id"])
    assert summary["totals"]["matched_amount"] == "600"
    assert summary["totals"]["balance_amount"] == "400"


@pytest.mark.parametrize("entry_type", ["receipt", "recognition"])
def test_postgres_match_versus_reverse_has_one_consistent_winner(revenue_pg, entry_type):
    case = revenue_pg
    chain, _, receivable, recognition = prepared(case)
    receipt = case.collect(chain, receivable, recognition)["receipt"]
    target = receipt if entry_type == "receipt" else recognition
    version = case.current(receivable)["version"]
    results = simultaneous(
        lambda: case.service.reconcile_collection(case.owner, receipt["id"], {
            "version": version, "idempotency_key": "racing-match",
        }),
        lambda: case.service.reverse(case.second, entry_type, target["id"], {
            "version": version, "idempotency_key": "racing-reverse", "reason": "并发冲销核验",
        }),
    )
    winners = successful(results)
    assert len(winners) == 1
    summary = case.service.summary(case.owner, receivable["id"])
    matched = summary["totals"]["matched_amount"]
    assert matched in {"0", "600"}
    if matched == "600":
        assert len(case.store.list(REVERSALS, case.owner)) == 0
        assert summary["totals"]["balance_amount"] == "400"
    else:
        assert len(case.store.list(REVERSALS, case.owner)) == 1
        assert len(case.store.list(MATCHES, case.owner)) == 0


@pytest.mark.parametrize("action", ["accept", "recognize", "collect", "match", "reverse"])
def test_postgres_late_failure_rolls_back_ledgers_locks_history_commands_and_events(revenue_pg, monkeypatch, action):
    case = revenue_pg
    chain = case.chain()
    acceptance = receivable = recognition = receipt = match = None
    if action != "accept":
        acceptance = case.accept(chain)["acceptance"]
        receivable = case.receivable(chain)
    if action not in {"accept", "recognize"}:
        recognition = case.recognize(receivable, acceptance)["recognition"]
    if action in {"match", "reverse"}:
        receipt = case.collect(chain, receivable, recognition)["receipt"]
    if action == "reverse":
        match = case.service.reconcile_collection(case.owner, receipt["id"], {
            "version": case.current(receivable)["version"], "idempotency_key": "original-match",
        })["match"]
    before = durable_snapshot(case)
    original = case.store._create
    saw_command = []

    def fail_after_saving_command(connection, kind, *args, **kwargs):
        saved = original(connection, kind, *args, **kwargs)
        if kind == COMMANDS:
            saw_command.append(saved["id"])
            raise RuntimeError("injected after revenue command persistence")
        return saved

    monkeypatch.setattr(case.store, "_create", fail_after_saving_command)
    with pytest.raises(RuntimeError, match="injected after revenue"):
        if action == "accept":
            case.accept(chain)
        elif action == "recognize":
            case.recognize(receivable, acceptance)
        elif action == "collect":
            case.collect(chain, receivable, recognition)
        elif action == "match":
            case.service.reconcile_collection(case.owner, receipt["id"], {
                "version": case.current(receivable)["version"], "idempotency_key": "rollback-match",
            })
        else:
            case.service.reverse(case.owner, "match", match["id"], {
                "version": case.current(receivable)["version"], "idempotency_key": "rollback-reverse",
                "reason": "冲销事务故障注入",
            })
    assert len(saw_command) == 1, "故障注入必须到达所有账项/锁/历史之后的幂等命令写入"
    assert durable_snapshot(case) == before


@pytest.mark.parametrize("object_key", ["contract", "contract_obligation", "project", "deliverable", "receivable"])
def test_postgres_collection_and_idempotent_replay_require_every_current_domain_permission(revenue_pg, object_key):
    case = revenue_pg
    chain, _, receivable, recognition = prepared(case)
    original = case.collection_request(chain, receivable, recognition, key="authorized-original")
    case.service.record_collection(case.owner, original)
    AccessPolicy(case.store).save(case.owner, object_key, {"version": 0, "actions": {"domain": []}})
    before = durable_snapshot(case)
    for body in (original, {**original, "idempotency_key": "denied-new", "source_reference": "denied-new"}):
        with pytest.raises(AccessError):
            case.service.record_collection(case.owner, body)
    assert durable_snapshot(case) == before


def test_postgres_hidden_fields_remove_ledger_views_and_block_domain_operations(revenue_pg):
    case = revenue_pg
    chain, _, receivable, recognition = prepared(case)
    receipt = case.collect(chain, receivable, recognition)["receipt"]
    AccessPolicy(case.store).save(case.owner, "receivable", {
        "version": 0, "fields": {"amount": {"read": []}},
    })
    with pytest.raises(AccessError):
        case.service.summary(case.owner, receivable["id"])
    with pytest.raises(AccessError):
        case.service.reconcile_collection(case.owner, receipt["id"], {
            "version": case.current(receivable)["version"], "idempotency_key": "hidden-amount-match",
        })
    summary = case.service.summary(case.owner, chain["contract"]["id"])
    assert receipt["id"] not in str(summary)
    assert recognition["id"] not in str(summary)
    assert receivable["id"] not in str(summary)
    assert summary["receipts"] == summary["recognitions"] == summary["matches"] == []
    projected = case.records.get(case.owner, chain["contract"]["id"])
    assert all(isinstance(value, bool) for key, value in projected["domain_locks"].items()
               if key.startswith("revenue_"))
    assert receipt["id"] not in str(projected)
    assert recognition["id"] not in str(projected)


def test_postgres_foreign_tenant_and_private_chain_cannot_be_read_or_replayed(revenue_pg):
    case = revenue_pg
    chain, _, receivable, recognition = prepared(case, scope="private")
    body = case.collection_request(chain, receivable, recognition, key="private-collection")
    receipt = case.service.record_collection(case.owner, body)["receipt"]
    for actor, error in ((case.member, AccessError), (case.outsider, NotFoundError)):
        with pytest.raises(error):
            case.service.summary(actor, receivable["id"])
        with pytest.raises(error):
            case.service.record_collection(actor, body)
        with pytest.raises(error):
            case.service.reconcile_collection(actor, receipt["id"], {
                "version": case.current(receivable)["version"], "idempotency_key": "unauthorized-match",
            })


def test_postgres_status_stop_fences_a_waiting_write_and_reenable_rejects_old_identity(revenue_pg, monkeypatch):
    case = revenue_pg
    chain, _, receivable, recognition = prepared(case)
    body = case.collection_request(chain, receivable, recognition, key="late-collection")
    state_locked = threading.Event()
    release_status = threading.Event()
    original_current = case.auth._current
    original_transaction = case.store._transaction
    thread_role = threading.local()
    application_name = "revenue-late-write-" + uuid.uuid4().hex[:12]

    def held_admin(connection, user, **kwargs):
        current = original_current(connection, user, **kwargs)
        state_locked.set()
        assert release_status.wait(7)
        return current

    @contextmanager
    def observed_transaction():
        with original_transaction() as connection:
            if getattr(thread_role, "late", False):
                connection.execute("SELECT set_config('application_name',?,true)", (application_name,))
            yield connection

    monkeypatch.setattr(case.auth, "_current", held_admin)
    monkeypatch.setattr(case.store, "_transaction", observed_transaction)

    def suspend():
        return case.auth.set_member_status(case.owner, case.second.user_id, {
            "version": 0, "enabled": False, "reason": "停用晚到收入写入身份",
        })

    def late_write():
        thread_role.late = True
        return case.service.record_collection(case.second, body)

    with ThreadPoolExecutor(max_workers=2) as pool:
        status_future = pool.submit(suspend)
        assert state_locked.wait(5)
        write_future = pool.submit(late_write)
        try:
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline:
                with case.store._connect() as connection:
                    row = connection.execute("SELECT wait_event FROM pg_stat_activity WHERE application_name=?",
                                             (application_name,)).fetchone()
                if row and row["wait_event"] == "advisory":
                    break
                time.sleep(0.01)
            else:
                pytest.fail("晚到写入未等待真实成员生命周期门锁")
        finally:
            release_status.set()
        assert status_future.result(timeout=10)["enabled"] is False
        with pytest.raises(AccessError):
            write_future.result(timeout=10)
    assert case.store.list(RECEIPTS, case.owner) == []
    monkeypatch.setattr(case.auth, "_current", original_current)
    case.auth.set_member_status(case.owner, case.second.user_id, {
        "version": 1, "enabled": True, "reason": "重新启用，必须刷新身份",
    })
    with pytest.raises(AccessError):
        case.service.record_collection(case.second, body)
    current = case.store.principal(case.second.user_id)
    assert current.identity_version == 2
    result = case.service.record_collection(current, body)
    assert result["receipt"]["status"] == "recorded_local"


def test_postgres_inverse_reference_order_locks_business_ids_in_one_order(revenue_pg, monkeypatch):
    case = revenue_pg
    chain = case.chain()
    acceptance = case.accept(chain)["acceptance"]
    records = [case.receivable(chain, 400, actor=actor) for actor in (case.owner, case.second)]
    requests = [case.recognize_request(record, acceptance) for record in records]
    gate = threading.Barrier(2)
    thread_role = threading.local()
    observed = {case.owner.user_id: [], case.second.user_id: []}
    original_locked, original_get = case.service._locked, case.store._get

    def ordered_locks(connection, user, references):
        thread_role.actor = user.user_id
        gate.wait(timeout=5)
        # Deliberately present the same parent chain in inverse dictionary order.
        if user.user_id == case.second.user_id:
            references = dict(reversed(list(references.items())))
        thread_role.in_chain_lock = True
        try:
            return original_locked(connection, user, references)
        finally:
            thread_role.in_chain_lock = False

    def observed_get(connection, kind, identifier, user, **kwargs):
        if kind == RECORDS and getattr(thread_role, "in_chain_lock", False):
            observed[thread_role.actor].append(identifier)
        return original_get(connection, kind, identifier, user, **kwargs)

    monkeypatch.setattr(case.service, "_locked", ordered_locks)
    monkeypatch.setattr(case.store, "_get", observed_get)
    results = simultaneous(*(
        lambda actor=actor, record=record, body=body: case.service.recognize_receivable(actor, record["id"], body)
        for actor, record, body in zip((case.owner, case.second), records, requests, strict=True)
    ))
    assert len(successful(results)) == 2
    assert all(len(ids) == 6 and ids == sorted(set(ids)) for ids in observed.values())
    assert case.service.summary(case.owner, chain["contract"]["id"])["totals"]["recognized_amount"] == "800"


def test_postgres_collection_summary_does_not_lock_an_unrelated_historical_payer(revenue_pg):
    case = revenue_pg
    chain, _, receivable, recognition = prepared(case)
    payer = case.create("customer", {"customer_code": uuid.uuid4().hex, "company_name": "另一付款主体"})
    mismatched = case.collection_request(chain, receivable, recognition, amount="10", source="other-payer")
    mismatched["customer_id"] = payer["id"]
    recorded = case.service.record_collection(case.owner, mismatched)
    assert "customer" in recorded["receipt"]["differences"]
    new_body = case.collection_request(chain, receivable, recognition, amount="20", source="correct-payer")
    with case.store._transaction() as connection:
        case.store._get(connection, RECORDS, payer["id"], case.second, write=True)
        with ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(case.service.record_collection, case.owner, new_body)
            result = future.result(timeout=5)
    assert result["receipt"]["amount"] == "20"


def test_postgres_hidden_receivable_does_not_leak_ids_amounts_counts_or_bypass_contract_cap(revenue_pg):
    case = revenue_pg
    chain = case.chain(amount=1000)
    acceptance = case.accept(chain)["acceptance"]
    hidden_receivable = case.receivable(chain, 600, actor=case.second)
    AccessPolicy(case.store).save(case.owner, "receivable", {
        "version": 0, "actions": {"read": [{"type": "owner"}]},
    })
    before = case.service.summary(case.owner, chain["contract"]["id"])
    hidden = case.recognize(hidden_receivable, acceptance, actor=case.second)["recognition"]
    after = case.service.summary(case.owner, chain["contract"]["id"])
    for summary in (before, after):
        assert hidden_receivable["id"] not in str(summary)
        assert hidden["id"] not in str(summary)
        assert summary["recognitions"] == []
        assert "600" not in str(summary["totals"])
    assert before["totals_visibility"] == after["totals_visibility"]
    assert before["totals"] == after["totals"]
    own = case.receivable(chain, 500)
    with pytest.raises(ConflictError, match="合同金额"):
        case.recognize(own, acceptance)
    assert len(case.store.system_query(RECOGNITIONS, case.owner.tenant_id)) == 1
    projected = case.records.get(case.owner, chain["contract"]["id"])
    assert hidden["id"] not in str(projected)
    assert isinstance(projected["domain_locks"]["revenue_recognitions"], bool)
    assert not any(item["action"].startswith("revenue_recognition")
                   for item in case.records.history(case.owner, chain["contract"]["id"]))
    assert not any(event["type"] == "enterprise.record.revenue_recognition"
                   for event in case.store.events(case.owner, limit=1000))


@pytest.mark.parametrize("large", [False, True])
def test_postgres_decimal_totals_preserve_tenths_and_a_cent_next_to_huge_amount(revenue_pg, large):
    case = revenue_pg
    amount = 1e30 if large else 0.3
    chain, _, receivable, recognition = prepared(case, amount=amount)
    amounts = ["0.01", "999999999999999999999999999999.99"] if large else ["0.1", "0.2"]
    for index, value in enumerate(amounts):
        receipt = case.collect(chain, receivable, recognition, value, source="exact-" + str(index))["receipt"]
        case.service.reconcile_collection(case.owner, receipt["id"], {
            "version": case.current(receivable)["version"], "idempotency_key": "exact-match-" + str(index),
        })
    summary = case.service.summary(case.owner, receivable["id"])
    assert summary["totals"]["matched_amount"] == ("1000000000000000000000000000000" if large else "0.3")
    assert summary["totals"]["balance_amount"] == "0"
    extra = case.collect(chain, receivable, recognition, "0.01", source="extra-cent")["receipt"]
    assert "overpayment" in extra["differences"]
    with pytest.raises(ConflictError, match="差异"):
        case.service.reconcile_collection(case.owner, extra["id"], {
            "version": case.current(receivable)["version"], "idempotency_key": "cannot-drop-extra-cent",
        })


def test_postgres_summary_reads_one_repeatable_snapshot_during_concurrent_match(revenue_pg, monkeypatch):
    case = revenue_pg
    chain, _, receivable, recognition = prepared(case)
    receipt = case.collect(chain, receivable, recognition, "400")["receipt"]
    summary_started, match_committed = threading.Event(), threading.Event()
    original_rows = case.service._rows
    thread_role = threading.local()

    def observed_rows(connection, kind, user, field=None, value=None):
        result = original_rows(connection, kind, user, field, value)
        if kind == RECOGNITIONS and getattr(thread_role, "summary", False):
            summary_started.set()
            assert match_committed.wait(7)
        return result

    monkeypatch.setattr(case.service, "_rows", observed_rows)

    def read_summary():
        thread_role.summary = True
        return case.service.summary(case.owner, receivable["id"])

    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(read_summary)
        assert summary_started.wait(5)
        try:
            case.service.reconcile_collection(case.second, receipt["id"], {
                "version": case.current(receivable)["version"], "idempotency_key": "snapshot-match",
            })
        finally:
            match_committed.set()
        old = future.result(timeout=10)
    assert old["matches"] == []
    assert old["totals"]["matched_amount"] == "0"
    assert old["totals"]["balance_amount"] == "1000"
    new = case.service.summary(case.owner, receivable["id"])
    assert new["totals"]["matched_amount"] == "400"
    assert new["totals"]["balance_amount"] == "600"


def test_postgres_crossed_source_corrections_lock_old_and_new_chains_without_deadlock(revenue_pg):
    case = revenue_pg
    first_chain, _, first_record, first_recognition = prepared(case)
    second_chain, _, second_record, second_recognition = prepared(case)
    first_receipt = case.collect(first_chain, first_record, first_recognition, "100", source="crossed-first")["receipt"]
    second_receipt = case.collect(second_chain, second_record, second_recognition, "100", source="crossed-second")["receipt"]
    original_receipts = {receipt["id"]: case.store.get(RECEIPTS, receipt["id"], case.owner)
                         for receipt in (first_receipt, second_receipt)}
    for record, receipt in ((first_record, first_receipt), (second_record, second_receipt)):
        case.service.reverse(case.owner, "receipt", receipt["id"], {
            "version": case.current(record)["version"], "reason": "原本地凭据关联应收需显式更正",
            "idempotency_key": "void-" + receipt["id"],
        })
    first_body = case.collection_request(second_chain, second_record, second_recognition,
                                        "100", source="crossed-first")
    first_body["replaces_receipt_id"] = first_receipt["id"]
    second_body = case.collection_request(first_chain, first_record, first_recognition,
                                         "100", source="crossed-second")
    second_body["replaces_receipt_id"] = second_receipt["id"]
    results = simultaneous(
        lambda: case.service.record_collection(case.owner, first_body),
        lambda: case.service.record_collection(case.second, second_body),
    )
    assert len(successful(results)) == 2
    assert len(case.store.list(RECEIPTS, case.owner)) == 4
    assert len(case.store.list(SOURCES, case.owner)) == 2
    for identifier, original in original_receipts.items():
        assert case.store.get(RECEIPTS, identifier, case.owner) == original
    assert {result["receipt"]["receivable_id"] for result in results} == {first_record["id"], second_record["id"]}


def test_postgres_overpayment_difference_tracks_current_remaining_without_rewriting_receipt(revenue_pg):
    case = revenue_pg
    chain, _, receivable, recognition = prepared(case)
    first = case.collect(chain, receivable, recognition, source="dynamic-first")["receipt"]
    second = case.collect(chain, receivable, recognition, source="dynamic-second")["receipt"]
    original = case.store.get(RECEIPTS, second["id"], case.owner)
    assert original["differences"] == []
    case.service.reconcile_collection(case.owner, first["id"], {
        "version": case.current(receivable)["version"], "idempotency_key": "dynamic-first-match",
    })
    summary = case.service.summary(case.owner, receivable["id"])
    pending = next(entry for entry in summary["receipts"] if entry["id"] == second["id"])
    assert pending["differences"] == []
    assert "overpayment" in pending["current_differences"]
    assert summary["totals"]["difference_amount"] == "600"
    assert case.store.get(RECEIPTS, second["id"], case.owner) == original


def test_postgres_acceptance_fences_every_explicit_business_version(revenue_pg):
    case = revenue_pg
    chain = case.chain()
    body = case.acceptance_request(chain)
    before = durable_snapshot(case)
    for field in ("version", "contract_version", "obligation_version", "project_version", "customer_version"):
        stale = {**body, field: body[field] - 1, "idempotency_key": "stale-" + field}
        with pytest.raises(ConflictError, match="版本"):
            case.service.accept_deliverable(case.owner, chain["deliverable"]["id"], stale)
    assert durable_snapshot(case) == before
    accepted = case.service.accept_deliverable(case.owner, chain["deliverable"]["id"], body)
    assert accepted["acceptance"]["active"] is True


def test_postgres_deliverable_summary_does_not_reveal_hidden_contract_currency(revenue_pg):
    case = revenue_pg
    chain, _, _, recognition = prepared(case)
    AccessPolicy(case.store).save(case.owner, "contract", {
        "version": 0, "fields": {"currency": {"read": []}},
    })
    summary = case.service.summary(case.owner, chain["deliverable"]["id"])
    assert summary["totals_visibility"] == "restricted"
    assert summary["currency"] is None
    assert all(value is None for value in summary["totals"].values())
    assert summary["differences_by_currency"] == {}
    assert summary["acceptances"] == summary["recognitions"] == []
    assert recognition["id"] not in str(summary)
