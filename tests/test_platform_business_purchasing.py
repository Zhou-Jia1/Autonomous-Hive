"""End-to-end purchasing over authenticated HTTP, isolated real SQL and workflows."""
from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

from hive.auth import Auth
from hive.platform_v1.api import PREFIX, install_platform_routes
from hive.platform_v1.contracts import PlatformError
from hive.platform_v1.delivery import EventDelivery
from hive.platform_v1.records import today
from hive.store import Store

PR = "/erp/purchase-requests"
PO = "/erp/purchase-orders"
GR = "/erp/receipts"
QC = "/mes/inspections"


class Company:
    def __init__(self, path, *, extra_positions=None, store=None):
        store = store or Store(path)
        auth = Auth(store)
        app = FastAPI()
        self.svc = install_platform_routes(
            app, store, None, lambda request: auth.authenticate(request.headers["authorization"].split()[1]))
        self.client = TestClient(app)
        self.repo = self.svc.repo
        self.tokens, self.ids = {}, {}
        positions = {"buyer": ["buyer"], "lead": ["purchasing_manager"], "engineer": ["engineer"],
                     "onboard": ["purchasing_manager"],
                     "warehouse": ["warehouse_manager", "order_reader"], "qa": ["inspector"],
                     "outside": ["warehouse_manager", "order_reader"]}
        positions.update(extra_positions or {})
        admin = None
        for name in ["admin", *positions]:
            user, token = auth.register(f"{name}@purchase.test", "fixture-password-long", name,
                                        invite_token=auth.invite(admin) if admin else None)
            admin = admin or user
            self.tokens[name], self.ids[name] = token, user.user_id
        self.tenant = admin.tenant_id
        self.company = self.svc.identity.bootstrap(admin, {"company_name": "收货测试"})["company"]["id"]
        with self.repo.transaction() as c:
            self.repo.insert(c, "iam_roles", self.tenant, {
                "name": "采购单只读", "scope": "company", "systems": ["erp"],
                "perms": ["erp.purchase_order:read"]}, document_id="order_reader")
            sibling = self.repo.insert(c, "org_companies", self.tenant, {"name": "隔离公司", "active": True})
            for name, roles in positions.items():
                company = sibling["id"] if name == "outside" else self.company
                dept = self.repo.insert(c, "org_departments", self.tenant, {
                    "company_id": company, "name": name, "code": name,
                    "systems": ["erp", "mdm", "mes"] + (["crm"] if name in (extra_positions or {}) else [])})
                loc = {"company_id": company, "dept_id": dept["id"]}
                position = self.repo.insert(c, "org_positions", self.tenant,
                    {**loc, "name": name, "roles": ["employee", *roles]}, document_id=name)
                self.repo.insert(c, "org_assignments", self.tenant, {**loc, "user_id": self.ids[name],
                    "position_id": position["id"], "kind": "primary", "start": "2020-01-01", "status": "active"})

    def api(self, actor, path, body=None, *, method=None, key=None, status=200):
        response = self.client.request(method or ("GET" if body is None else "POST"), PREFIX + path,
            json=body, headers={"Authorization": "Bearer " + self.tokens[actor],
                                "Idempotency-Key": key or uuid4().hex})
        assert response.status_code == status, (actor, path, response.text)
        return response.json()

    def action(self, actor, path, row, action, *, status=200, key=None, **extra):
        return self.api(actor, path + "/" + row["id"] + "/actions/" + action,
                        {"version": row["version"], **extra}, key=key, status=status)

    def patch(self, actor, path, row, *, status=200, **values):
        return self.api(actor, path + "/" + row["id"], {"version": row["version"], "values": values},
                        method="PATCH", status=status)

    def publish(self, entity, key, *, approver="lead"):
        nodes = [{"id": "a", "type": "start"}, {"id": "b", "type": "approval", "name": "业务审核",
                  "assignee": {"kind": "user", "value": self.ids[approver]}}, {"id": "c", "type": "end"}]
        graph = {"name": "供应链审核", "entity": entity, "nodes": nodes, "edges": [
            {"id": "ab", "from": "a", "to": "b"}, {"id": "bc", "from": "b", "to": "c"}]}
        path = "/workflow/definitions/" + key
        self.api("admin", path, graph, method="PUT")
        self.api("admin", path + "/publish", {"data_version": 1})

    def approve(self, path, row):
        submitted = self.action("onboard" if path == "/mdm/suppliers" else "buyer", path, row, "submit")
        task, = self.api("lead", "/workflow/tasks")
        self.api("lead", f"/workflow/tasks/{task['id']}/decision",
                 {"decision": "approve", "version": task["data_version"]})
        return self.api("buyer", path + "/" + submitted["id"])

    def prepare(self):
        self.publish("mdm.supplier", "supplier_admission")
        self.publish("erp.purchase_request", "purchase_request")
        self.publish("erp.purchase_order", "purchase_order")
        wh = self.api("warehouse", "/mdm/warehouses", {"code": "W1", "name": "原料库", "type": "raw"}, status=201)
        self.warehouse = self.action("warehouse", "/mdm/warehouses", wh, "activate")["id"]
        supplier = self.api("buyer", "/mdm/suppliers", {"name": "供应商", "category": "raw"}, status=201)
        self.supplier = self.approve("/mdm/suppliers", supplier)["id"]
        for inspect, name in ((True, "raw"), (False, "direct")):
            item = self.api("engineer", "/mdm/items", {"name": name, "type": "raw",
                            "inspect_on_receipt": inspect, "safety_stock": "2"}, status=201)
            setattr(self, name, self.action("engineer", "/mdm/items", item, "activate")["id"])

    def order(self, lines):
        po = self.api("buyer", PO, {"warehouse": self.warehouse, "supplier": self.supplier,
                                   "expected_date": today(), "lines": lines}, status=201)
        approved = self.approve(PO, po)
        assert approved["state"] == "approved"
        return self.action("buyer", PO, approved, "confirm")

    def receive(self, po):
        current = self.action("warehouse", PO, po, "receive")
        assert current["state"] == po["state"]
        return self.api("warehouse", GR + "/" + current["links"][-1]["id"])

    def stock(self, lot):
        return self.api("warehouse", "/inventory/stock?lot=" + lot)

    def moves(self, lot):
        return self.api("warehouse", "/inventory/moves?lot=" + lot)


