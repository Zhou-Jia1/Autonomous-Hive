"""Executable SQLite revenue loop with physically hashed deliverable files."""

import hashlib
import uuid
from dataclasses import dataclass
from decimal import Decimal

import pytest
from pydantic import ValidationError

from hive.auth import Auth
from hive.enterprise.apps import APP_BY_KEY
from hive.enterprise.permissions import AccessPolicy
from hive.enterprise.processes import ProcessService
from hive.enterprise.records import RECORDS, RecordService
from hive.enterprise.revenue import (
    ACCEPTANCES,
    MATCHES,
    RECEIPTS,
    SOURCES,
    Recognize,
    Reconcile,
    RevenueService,
    Reverse,
)
from hive.enterprise.revenue_models import strict_amount
from hive.store import AccessError, ConflictError, NotFoundError, Store


class PhysicalMaterials:
    """Test-only file provider implementing real SHA verification and parent ACL."""
    def __init__(self, store, path):
        self.store, self.path = store, path

    def add(self, user, parent):
        file_id = uuid.uuid4().hex
        content = b"Approved immutable delivery bytes\n"
        (self.path / file_id).write_bytes(content)
        return self.store.create("test_revenue_materials", {
            "record_id": parent["id"], "name": "delivery.txt", "file_id": file_id,
            "sha256": hashlib.sha256(content).hexdigest(), "bytes": len(content),
        }, user, scope=parent["scope"])["id"]

    def get_locked(self, connection, user, material_id):
        material = self.store._get(connection, "test_revenue_materials", material_id, user)
        parent = self.store._get(connection, RECORDS, material["record_id"], user)
        RecordService(self.store).policy.require(connection, user, parent, "read", full=True)
        return material

    def verify(self, user, material_id):
        with self.store._connect() as connection:
            material = self.get_locked(connection, user, material_id)
        content = (self.path / material["file_id"]).read_bytes()
        if len(content) != material["bytes"] or hashlib.sha256(content).hexdigest() != material["sha256"]:
            raise ConflictError("实文件摘要不匹配。")
        return material


