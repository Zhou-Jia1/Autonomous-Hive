"""Generic decimal contracts on SQLite and actual, isolated PostgreSQL schemas."""

import os
import uuid
from copy import deepcopy
from decimal import Decimal

import psycopg
import pytest
from psycopg import sql
from psycopg.conninfo import make_conninfo
from pydantic import ValidationError

from hive.auth import Auth
from hive.enterprise.apps import APP_BY_KEY
from hive.enterprise.decimal_values import decimal_value
from hive.enterprise.processes import PROCESSES, ProcessService
from hive.enterprise.procurement import number
from hive.enterprise.records import RECORDS, SCHEMAS, BusinessField, RecordService
from hive.postgres import PostgresStore
from hive.store import AccessError, ConflictError, Store


@pytest.fixture(scope="module")
def decimal_pg_url(tmp_path_factory):
    if database_url := os.environ.get("HIVE_TEST_DATABASE_URL"):
        yield database_url
        return
    import pgserver

    server = pgserver.get_server(tmp_path_factory.mktemp("decimal-pg") / "pgdata", cleanup_mode="stop")
    yield server.get_uri()


@pytest.fixture(params=["sqlite", "postgres"])
def decimal_case(request, tmp_path):
    if request.param == "sqlite":
        store = Store(tmp_path)
        schema, database_url = None, None
    else:
        database_url = request.getfixturevalue("decimal_pg_url")
        schema = "decimal_test_" + uuid.uuid4().hex
        with psycopg.connect(database_url, autocommit=True) as connection:
            connection.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(schema)))
        store = PostgresStore(tmp_path, make_conninfo(database_url, options=f"-c search_path={schema}"))
        with store._connect() as connection:
            assert connection.execute("SELECT current_schema() AS schema").fetchone()["schema"] == schema
    try:
        user, _ = Auth(store).register("decimal@test.example", "decimal test password", "管理员")
        yield store, user, RecordService(store)
    finally:
        if schema:
            store.close()
            with psycopg.connect(database_url, autocommit=True) as connection:
                connection.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(sql.Identifier(schema)))


def amount_field(**kwargs):
    return {"key": "amount", "label": "精确值", "type": "decimal", **kwargs}


def publish(records, user, **kwargs):
    return records.publish_schema(user, {"key": "decimal_case", "name": "十进制对象",
                                         "fields": [amount_field(**kwargs)]})


def create(records, user, value):
    return records.create(user, {"object_key": "decimal_case", "title": "精确输入", "values": {"amount": value}})


@pytest.mark.parametrize("value", [0, 1.01, True, False, Decimal("1.1"), "", " ", "1 ", " 1", "1\n",
    "+1", "01", "00.1", ".1", "1.", "1e2", "1E-2", "NaN", "Infinity", "-Infinity",
    "-0", "-0.00", "１", "١", "9" * 81, float("nan"), float("inf")])
def test_decimal_boundary_rejects_noncanonical_values(value):
    with pytest.raises(ValueError):
        decimal_value(value)


@pytest.mark.parametrize("value", ["0", "0.00", "-0.01", "1.2300", "9" * 80, "0." + "1" * 78])
def test_decimal_boundary_accepts_exact_signed_and_scaled_strings(value):
    assert decimal_value(value) == Decimal(value)


@pytest.mark.parametrize("constraints", [
    {"minimum": 0}, {"maximum": 1.01}, {"minimum": True}, {"minimum": "01"},
    {"minimum": "2", "maximum": "1.99"}, {"minimum": "9" * 81},
    {"decimal_places": True}, {"decimal_places": "2"}, {"decimal_places": -1}, {"decimal_places": 79},
])
def test_decimal_schema_rejects_ambiguous_bounds_and_scale(constraints):
    with pytest.raises(ValidationError):
        BusinessField.model_validate(amount_field(**constraints))


@pytest.mark.parametrize("kind", ["number", "integer", "string"])
def test_decimal_options_cannot_change_nondecimal_contracts(kind):
    for constraints in ({"minimum": "0"}, {"maximum": "10"}, {"decimal_places": 2}, {"minimum": True}):
        with pytest.raises(ValidationError):
            BusinessField.model_validate({**amount_field(), "type": kind, **constraints})