@pytest.fixture(scope="module")
def company(tmp_path_factory):
    fixture = Company(tmp_path_factory.mktemp("business"))
    with fixture.client:
        fixture.prepare()
        yield fixture


def test_request_split_company_order_cancellation_and_reorder(company):
    co = company
    supplier = co.api("buyer", "/mdm/suppliers", {"name": "第二供应商", "category": "raw"}, status=201)
    supplier_id = co.approve("/mdm/suppliers", supplier)["id"]
    request = co.api("buyer", PR, {"title": "原料及备件", "need_date": today(), "lines": [
        {"item": co.raw, "qty": "2", "est_price": "10.1", "supplier": co.supplier},
        {"item": co.direct, "qty": "1", "est_price": "20", "supplier": supplier_id},
        {"item": co.raw, "qty": "3", "est_price": "5", "supplier": co.supplier}]}, status=201)
    approved = co.approve(PR, request)
    assert approved["total"] == "55.2"
    body = {"purchase_request": request["id"], "warehouse": co.warehouse, "supplier": co.supplier,
            "expected_date": today(), "lines": [{"item": co.raw, "qty": "2", "price": "10"}]}
    assert co.api("buyer", PO, body, status=409)["error"]["code"] == "SOURCE_LOCKED"
    co.action("buyer", PR, approved, "to_order", warehouse="wrong-warehouse", status=422)
    submitted = co.action("buyer", PR, approved, "to_order", key="convert")
    assert submitted == co.action("buyer", PR, approved, "to_order", key="convert")
    assert [line["ordered_qty"] for line in submitted["lines"]] == ["2", "1", "3"]
    assert submitted["state"] == "completed" and len(submitted["links"]) == 2
    assert co.action("lead", PR, submitted, "close", status=409)["error"]["code"] == "ORDERS_OPEN"
    derived = [co.api("buyer", PO + "/" + link["id"]) for link in submitted["links"]]
    assert {d["supplier"]: d["total"] for d in derived} == {co.supplier: "35.2", supplier_id: "20"}
    rejected = next(d for d in derived if d["supplier"] == co.supplier)
    co.api("buyer", PO + "/" + rejected["id"] + "?version=1", method="DELETE", status=409)
    co.patch("buyer", PO, rejected, lines=[{"item": co.raw, "qty": "1", "price": "2"}], status=409)
    co.action("buyer", PO, rejected, "cancel", confirm=True, reason="重新询价")
    restored = co.api("buyer", PR + "/" + approved["id"])
    assert restored["state"] == "approved" and [p["ordered_qty"] for p in restored["lines"]] == ["0", "1", "0"]
    new = co.action("buyer", PR, restored, "to_order", warehouse=co.warehouse)
    assert new["state"] == "completed" and len(new["links"]) == 3
    replacement = co.api("buyer", PO + "/" + new["links"][-1]["id"])
    assert replacement["supplier"] == co.supplier and replacement["total"] == "35.2"
    assert co.approve(PO, replacement)["state"] == "approved"