@dataclass
class Case:
    store: object
    owner: object
    member: object
    outsider: object
    records: object
    processes: object
    definition: dict
    materials: object
    service: object

    def create(self, key, values, *, scope="team", actor=None):
        actor = actor or self.owner
        record = self.records.create(actor, {"object_key": key, "title": key, "values": values, "scope": scope})
        self.processes.start(actor, {"record_id": record["id"], "definition_id": self.definition["id"],
                                     "idempotency_key": record["id"]})
        return self.current(record, actor)

    def current(self, record, actor=None):
        return self.store.get(RECORDS, record["id"], actor or self.owner)

    def chain(self, amount=1000, currency="CNY", *, scope="team", actor=None, customer=None, contract=None, project=None):
        actor = actor or self.owner
        customer = customer or self.create("customer", {"customer_code": uuid.uuid4().hex,
                                                         "company_name": "本地客户有限公司"}, actor=actor, scope=scope)
        contract = contract or self.create("contract", {"counterparty": customer["values"]["company_name"],
                                  "amount": format(Decimal(str(amount)), "f"), "currency": currency, "terms": "固定交付后付款"}, actor=actor, scope=scope)
        obligation = self.create("contract_obligation", {"contract_id": contract["id"], "owner": "项目负责人",
                                                        "requirement": "交付并验收"}, actor=actor, scope=scope)
        project = project or self.create("project", {"manager": "项目负责人", "due_date": "2026-11-30",
                                                     "scope": "合同交付"}, actor=actor, scope=scope)
        deliverable = self.create("deliverable", {"project_id": project["id"], "acceptance": "核实文件内容"},
                                  actor=actor, scope=scope)
        material_id = self.materials.add(actor, deliverable)
        return {"customer": customer, "contract": contract, "obligation": obligation, "project": project,
                "deliverable": deliverable, "material_id": material_id}

    def accept_body(self, chain, key="accept"):
        body = {"version": self.current(chain["deliverable"])["version"], "material_id": chain["material_id"],
                "accepted_date": "2026-11-10", "confirmed_by": "人工验收人员", "evidence": "核对实文件与业务要求",
                "idempotency_key": key}
        for name in ("contract", "obligation", "project", "customer"):
            body[name + "_id"] = chain[name]["id"]
            body[name + "_version"] = self.current(chain[name])["version"]
        return body

    def accept(self, chain, key="accept", actor=None):
        return self.service.accept_deliverable(actor or self.owner, chain["deliverable"]["id"], self.accept_body(chain, key))

    def receivable(self, chain, amount=1000, currency="CNY", *, actor=None):
        return self.create("receivable", {"counterparty": chain["customer"]["values"]["company_name"],
                            "amount": format(Decimal(str(amount)), "f"), "currency": currency, "due_date": "2026-11-30"},
                           actor=actor, scope=chain["contract"]["scope"])

    def recognize(self, receivable, acceptance, key="recognize", actor=None):
        return self.service.recognize_receivable(actor or self.owner, receivable["id"], {
            "version": self.current(receivable)["version"], "acceptance_id": acceptance["id"],
            "recognized_date": "2026-11-10", "evidence": "根据固定验收确认应收", "idempotency_key": key})

    def collect_body(self, chain, receivable, recognition, amount, key):
        return {"version": self.current(receivable)["version"], "recognition_id": recognition["id"],
                "source_system": "manual-test", "source_reference": key, "customer_id": chain["customer"]["id"],
                "amount": amount, "currency": recognition["currency"], "received_date": "2026-11-10",
                "evidence": "人工上传凭据，仅供本地核对", "idempotency_key": key}

    def collect(self, chain, receivable, recognition, amount, key):
        return self.service.record_collection(self.owner, self.collect_body(chain, receivable, recognition, amount, key))

    def match(self, receipt, key):
        return self.service.reconcile_collection(self.owner, receipt["id"], {
            "version": self.store.get(RECORDS, receipt["receivable_id"], self.owner)["version"], "idempotency_key": key})

    def reverse(self, kind, entry, key):
        main_id = entry.get("receivable_id") or entry["deliverable_id"]
        return self.service.reverse(self.owner, kind, entry["id"], {
            "version": self.store.get(RECORDS, main_id, self.owner)["version"], "reason": "测试显式冲销",
            "idempotency_key": key})

    def prepared(self, amount=1000, currency="CNY", **kwargs):
        chain = self.chain(amount, currency, **kwargs)
        acceptance = self.accept(chain)["acceptance"]
        receivable = self.receivable(chain, amount, currency)
        recognition = self.recognize(receivable, acceptance)["recognition"]
        return chain, acceptance, receivable, recognition


@pytest.fixture
def revenue(tmp_path):
    store = Store(tmp_path)
    auth = Auth(store)
    owner, _ = auth.register("owner@revenue.test", "revenue test password", "管理员")
    member, _ = auth.register("member@revenue.test", "revenue test password", "成员", invite_token=auth.invite(owner))
    outsider, _ = auth.register("outside@revenue.test", "revenue test password", "其他企业")
    records = RecordService(store)
    for key in ("crm", "contracts", "projects", "finance"):
        records.install(owner, APP_BY_KEY[key])
    processes = ProcessService(store, None)
    definition = processes.create_definition(owner, {"name": "测试批准", "nodes": [{"id": "end", "type": "end"}]})
    materials = PhysicalMaterials(store, tmp_path)
    return Case(store, owner, member, outsider, records, processes, definition, materials, RevenueService(store, materials))