def test_record_exact_bounds_precision_history_and_csv(decimal_case):
    store, user, records = decimal_case
    value = "9007199254740993.01"
    publish(records, user, required=True, minimum=value, maximum="9007199254740993.02", decimal_places=2)
    saved = create(records, user, value)
    assert records.get(user, saved["id"])["values"]["amount"] == value
    assert records.history(user, saved["id"])[0]["values"]["amount"] == value
    assert value in records.export_csv(user, "decimal_case")
    for invalid in (9007199254740993.01, "9007199254740993", "9007199254740993.03", "9007199254740993.011", ""):
        with pytest.raises(ValueError):
            create(records, user, invalid)
    assert len(store.list(RECORDS, user)) == 1
    edited = records.edit(user, saved["id"], {"version": saved["version"], "values": {"amount": "9007199254740993.02"}})
    assert edited["values"]["amount"] == "9007199254740993.02"
    assert records.history(user, saved["id"])[0]["values"]["amount"] == value


def test_decimal_record_accepts_full_80_character_precision(decimal_case):
    _, user, records = decimal_case
    publish(records, user)
    for value in ("9" * 80, "0." + "1" * 78, "-" + "9" * 79):
        assert create(records, user, value)["values"]["amount"] == value
    assert create(records, user, None)["values"]["amount"] is None


def test_decimal_unique_compares_values_across_scale_and_old_snapshot(decimal_case):
    _, user, records = decimal_case
    original = records.publish_schema(user, {"key": "decimal_case", "name": "原数值",
        "fields": [{**amount_field(), "type": "number"}]})
    old = create(records, user, 1)
    latest = records.revise_schema(user, "decimal_case", {"version": original["version"],
        "fields": [amount_field(unique=True)]})
    with pytest.raises(ConflictError):
        create(records, user, "1.00")
    new = create(records, user, "2.00")
    with pytest.raises(ConflictError):
        create(records, user, "2")
    with pytest.raises(ConflictError):
        records.edit(user, old["id"], {"version": old["version"], "values": {"amount": 2}})
    assert new["schema_revision"] == latest["revision"]


@pytest.mark.parametrize("target_type,value", [("number", 1.0), ("integer", 1), ("string", "1.00")])
def test_unique_identity_survives_decimal_schema_type_change(decimal_case, target_type, value):
    _, user, records = decimal_case
    original = publish(records, user, unique=True)
    old = create(records, user, "1.00")
    records.revise_schema(user, "decimal_case", {"version": original["version"],
        "fields": [{"key": "amount", "label": "新版值", "type": target_type, "unique": True}]})
    with pytest.raises(ConflictError):
        create(records, user, value)
    assert records.get(user, old["id"])["values"]["amount"] == "1.00"


def test_explicit_migration_preserves_legacy_and_approved_snapshots(decimal_case):
    store, user, records = decimal_case
    old_schema = records.publish_schema(user, {"key": "decimal_case", "name": "旧数字",
        "fields": [{**amount_field(), "type": "number"}]})
    old_value = 9007199254740993.01  # The old JSON float already lost cents.
    draft, approved, locked = [create(records, user, old_value) for _ in range(3)]
    processes = ProcessService(store, None)
    definition = processes.create_definition(user, {"name": "批准", "nodes": [{"id": "end", "type": "end"}]})
    processes.start(user, {"record_id": approved["id"], "definition_id": definition["id"], "idempotency_key": "approve-old"})
    approved_before = store.get(RECORDS, approved["id"], user)
    history_before = records.history(user, approved["id"])
    locked = store.update(RECORDS, locked["id"], user, {"domain_locks": {"revenue_recognition": "old-ledger"}})
    schema = records.revise_schema(user, "decimal_case", {"version": old_schema["version"], "fields": [amount_field()]})
    assert store.get(RECORDS, approved["id"], user) == approved_before
    assert records.history(user, approved["id"]) == history_before
    assert number(old_value, "旧金额") == Decimal(str(old_value))
    with pytest.raises(ValueError):
        records.migrate(user, draft["id"], {"version": draft["version"], "target_revision": schema["revision"],
                                           "values": draft["values"]})
    # An operator explicitly supplies verified digits; no server-side conversion
    # can infer them from the rounded historical JSON number.
    migrated = records.migrate(user, draft["id"], {"version": draft["version"], "target_revision": schema["revision"],
                                                 "values": {"amount": "9007199254740993.01"}})
    assert migrated["values"]["amount"] == "9007199254740993.01"
    assert records.history(user, draft["id"])[0]["values"]["amount"] == old_value
    for record in (approved_before, locked):
        with pytest.raises(ConflictError):
            records.migrate(user, record["id"], {"version": record["version"], "target_revision": schema["revision"],
                                                "values": {"amount": "9007199254740993.01"}})
    history = records.schema_history(user, "decimal_case")
    assert [item["fields"][0]["type"] for item in history] == ["number", "decimal"]