def test_purchase_to_release_and_nonconformance(company):
    co = company
    po = co.order([{"item": co.raw, "qty": "10", "price": "3.115"}])
    assert po["total"] == "31.15"
    co.patch("warehouse", PO, po, expected_date=today(), status=403)
    gr = co.receive(po)
    assert gr["supplier"] == co.supplier
    gr = co.patch("warehouse", GR, gr, lines=[{"item": co.raw, "qty": "10", "damaged_qty": "0.2", "lot": "Q"}])
    posted = co.action("warehouse", GR, gr, "post", confirm=True, key="post-q")
    assert posted == co.action("warehouse", GR, gr, "post", confirm=True, key="post-q")
    assert posted["state"] == "posted"
    row, = co.stock("Q")
    assert (row["quarantine"], row["available"], row["damaged"]) == ("9.8", "0", "0.2")
    assert row["item_title"] == "raw" and row["safety_stock"] == "2"
    po = co.api("buyer", PO + "/" + po["id"])
    assert po["state"] == "received" and po["lines"][0]["accepted_qty"] == "0"
    assert co.action("buyer", PO, po, "close", status=409)["error"]["code"] == "QC_PENDING"
    qc, = [q for q in co.api("qa", QC)["items"] if q.get("receipt") == gr["id"]]
    assert qc["qty"] == "9.8" and qc["state"] == "pending"
    qc = co.action("qa", QC, qc, "start")
    co.patch("qa", QC, qc, qty="100", status=409)
    qc = co.patch("qa", QC, qc, accepted_qty="9", rejected_qty="0.8", result="partial", defects=["外观"])
    done = co.action("qa", QC, qc, "record")
    assert done["state"] == "completed" and done["inspector"] == co.ids["qa"]
    ncr, = [n for n in co.api("qa", "/mes/ncrs")["items"] if n.get("inspection") == qc["id"]]
    assert ncr["qty"] == "0.8" and ncr["disposition"] == "return"
    row, = co.stock("Q")
    assert (row["quarantine"], row["available"], row["damaged"]) == ("0", "9", "1")
    assert len(co.moves("Q")) == 4
    pump = EventDelivery(co.repo)
    for _ in range(100):
        if not pump.pump():
            break
    assert pump.pump() == 0
    receipt_activity = co.api("warehouse", "/activity/erp.receipt/" + gr["id"])
    check_activity = co.api("qa", "/activity/mes.inspection/" + qc["id"])
    assert sum(a["topic"] == "erp.inventory.moved" for a in receipt_activity["items"]) == 4
    assert sum(a["topic"] == "erp.inventory.moved" for a in check_activity["items"]) == 2
    co.api("outside", "/activity/erp.receipt/" + gr["id"], status=404)
    co.api("warehouse", "/activity/mes.inspection/" + qc["id"], status=403)
    assert co.action("warehouse", GR, posted, "reverse", confirm=True, reason="误收",
                     status=409)["error"]["code"] == "INSPECTED"
    po = co.api("buyer", PO + "/" + po["id"])
    assert po["lines"][0]["accepted_qty"] == "9"
    assert co.action("buyer", PO, po, "close")["state"] == "closed"
    assert co.api("admin", "/inventory/invariants")["problems"] == []