def test_full_1000_400_600_zero_difference_and_reverse_dependency_order(revenue):
    c, a, r, recognition = revenue.prepared()
    first = revenue.collect(c, r, recognition, "400", "first")["receipt"]
    m1 = revenue.match(first, "match-first")["match"]
    assert revenue.service.summary(revenue.owner, r["id"])["totals"]["balance_amount"] == "600"
    second = revenue.collect(c, r, recognition, "600", "second")["receipt"]
    m2 = revenue.match(second, "match-second")["match"]
    assert revenue.service.summary(revenue.owner, r["id"])["totals"]["balance_amount"] == "0"
    extra = revenue.collect(c, r, recognition, "10", "extra")["receipt"]
    assert extra["status"] == "recorded_local" and extra["differences"] == ["overpayment"]
    with pytest.raises(ConflictError, match="差异"):
        revenue.match(extra, "cannot-match-extra")
    with pytest.raises(ConflictError, match="下游"):
        revenue.reverse("recognition", recognition, "blocked")
    original_match = revenue.store.get(MATCHES, m2["id"], revenue.owner)
    revenue.reverse("match", m2, "reverse-match-second")
    assert revenue.store.get(MATCHES, m2["id"], revenue.owner) == original_match
    assert revenue.service.summary(revenue.owner, r["id"])["totals"]["balance_amount"] == "600"
    revenue.reverse("receipt", second, "void-second")
    revenue.reverse("match", m1, "reverse-first")
    revenue.reverse("receipt", first, "void-first")
    revenue.reverse("receipt", extra, "void-extra")
    revenue.reverse("recognition", recognition, "reverse-recognition")
    revenue.reverse("acceptance", a, "reverse-acceptance")
    summary = revenue.service.summary(revenue.owner, c["contract"]["id"])
    assert summary["totals"]["recognized_amount"] == summary["totals"]["matched_amount"] == "0"
    assert len(summary["reversals"]) == 7
    for name in ("contract", "obligation", "project", "deliverable"):
        assert not revenue.current(c[name])["domain_locks"]
    assert not revenue.current(r)["domain_locks"]


def test_idempotency_lost_response_and_replay_returns_current_fact(revenue):
    c = revenue.chain()
    body = revenue.accept_body(c)
    a = revenue.service.accept_deliverable(revenue.owner, c["deliverable"]["id"], body)["acceptance"]
    assert revenue.service.accept_deliverable(revenue.owner, c["deliverable"]["id"], body)["replayed"]
    revenue.reverse("acceptance", a, "reverse")
    replay = revenue.service.accept_deliverable(revenue.owner, c["deliverable"]["id"], body)
    assert replay["acceptance"]["active"] is False
    with pytest.raises(ConflictError, match="幂等键"):
        revenue.service.accept_deliverable(revenue.owner, c["deliverable"]["id"], {**body, "evidence": "different"})
    with pytest.raises(ConflictError, match="已经验收"):
        revenue.accept(c, "another-key")
    assert len(revenue.store.list(ACCEPTANCES, revenue.owner)) == 1


def test_unique_source_requires_explicit_void_and_replacement(revenue):
    c, _a, r, recognition = revenue.prepared()
    body = revenue.collect_body(c, r, recognition, "400", "source-one")
    receipt = revenue.service.record_collection(revenue.owner, body)["receipt"]
    assert revenue.service.record_collection(revenue.owner, body)["replayed"]
    duplicate = {**body, "version": revenue.current(r)["version"], "idempotency_key": "different"}
    with pytest.raises(ConflictError, match="同来源"):
        revenue.service.record_collection(revenue.owner, duplicate)
    with pytest.raises(ConflictError, match="作废"):
        revenue.service.record_collection(revenue.owner, {**duplicate, "replaces_receipt_id": receipt["id"]})
    revenue.reverse("receipt", receipt, "void")
    with pytest.raises(ConflictError, match="同来源"):
        revenue.service.record_collection(revenue.owner, {**duplicate, "version": revenue.current(r)["version"]})
    fixed = revenue.service.record_collection(revenue.owner, {**duplicate, "version": revenue.current(r)["version"],
                "replaces_receipt_id": receipt["id"], "amount": "399"})["receipt"]
    assert fixed["replaces_receipt_id"] == receipt["id"]
    assert len(revenue.store.list(SOURCES, revenue.owner)) == 1
    assert revenue.store.get(RECEIPTS, receipt["id"], revenue.owner)["amount"] == "400"