def test_new_template_does_not_upgrade_existing_installation(decimal_case):
    _, user, records = decimal_case
    legacy = deepcopy(APP_BY_KEY["contracts"])
    for schema in legacy["schemas"]:
        for field in schema["fields"]:
            if field["type"] == "decimal":
                field.update(type="number", minimum=0)
    installed = records.install(user, legacy)
    original = next(schema for schema in installed["schemas"] if schema["key"] == "contract")
    with pytest.raises(ConflictError):
        records.install(user, APP_BY_KEY["contracts"])
    current = next(schema for schema in records.schemas(user) if schema["key"] == "contract")
    assert current == original


def test_unchanged_legacy_package_can_reinstall_without_rewriting_new_optional_metadata(decimal_case):
    store, user, records = decimal_case
    app = APP_BY_KEY["strategy"]
    installed = records.install(user, app)
    for schema in installed["schemas"]:
        fields = [{key: value for key, value in field.items() if key != "decimal_places"}
                  for field in schema["fields"]]
        store.update(SCHEMAS, schema["id"], user, {"fields": fields})
    before = deepcopy(records.schemas(user))
    records.install(user, app)
    assert records.schemas(user) == before
    assert all("decimal_places" not in field for schema in before for field in schema["fields"])


def test_decimal_conditions_use_pinned_schema_and_exact_strings(decimal_case):
    store, user, records = decimal_case
    schema = publish(records, user)
    record = create(records, user, "9007199254740993.01")
    processes = ProcessService(store, None)
    definition = processes.create_definition(user, {"name": "精确条件", "nodes": [
        {"id": "check", "type": "condition", "condition": {"field": "record.amount", "op": "gt",
         "value": "9007199254740993.00", "true_next": "yes", "false_next": "no"}},
        {"id": "yes", "type": "end"}, {"id": "no", "type": "end", "outcome": "rejected"}]})
    process = processes.start(user, {"record_id": record["id"], "definition_id": definition["id"], "idempotency_key": "compare"})
    assert process["status"] == "completed"
    persisted = store.get(PROCESSES, process["id"], user)
    assert persisted["schema_snapshot"] == schema["fields"]
    for op, value, expected in [("eq", "9007199254740993.010", True), ("lt", "9007199254740993.02", True),
                                ("in", ["1", "9007199254740993.0100"], True)]:
        assert processes._condition(persisted, {"field": "amount", "op": op, "value": value}) is expected
    for value in (9007199254740993.01, "1e20"):
        with pytest.raises(ValueError):
            processes._condition(persisted, {"field": "amount", "op": "gt", "value": value})
    legacy = {"snapshot": {"amount": 1.0}, "results": {}}
    assert processes._condition(legacy, {"field": "amount", "op": "eq", "value": 1})
    with pytest.raises(ValueError):
        processes._condition(legacy, {"field": "amount", "op": "gt", "value": "0"})
    with pytest.raises(ValueError):
        processes._condition(persisted, {"field": "amount", "op": "in", "value": ["9007199254740993.01", 1]})