def test_split_sku_partial_receipts_reverse_original_allocations(company):
    co = company
    po = co.order([{"item": co.direct, "qty": "2", "price": "3.125"},
                   {"item": co.direct, "qty": "4", "price": "8"}])
    assert po["total"] == "38.25"
    gr = co.receive(po)
    po = co.api("buyer", PO + "/" + po["id"])
    assert co.action("warehouse", PO, po, "receive", status=409)["error"]["code"] == "OPEN_RECEIPT"
    gr = co.patch("warehouse", GR, gr, lines=[{"item": co.direct, "qty": "3", "lot": "S", "damaged_qty": "0.5"}])
    posted = co.action("warehouse", GR, gr, "post", confirm=True)
    po = co.api("buyer", PO + "/" + po["id"])
    assert po["state"] == "partially_received"
    assert [(p["received_qty"], p["accepted_qty"]) for p in po["lines"]] == [("2", "2"), ("1", "0.5")]
    further = co.receive(po)
    assert [l["qty"] for l in further["lines"]] == ["3"]
    further = co.patch("warehouse", GR, further, lines=[{"item": co.direct, "qty": "3", "lot": "S"}])
    further = co.action("warehouse", GR, further, "post", confirm=True)
    assert co.stock("S")[0]["available"] == "5.5"
    co.action("warehouse", GR, posted, "reverse", confirm=True, status=422)
    reversed_gr = co.action("warehouse", GR, posted, "reverse", confirm=True, reason="更正收货")
    assert reversed_gr["state"] == "reversed"
    po = co.api("buyer", PO + "/" + po["id"])
    assert [(p["received_qty"], p["accepted_qty"]) for p in po["lines"]] == [("0", "0"), ("3", "3")]
    assert (co.stock("S")[0]["available"], co.stock("S")[0]["damaged"]) == ("3", "0")
    co.action("warehouse", GR, reversed_gr, "reverse", confirm=True, reason="重复", status=409)
    co.action("warehouse", GR, further, "reverse", confirm=True, reason="退回")
    assert co.stock("S") == []
    movements = co.moves("S")
    assert len(movements) == 6
    original = {m["id"]: m for m in movements if not m["reverses"]}
    assert set(original) == {m["reverses"] for m in movements if m["reverses"]}
    assert all(m["qty"] == original[m["reverses"]]["qty"] and m["from"] == original[m["reverses"]]["to"]
               for m in movements if m["reverses"])
    po = co.api("buyer", PO + "/" + po["id"])
    assert po["state"] == "approved"
    assert co.action("buyer", PO, po, "cancel", confirm=True, reason="终止采购")["state"] == "cancelled"


def test_per_line_tolerance_cannot_be_reapplied(company):
    co = company
    po = co.order([{"item": co.direct, "qty": "100", "price": "2"},
                   {"item": co.raw, "qty": "1", "price": "1"}])
    gr = co.receive(po)
    gr = co.patch("warehouse", GR, gr, lines=[{"item": co.direct, "qty": "90", "lot": "A"},
                                              {"item": co.direct, "qty": "12.0001", "lot": "A"}])
    assert co.action("warehouse", GR, gr, "post", confirm=True, status=409)["error"]["code"] == "OVER_RECEIPT"
    assert co.stock("A") == []
    gr = co.patch("warehouse", GR, gr, delivery_note="DN-21", lines=[{"item": co.direct, "qty": "102", "lot": "A"}])
    co.action("warehouse", GR, gr, "post", confirm=True)
    po = co.api("buyer", PO + "/" + po["id"])
    assert po["state"] == "partially_received"
    second = co.receive(po)
    assert [l["item"] for l in second["lines"]] == [co.raw]
    bad = co.patch("warehouse", GR, second, delivery_note="ＤＮ-21", lines=[{"item": co.raw, "qty": "1"}])
    assert co.action("warehouse", GR, bad, "post", confirm=True, status=409)["error"]["code"] == "DUPLICATE_DELIVERY"
    bad = co.patch("warehouse", GR, bad, delivery_note="", lines=[{"item": co.direct, "qty": "0.0001"}])
    assert co.action("warehouse", GR, bad, "post", confirm=True, status=409)["error"]["code"] == "OVER_RECEIPT"
    co.action("warehouse", GR, bad, "cancel", reason="已超收")
    po = co.api("lead", PO + "/" + po["id"])
    co.action("lead", PO, po, "short_close", confirm=True, status=422)
    assert co.action("lead", PO, po, "short_close", confirm=True, reason="取消尾批")["state"] == "closed"