def test_customer_identity_and_currency_differences_are_explicit(revenue):
    c, _a, r, recognition = revenue.prepared()
    same_name = revenue.create("customer", {"customer_code": "different-identity", "company_name": c["customer"]["values"]["company_name"]})
    body = revenue.collect_body(c, r, recognition, "10", "identity-difference")
    receipt = revenue.service.record_collection(revenue.owner, {**body, "customer_id": same_name["id"]})["receipt"]
    assert receipt["differences"] == ["customer"]
    with pytest.raises(ConflictError, match="差异"):
        revenue.match(receipt, "cannot-match-name-only")
    body = revenue.collect_body(c, r, recognition, "10", "currency-difference")
    receipt = revenue.service.record_collection(revenue.owner, {**body, "currency": "USD"})["receipt"]
    assert receipt["differences"] == ["currency"]
    summary = revenue.service.summary(revenue.owner, r["id"])
    assert summary["totals"]["received_amount"] is None
    assert summary["differences_by_currency"] == {"CNY": "10", "USD": "10"}


@pytest.mark.parametrize("value", [True, 1, 1.0, "", "NaN", "Infinity", "-1", "1e2", " 1", "1 ", ".1", "01", "0", "9" * 81])
def test_invalid_strict_amounts(value):
    with pytest.raises(ValueError):
        strict_amount(value, "CNY")


@pytest.mark.parametrize("currency,value", [("CNY", "1.001"), ("JPY", "1.1"), ("JPY", "1.0")])
def test_minor_units(currency, value):
    with pytest.raises(ValueError, match="小数"):
        strict_amount(value, currency)


def test_exact_decimal_fraction_and_huge_amount_keep_a_cent(revenue):
    c, _a, r, recognition = revenue.prepared(2e30)
    receipt = revenue.collect(c, r, recognition, "1000000000000000000000000000000", "huge")["receipt"]
    revenue.match(receipt, "huge-match")
    receipt = revenue.collect(c, r, recognition, "0.01", "cent")["receipt"]
    revenue.match(receipt, "cent-match")
    summary = revenue.service.summary(revenue.owner, r["id"])
    assert summary["totals"]["matched_amount"] == "1000000000000000000000000000000.01"
    assert summary["totals"]["balance_amount"] == "999999999999999999999999999999.99"
    receipt = revenue.collect(c, r, recognition, "1000000000000000000000000000000", "extra-huge")["receipt"]
    with pytest.raises(ConflictError, match="差异"):
        revenue.match(receipt, "over-a-cent")


def test_decimal_point_one_plus_point_two(revenue):
    c, _a, r, recognition = revenue.prepared(0.3)
    for amount in ("0.1", "0.2"):
        receipt = revenue.collect(c, r, recognition, amount, amount)["receipt"]
        revenue.match(receipt, "match-" + amount)
    assert revenue.service.summary(revenue.owner, r["id"])["totals"]["balance_amount"] == "0"


def test_full_chain_domain_acl_and_cross_tenant_gate(revenue):
    c, a, r, recognition = revenue.prepared()
    body = revenue.collect_body(c, r, recognition, "1", "forbidden")
    with pytest.raises(AccessError):
        revenue.service.record_collection(revenue.member, body)
    with pytest.raises(NotFoundError):
        revenue.service.record_collection(revenue.outsider, body)
    policy = AccessPolicy(revenue.store)
    policy.save(revenue.owner, "deliverable", {"version": 0, "fields": {"acceptance": {"read": [{"type": "owner"}]}}})
    summary = revenue.service.summary(revenue.member, c["contract"]["id"])
    assert summary["totals_visibility"] == "restricted"
    assert all(v is None for v in summary["totals"].values())
    assert summary["acceptances"] == summary["recognitions"] == []
    assert a["id"] not in str(summary) and recognition["id"] not in str(summary)
    assert revenue.service.entries(revenue.member)["total"] == 0