def test_decimal_schema_revision_still_requires_current_admin(decimal_case):
    store, user, records = decimal_case
    schema = publish(records, user)
    member, _ = Auth(store).register("member@decimal.example", "decimal member password", "成员",
                                    invite_token=Auth(store).invite(user))
    with pytest.raises(AccessError):
        records.revise_schema(member, "decimal_case", {"version": schema["version"], "fields": [amount_field(decimal_places=2)]})


def test_generic_decimal_source_reaches_revenue_ledger_without_float(decimal_case):
    from test_enterprise_revenue import Case, PhysicalMaterials

    from hive.enterprise.revenue import RevenueService

    store, user, records = decimal_case
    for key in ("crm", "contracts", "projects", "finance"):
        records.install(user, APP_BY_KEY[key])
    processes = ProcessService(store, None)
    definition = processes.create_definition(user, {"name": "测试批准", "nodes": [{"id": "end", "type": "end"}]})
    materials = PhysicalMaterials(store, store.data_dir)
    case = Case(store, user, user, user, records, processes, definition, materials, RevenueService(store, materials))
    amount = "9007199254740993.01"
    chain, _, receivable, recognition = case.prepared(amount=amount)
    assert chain["contract"]["values"]["amount"] == receivable["values"]["amount"] == recognition["amount"] == amount
    receipt = case.collect(chain, receivable, recognition, amount, "precise-collection")["receipt"]
    matched = case.match(receipt, "precise-match")["match"]
    assert receipt["amount"] == matched["amount"] == amount
    totals = case.service.summary(user, receivable["id"])["totals"]
    assert totals["recognized_amount"] == totals["received_amount"] == totals["matched_amount"] == amount
    assert totals["balance_amount"] == totals["difference_amount"] == "0"


def test_approved_legacy_numeric_revenue_sources_stay_readable_after_explicit_schema_upgrade(decimal_case):
    from test_enterprise_revenue import Case, PhysicalMaterials

    from hive.enterprise.revenue import RevenueService

    store, user, records = decimal_case
    # This setup intentionally represents an installation made before decimal
    # existed. New-installation tests above use the actual decimal templates.
    for key in ("crm", "contracts", "projects", "finance"):
        legacy = deepcopy(APP_BY_KEY[key])
        for schema in legacy["schemas"]:
            for field in schema["fields"]:
                if field["type"] == "decimal":
                    field.update(type="number", minimum=0)
        records.install(user, legacy)
    processes = ProcessService(store, None)
    definition = processes.create_definition(user, {"name": "旧版批准", "nodes": [{"id": "end", "type": "end"}]})
    materials = PhysicalMaterials(store, store.data_dir)
    case = Case(store, user, user, user, records, processes, definition, materials, RevenueService(store, materials))
    customer = case.create("customer", {"customer_code": "legacy-customer", "company_name": "历史客户"})
    contract = case.create("contract", {"counterparty": "历史客户", "amount": 1000.01,
                                        "currency": "CNY", "terms": "旧批准条款"})
    chain = case.chain(customer=customer, contract=contract)
    receivable = case.create("receivable", {"counterparty": "历史客户", "amount": 1000.01,
                                            "currency": "CNY", "due_date": "2026-11-20"})
    before = {record["id"]: deepcopy(record) for record in (chain["contract"], receivable)}
    for key in ("contract", "receivable"):
        schema = next(item for item in records.schemas(user) if item["key"] == key)
        records.revise_schema(user, key, {"version": schema["version"], "fields": [
            {**field, "type": "decimal", "minimum": "0"} if field["key"] == "amount" else field
            for field in schema["fields"]]})
    for identifier, old in before.items():
        assert store.get(RECORDS, identifier, user) == old
    acceptance = case.accept(chain)["acceptance"]
    recognition = case.recognize(receivable, acceptance)["recognition"]
    assert recognition["amount"] == "1000.01"
    assert case.service.summary(user, receivable["id"])["totals"]["contract_amount"] == "1000.01"
    for identifier in before:
        saved = store.get(RECORDS, identifier, user)
        assert saved["values"]["amount"] == 1000.01 and isinstance(saved["values"]["amount"], float)
        assert next(field for field in saved["schema_snapshot"] if field["key"] == "amount")["type"] == "number"