def test_scope_immutable_source_and_atomic_outbox_rollback(company, monkeypatch):
    co = company
    po = co.order([{"item": co.raw, "qty": "5", "price": "1.23"}])
    co.action("buyer", PO, po, "receive", status=403)
    gr = co.receive(po)
    co.api("outside", GR + "/" + gr["id"], status=404)
    co.action("outside", GR, gr, "post", confirm=True, status=404)
    co.action("buyer", GR, gr, "post", confirm=True, status=403)
    co.action("warehouse", GR, gr, "post", status=422)
    co.patch("warehouse", GR, gr, supplier="forged", status=422)
    for malformed in (None, [12], [{"id": ["foreign-id"]}]):
        co.patch("warehouse", GR, gr, lines=malformed, status=422)
    co.patch("warehouse", GR, gr, lines=[{"item": co.raw, "qty": "1", "damaged_qty": "1.01"}], status=422)
    co.patch("warehouse", GR, gr, lines=[{"item": co.direct, "qty": "1"}], status=422)
    gr = co.patch("warehouse", GR, gr, lines=[{"item": co.raw, "qty": "5", "lot": "R", "damaged_qty": "1"}])
    co.api("buyer", "/inventory/stock", status=403)

    def counts():
        with co.repo.read() as c:
            return [c.execute(f"SELECT COUNT(*) FROM {table} WHERE tenant_id=?", (co.tenant,)).fetchone()[0]
                    for table in ("platform_documents", "platform_events", "platform_outbox")]

    before = counts()
    original = co.repo.append_event

    def interrupt(c, tenant, actor, topic, *args, **kwargs):
        event = original(c, tenant, actor, topic, *args, **kwargs)
        if topic == "erp.receipt.post":
            raise PlatformError(409, "FAILURE_INJECTED", "测试模拟事务最后一步失败")
        return event

    with monkeypatch.context() as m:
        m.setattr(co.repo, "append_event", interrupt)
        failure = co.action("warehouse", GR, gr, "post", confirm=True, key="atomic", status=409)
        assert failure["error"]["code"] == "FAILURE_INJECTED"
    assert before == counts()
    assert co.moves("R") == [] and co.stock("R") == []
    assert co.api("warehouse", GR + "/" + gr["id"]) == gr
    assert co.api("buyer", PO + "/" + po["id"])["lines"][0]["received_qty"] == "0"
    posted = co.action("warehouse", GR, gr, "post", confirm=True, key="atomic")
    assert len(co.moves("R")) == 2 and co.stock("R")[0]["quarantine"] == "4"
    assert co.api("outside", "/inventory/stock?lot=R") == co.api("outside", "/inventory/moves?lot=R") == []
    co.api("warehouse", "/inventory/invariants", status=403)
    ids = {m["id"] for m in co.moves("R")}
    with co.repo.read() as c:
        rows = c.execute("""SELECT e.resource_id, e.source_version, o.state FROM platform_events e
            JOIN platform_outbox o ON e.tenant_id=o.tenant_id AND e.event_id=o.event_id
            WHERE e.tenant_id=? AND e.topic='erp.inventory.moved'""", (co.tenant,)).fetchall()
        assert {i for i, v, state in rows if v == posted["version"] and state == "pending"} >= ids
    co.action("warehouse", GR, posted, "reverse", confirm=True, reason="原单撤销")
    assert co.stock("R") == []
    qc, = [q for q in co.api("qa", QC)["items"] if q.get("receipt") == gr["id"]]
    assert qc["state"] == "cancelled"
    co.action("qa", QC, qc, "start", status=409)
    assert co.api("admin", "/inventory/invariants")["problems"] == []


def test_race_two_receipts_one_order_is_not_double_counted(company):
    co = company
    po = co.order([{"item": co.direct, "qty": "4", "price": "1"}])
    drafts = [co.api("warehouse", GR, {"purchase_order": po["id"], "warehouse": co.warehouse,
              "lines": [{"item": co.direct, "qty": "4", "lot": "C"}]}, status=201) for _ in range(2)]

    def post(r):
        return co.client.post(PREFIX + GR + "/" + r["id"] + "/actions/post",
                              json={"version": r["version"], "confirm": True},
                              headers={"Authorization": "Bearer " + co.tokens["warehouse"],
                                       "Idempotency-Key": uuid4().hex})

    with ThreadPoolExecutor(max_workers=2) as pool:
        responses = list(pool.map(post, drafts))
    assert sorted(r.status_code for r in responses) == [200, 409]
    assert len(co.moves("C")) == 1 and co.stock("C")[0]["available"] == "4"
    assert co.api("buyer", PO + "/" + po["id"])["lines"][0]["received_qty"] == "4"
    assert co.api("admin", "/inventory/invariants")["problems"] == []