def test_replay_after_dynamic_field_deny_and_deactivation_is_denied(revenue):
    c = revenue.chain()
    body = revenue.accept_body(c)
    revenue.service.accept_deliverable(revenue.owner, c["deliverable"]["id"], body)
    policy = AccessPolicy(revenue.store)
    saved = policy.save(revenue.owner, "project", {"version": 0, "fields": {"scope": {"read": []}}})
    with pytest.raises(AccessError):
        revenue.service.accept_deliverable(revenue.owner, c["deliverable"]["id"], body)
    policy.save(revenue.owner, "project", {"version": saved["version"], "fields": {}})
    from hive.identity import member_state_id
    with revenue.store._transaction() as connection:
        revenue.store._create(connection, "member_states", {"user_id": revenue.owner.user_id, "enabled": False},
                              revenue.owner, "team", None, member_state_id(revenue.owner.tenant_id, revenue.owner.user_id))
    with pytest.raises(AccessError, match="停用"):
        revenue.service.accept_deliverable(revenue.owner, c["deliverable"]["id"], body)
    with pytest.raises(AccessError, match="停用"):
        revenue.service.summary(revenue.owner, c["contract"]["id"])


def test_private_chain_requires_same_owner_and_scope(revenue):
    c = revenue.chain(scope="private")
    acceptance = revenue.accept(c)["acceptance"]
    with pytest.raises(AccessError):
        revenue.service.summary(revenue.member, c["deliverable"]["id"])
    other = revenue.chain()
    body = revenue.accept_body(other)
    body["idempotency_key"] = "other-private-test"
    body.update(contract_id=c["contract"]["id"], contract_version=revenue.current(c["contract"])["version"])
    with pytest.raises(AccessError, match="相同可见范围"):
        revenue.service.accept_deliverable(revenue.owner, other["deliverable"]["id"], body)
    assert acceptance["active"]


def test_versions_reference_identity_and_fixed_file_are_validated(revenue):
    c = revenue.chain()
    body = revenue.accept_body(c)
    with pytest.raises(ConflictError, match="版本"):
        revenue.service.accept_deliverable(revenue.owner, c["deliverable"]["id"], {**body, "version": 1})
    other = revenue.chain()
    with pytest.raises(ConflictError, match="关联"):
        revenue.service.accept_deliverable(revenue.owner, c["deliverable"]["id"], {**body,
                "obligation_id": other["obligation"]["id"], "obligation_version": other["obligation"]["version"]})
    with pytest.raises(ConflictError, match="材料"):
        revenue.service.accept_deliverable(revenue.owner, c["deliverable"]["id"], {**body, "material_id": other["material_id"]})
    material = revenue.store.get("test_revenue_materials", c["material_id"], revenue.owner)
    (revenue.materials.path / material["file_id"]).write_bytes(b"tampered")
    with pytest.raises(ConflictError, match="摘要"):
        revenue.service.accept_deliverable(revenue.owner, c["deliverable"]["id"], body)


def test_project_binding_cannot_be_reused_for_other_customer_even_same_name(revenue):
    c = revenue.chain()
    revenue.accept(c)
    other = revenue.chain(contract=c["contract"], project=c["project"])
    with pytest.raises(ConflictError, match="绑定"):
        revenue.accept(other, "other-identity")


def test_recognition_contract_cap_currency_and_duplicate(revenue):
    c, a, r, _recognition = revenue.prepared()
    with pytest.raises(ConflictError, match="已经确认"):
        revenue.recognize(r, a, "duplicate-recognition")
    with pytest.raises(ConflictError, match="合同金额"):
        revenue.recognize(revenue.receivable(c, 0.01), a, "over-cap")
    with pytest.raises(ValueError, match="币种"):
        revenue.recognize(revenue.receivable(c, 100, "USD"), a, "currency")
    with pytest.raises(ValueError, match="正数"):
        revenue.recognize(revenue.receivable(c, 0), a, "zero")


def test_atomic_rollback_includes_ledger_locks_revisions_commands_and_events(revenue, monkeypatch):
    c = revenue.chain()
    with revenue.store._connect() as connection:
        before = [tuple(row) for row in connection.execute("SELECT kind,id,data,version FROM documents ORDER BY kind,id")]
        events = list(connection.execute("SELECT id FROM events"))
    def fail(*args, **kwargs):
        raise RuntimeError("fault after ledger and all business changes")
    monkeypatch.setattr(revenue.service, "_save_command", fail)
    with pytest.raises(RuntimeError, match="fault"):
        revenue.accept(c)
    with revenue.store._connect() as connection:
        after = [tuple(row) for row in connection.execute("SELECT kind,id,data,version FROM documents ORDER BY kind,id")]
        assert after == before
        assert len(list(connection.execute("SELECT id FROM events"))) == len(events)
    assert not revenue.store.list(ACCEPTANCES, revenue.owner)


@pytest.mark.parametrize("model,body", [
    (Reconcile, {"version": True, "idempotency_key": "x"}),
    (Reverse, {"version": 1, "idempotency_key": "x", "reason": "  "}),
    (Recognize, {"version": 1, "idempotency_key": "x", "acceptance_id": "a", "recognized_date": "2026-02-30", "evidence": "x"}),
    (Reconcile, {"version": 1, "idempotency_key": "x", "amount": "1"}),
])
def test_extra_fields_strict_versions_reasons_and_dates(model, body):
    with pytest.raises(ValidationError):
        model.model_validate(body)


def test_empty_ledger_and_hidden_facts_have_stable_aggregate_authorization(revenue):
    c = revenue.chain()
    policy = AccessPolicy(revenue.store)
    policy.save(revenue.owner, "receivable", {"version": 0, "actions": {"read": [{"type": "owner"}]}})
    before = revenue.service.summary(revenue.member, c["contract"]["id"])
    a = revenue.accept(c)["acceptance"]
    r = revenue.receivable(c)
    revenue.recognize(r, a)
    after = revenue.service.summary(revenue.member, c["contract"]["id"])
    assert before["totals_visibility"] == after["totals_visibility"] == "restricted"
    assert before["totals"] == after["totals"]
    assert after["recognitions"] == []


def test_visible_project_cannot_derive_hidden_contract_currency(revenue):
    c = revenue.chain()
    revenue.accept(c)
    AccessPolicy(revenue.store).save(revenue.owner, "contract", {"version": 0, "fields": {"currency": {"read": []}}})
    summary = revenue.service.summary(revenue.owner, c["project"]["id"])
    assert summary["currency"] is None
    assert summary["totals_visibility"] == "restricted"


def test_current_overpayment_is_derived_after_a_different_receipt_matches(revenue):
    c, _a, r, recognition = revenue.prepared()
    first = revenue.collect(c, r, recognition, "600", "600-first")["receipt"]
    second = revenue.collect(c, r, recognition, "600", "600-second")["receipt"]
    assert second["differences"] == second["current_differences"] == []
    revenue.match(first, "match600")
    summary = revenue.service.summary(revenue.owner, r["id"])
    current = next(e for e in summary["receipts"] if e["id"] == second["id"])
    assert current["differences"] == []
    assert current["current_differences"] == ["overpayment"]
    assert summary["totals"]["difference_amount"] == "600"
    assert revenue.store.get(RECEIPTS, second["id"], revenue.owner)["differences"] == []


def test_command_status_recovers_lost_response_with_current_authorization(revenue):
    c = revenue.chain()
    assert not revenue.service.command_status(revenue.owner, c["deliverable"]["id"], "accept", "accept")["found"]
    accepted = revenue.accept(c)
    recovered = revenue.service.command_status(revenue.owner, c["deliverable"]["id"], "accept", "accept")
    assert recovered["found"] and recovered["entry"]["id"] == accepted["acceptance"]["id"]
    assert recovered["entry"]["active"]
    with pytest.raises(AccessError):
        revenue.service.command_status(revenue.member, c["deliverable"]["id"], "accept", "accept")
    revenue.reverse("acceptance", accepted["acceptance"], "reverse")
    assert not revenue.service.command_status(revenue.owner, c["deliverable"]["id"], "accept", "accept")["entry"]["active"]


def test_empty_material_cannot_represent_delivery(revenue):
    c = revenue.chain()
    material = revenue.store.get("test_revenue_materials", c["material_id"], revenue.owner)
    (revenue.materials.path / material["file_id"]).write_bytes(b"")
    revenue.store.update("test_revenue_materials", material["id"], revenue.owner,
                         {"bytes": 0, "sha256": hashlib.sha256(b"").hexdigest()}, material["version"])
    with pytest.raises(ValueError, match="非空"):
        revenue.accept(c)
