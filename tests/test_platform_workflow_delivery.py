"""OA approval round trips through authenticated platform HTTP routes and SQLite."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
import uuid

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

from hive.auth import Auth
from hive.platform_v1.api import PREFIX, install_platform_routes
from hive.platform_v1.contracts import PlatformError
from hive.store import Store


DEFINITION = "/workflow/definitions/generic_approval"


def approval(users, **options):
    return {"id": "a", "type": "approval", "name": "办公室审核",
            "assignee": {"kind": "user", "value": users}, **options}


def definition(*nodes, links=None):
    nodes = [{"id": "s", "type": "start"}, *nodes, {"id": "e", "type": "end"}]
    if links is None:
        links = [(a["id"], b["id"]) for a, b in zip(nodes, nodes[1:])]
    return {"name": "公告审批", "entity": "oa.notice", "nodes": nodes,
            "edges": [{"id": str(i), "from": a, "to": b} for i, (a, b) in enumerate(links)]}


class Office:
    def __init__(self, tmp_path):
        store = Store(tmp_path / "oa")
        auth = Auth(store)
        app = FastAPI()
        self.svc = install_platform_routes(
            app, store, None, lambda request: auth.authenticate(request.headers["authorization"].split()[1]))
        self.client = TestClient(app)
        self.repo = self.svc.repo
        self.tokens, self.ids = {}, {}
        admin = None
        for name in ("admin", "writer", "alice", "bob"):
            user, token = auth.register(f"{name}@office.test", "office password long", name,
                                        invite_token=auth.invite(admin) if admin else None)
            admin = admin or user
            self.tokens[name], self.ids[name] = token, user.user_id
        self.tenant = admin.tenant_id
        org = self.svc.identity.bootstrap(admin, {"company_name": "公司"})
        with self.repo.transaction() as c:
            dept = self.repo.insert(c, "org_departments", self.tenant, {
                "company_id": org["company"]["id"], "name": "办公室", "code": "ADM", "systems": ["oa"]})
            location = {"company_id": dept["company_id"], "dept_id": dept["id"]}
            for name in ("writer", "alice", "bob"):
                position = self.repo.insert(c, "org_positions", self.tenant,
                    {**location, "name": name, "roles": ["admin_officer"]}, document_id=name)
                self.repo.insert(c, "org_assignments", self.tenant, {**location, "user_id": self.ids[name],
                    "position_id": position["id"], "kind": "primary", "start": "2020-01-01", "status": "active"})

    def request(self, actor, path, body=None, *, key=None, method=None, status=200):
        response = self.client.request(method or ("GET" if body is None else "POST"), PREFIX + path,
            json=body, headers={"Authorization": "Bearer " + self.tokens[actor],
                                "Idempotency-Key": key or uuid.uuid4().hex})
        assert response.status_code == status, response.text
        return response.json()

    def create(self, graph):
        self.request("admin", DEFINITION, graph, method="PUT")
        self.request("admin", DEFINITION + "/publish", {"data_version": 1})
        notice = self.request("writer", "/oa/notices", {"title": "新通知", "body": "对象内容"}, status=201)
        self.path = "/oa/notices/" + notice["id"]
        result = self.request("writer", self.path + "/actions/submit", {"version": notice["version"]})
        assert result["state"] == "pending_approval"
        return result["workflow_instance_id"]

    def tasks(self, name):
        return self.request(name, "/workflow/tasks")

    def decide(self, name, task, **kwargs):
        return self.request(name, f"/workflow/tasks/{task['id']}/decision",
            {"decision": "approve", "version": task["data_version"]}, **kwargs)

    def rows(self, kind):
        with self.repo.read() as c:
            return self.repo.list(c, "workflow_" + kind, self.tenant)


@pytest.fixture()
def office(tmp_path):
    fixture = Office(tmp_path)
    with fixture.client:
        yield fixture


def test_publish_rechecks_reviewed_draft_version(office):
    graph = definition(approval(office.ids["alice"]))
    draft = office.request("admin", DEFINITION, graph, method="PUT")
    changed = {**graph, "name": "修订", "data_version": draft["data_version"]}
    office.request("admin", DEFINITION, changed, method="PUT")
    error = office.request("admin", DEFINITION + "/publish", {"data_version": 1}, status=409)
    assert error["error"]["code"] == "VERSION_CONFLICT"
    assert [r["status"] for r in office.rows("definitions")] == ["draft"]
    result = office.request("admin", DEFINITION + "/publish", {"data_version": 2}, key="publish")
    assert result["version"] == 1 and result["name"] == "修订"
    assert office.request("admin", DEFINITION + "/publish", {"data_version": 2}, key="publish") == result


def test_sequential_activation_does_not_rewrite_creation_and_retries_close_once(office):
    users = [office.ids["alice"], office.ids["bob"]]
    office.create(definition(approval(users, mode="sequential", timeoutHours=6, remindHours=1)))
    assert office.tasks("bob") == []
    waiting = next(t for t in office.rows("tasks") if t["state"] == "waiting")
    instant = datetime.now(timezone.utc) + timedelta(hours=3)
    office.svc.workflow.clock = lambda: instant.isoformat()
    office.decide("alice", office.tasks("alice")[0])
    bob, = office.tasks("bob")
    assert bob["created_at"] == waiting["created_at"]
    assert datetime.fromisoformat(bob["opened_at"]) == instant
    assert datetime.fromisoformat(bob["due_at"]) == instant + timedelta(hours=6)
    before_tick = office.rows("instances")
    assert office.request("admin", "/workflow/tick", {}) == {"reminded": 0, "escalated": 0}
    assert office.rows("instances") == before_tick
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: office.decide("bob", bob, key="approve"), range(2)))
    assert results[0] == results[1]
    assert office.request("writer", office.path)["state"] == "approved"
    with office.repo.read() as c:
        for topic in ("oa.notice.approve", "platform.workflow.completed"):
            count = c.execute("SELECT COUNT(*) FROM platform_events JOIN platform_outbox USING(tenant_id,event_id) "
                              "WHERE tenant_id=? AND topic=?", (office.tenant, topic)).fetchone()[0]
            assert count == 1


def test_transfer_keeps_org_and_replaces_actor(office):
    office.create(definition(approval(office.ids["alice"])))
    original, = office.tasks("alice")
    path = f"/workflow/tasks/{original['id']}/reassign"
    body = {"to": office.ids["bob"], "reason": "请代办", "version": original["data_version"]}
    assigned = office.request("alice", path, body, key="transfer")
    assert office.request("alice", path, body, key="transfer") == assigned
    assert assigned["owner_id"] == office.ids["alice"]
    assert assigned["company_id"] == original["company_id"] and assigned["dept_id"] == original["dept_id"]
    assert office.tasks("alice") == [] and len(office.tasks("bob")) == 1
    office.decide("alice", original, status=409)
    office.decide("bob", assigned)
    assert office.request("writer", office.path)["state"] == "approved"


def test_decision_is_bound_to_the_record_shown_and_replays_only_that_revision(office):
    office.create(definition(approval(office.ids["alice"])))
    task, = office.tasks("alice")
    path = f"/workflow/tasks/{task['id']}/decision"
    version = office.request("alice", office.path)["version"]
    body = {"decision": "approve", "version": task["data_version"], "record_version": version}
    for malformed in (None, False, 0, "1"):
        office.request("alice", path, {**body, "record_version": malformed}, status=422)
    office.request("alice", path, {**body, "delegation_id": "unrelated"}, status=409)
    office.request("alice", path, {**body, "record_version": version + 1}, status=409)
    assert office.request("writer", office.path)["state"] == "pending_approval"
    assert office.tasks("alice")[0]["data_version"] == task["data_version"]
    saved = office.request("alice", path, body, key="confirm-reviewed")
    assert office.request("alice", path, body, key="confirm-reviewed")["task"] == saved["task"]
    office.request("alice", path, {**body, "record_version": version + 1}, key="confirm-reviewed", status=409)
    assert office.request("writer", office.path)["state"] == "approved"


def test_approval_rework_invalidates_previous_generation(office):
    office.create(definition(approval(office.ids["alice"], rejectTo="a")))
    first, = office.tasks("alice")
    office.request("alice", f"/workflow/tasks/{first['id']}/decision",
                   {"decision": "reject", "comment": "补充资料", "version": first["data_version"]})
    second, = office.tasks("alice")
    assert second["generation"] == first["generation"] + 1
    office.decide("alice", first, status=409)
    office.decide("alice", second)
    assert office.request("writer", office.path)["state"] == "approved"


def test_rework_retires_parallel_dispatch_and_withdraw_cancels_replacement(office):
    graph = definition({"id": "p", "type": "parallel"},
        {"id": "ai", "type": "ai", "goal": "复核公告"},
        approval(office.ids["alice"], rejectTo="p"), {"id": "j", "type": "join"},
        links=[("s", "p"), ("p", "a"), ("p", "ai"), ("a", "j"), ("ai", "j"), ("j", "e")])
    office.create(graph)
    first, = office.tasks("alice")
    office.request("alice", f"/workflow/tasks/{first['id']}/decision",
                   {"decision": "reject", "comment": "重新核对", "version": first["data_version"]})
    assert {d["generation"]: d["state"] for d in office.rows("ai_dispatches")} == {0: "cancelled", 1: "blocked"}
    current = office.request("writer", office.path)
    result = office.request("writer", office.path + "/actions/withdraw",
                            {"version": current["version"], "reason": "撤销审批"})
    assert result["state"] == "withdrawn"
    assert all(d["state"] == "cancelled" for d in office.rows("ai_dispatches"))
    assert not office.tasks("alice")


def test_subprocess_retains_original_applicant_and_cannot_self_approve(office):
    child = definition(approval([office.ids["writer"], office.ids["bob"]]))
    path = "/workflow/definitions/department_review"
    office.request("admin", path, child, method="PUT")
    office.request("admin", path + "/publish", {})
    office.create(definition(approval(office.ids["alice"]),
        {"id": "child", "type": "subprocess", "subprocess": "department_review"}))
    office.decide("alice", office.tasks("alice")[0])
    assert all(i["started_by"] == office.ids["writer"] for i in office.rows("instances"))
    assert office.tasks("writer") == []
    task, = office.tasks("bob")
    office.request("bob", f"/workflow/tasks/{task['id']}/decision", {"decision": "reject", "comment": "需补件"})
    assert all(i["state"] == "rejected" for i in office.rows("instances"))
    assert office.request("writer", office.path)["state"] == "rejected"
    with office.repo.read() as c:
        versions = dict(c.execute("SELECT resource_id,source_version FROM platform_events "
                                  "WHERE tenant_id=? AND topic='platform.workflow.completed'", (office.tenant,)))
    assert versions == {i["id"]: i["data_version"] for i in office.rows("instances")}


def test_inbox_projects_hidden_titles_and_hides_private_replay_fields(office):
    instance = office.create(definition(approval(office.ids["alice"])))
    with office.repo.transaction() as c:
        office.repo.insert(c, "iam_field_rules", office.tenant, {
            "entity": "oa.notice", "field": "title", "role_id": "admin_officer", "access": "none"})
    item, = office.request("alice", "/inbox")["tasks"]
    assert item["record_title"] == item["record_id"]
    response = office.decide("alice", item, key="private-decision")
    assert "decision_key" not in str(response)
    detail = office.request("writer", "/workflow/instances/" + instance)
    assert "private-decision" not in str(detail)
    assert not ({"decision_key", "decision_key_hash", "decision_fingerprint"} & detail["tasks"][0].keys())
    changed = {**item, "data_version": item["data_version"] + 1}
    error = office.decide("alice", changed, key="private-decision", status=409)
    assert error["error"]["code"] == "IDEMPOTENCY_CONFLICT"


def test_transfer_replay_rechecks_business_authority(office):
    office.create(definition(approval(office.ids["alice"])))
    task, = office.tasks("alice")
    path = f"/workflow/tasks/{task['id']}/reassign"
    body = {"to": office.ids["bob"], "reason": "他人核对"}
    office.request("alice", path, body, key="transfer")
    with office.repo.transaction() as c:
        position = office.repo.get(c, "org_positions", office.tenant, "alice")
        office.repo.replace(c, "org_positions", office.tenant, "alice",
                            {**position, "roles": []}, expected_version=position["data_version"])
    office.request("alice", path, body, key="transfer", status=403)
    assert office.request("alice", "/workflow/tasks?state=reassigned") == []
    assert len(office.tasks("bob")) == 1


def test_over_ten_thousand_historical_tasks_do_not_silently_finish_unanimous_approval(office):
    office.create(definition(approval([office.ids["alice"], office.ids["bob"]], mode="all")))
    with office.repo.transaction() as c:
        # Full history preceding UUID task IDs, without 10,000 separate transactions.
        c.executemany("""INSERT INTO platform_documents
                         (tenant_id,collection,id,version,data,created_at,updated_at)
                         VALUES (?,'workflow_tasks',?,1,?,'2020-01-01','2020-01-01')""",
                      ((office.tenant, f"!{i}", '{"state":"approved","instance_id":"old"}') for i in range(10000)))
    office.decide("alice", office.tasks("alice")[0])
    assert office.request("writer", office.path)["state"] == "pending_approval"
    office.decide("bob", office.tasks("bob")[0])
    assert office.request("writer", office.path)["state"] == "approved"


def test_failed_writeback_rolls_back_completion_and_retry_succeeds(office, monkeypatch):
    office.create(definition(approval(office.ids["alice"])))
    task, = office.tasks("alice")
    original = office.svc.records.complete_workflow

    def fail_after_record_write(*args, **kwargs):
        original(*args, **kwargs)
        raise PlatformError(503, "STORAGE_UNAVAILABLE", "写入故障")

    def counts():
        with office.repo.read() as c:
            return tuple(c.execute(f"SELECT COUNT(*) FROM {table} WHERE tenant_id=?", (office.tenant,)).fetchone()[0]
                         for table in ("platform_events", "platform_outbox"))

    previous = counts()
    with monkeypatch.context() as patch:
        patch.setattr(office.svc.records, "complete_workflow", fail_after_record_write)
        office.decide("alice", task, key="retry", status=503)
    assert counts() == previous
    assert office.tasks("alice") == [task]
    assert office.rows("instances")[0]["state"] == "running"
    assert office.request("writer", office.path)["state"] == "pending_approval"
    office.decide("alice", task, key="retry")
    assert office.request("writer", office.path)["state"] == "approved"


def test_workflow_notifications_are_private_idempotent_and_reprojected(office):
    office.create(definition(approval(office.ids["alice"])))
    result = office.request("alice", "/notifications?unread=1")
    item, = result["items"]
    assert result["unread"] == 1
    assert item["kind"] == "approval" and item["channels"] == {"inapp": "delivered"}
    assert item["count"] == 1 and item["read_at"] is None and "新通知" in item["body"]
    assert item["link"] == "oa.notice/" + office.path.rsplit("/", 1)[-1]
    path = f"/notifications/{item['id']}/read"
    assert office.request("bob", "/notifications") == {"items": [], "unread": 0}
    office.request("bob", path, method="POST", status=404)
    assert office.request("bob", "/notifications/read-all", method="POST") == {"read": 0}
    assert office.request("alice", "/notifications?unread=1") == result
    with ThreadPoolExecutor(max_workers=2) as pool:
        receipts = list(pool.map(lambda key: office.request("alice", path, method="POST", key=key), ["one", "two"]))
    assert receipts[0]["read_at"] and receipts[0] == receipts[1]
    assert office.request("alice", "/notifications?unread=1") == {"items": [], "unread": 0}
    assert office.request("alice", "/notifications")["items"] == [receipts[0]]
    assert len(office.tasks("alice")) == 1  # reading never approves the underlying document
    with office.repo.transaction() as c:
        row = office.repo.get(c, "notifications", office.tenant, item["id"])
        assert row["data_version"] == 2 and "body" not in row and "link" not in row
        events = c.execute("SELECT topic,source_version,payload FROM platform_events "
            "JOIN platform_outbox USING (tenant_id,event_id) WHERE tenant_id=? AND resource_id=? ORDER BY source_version",
            (office.tenant, item["id"])).fetchall()
        assert [(r["topic"], r["source_version"]) for r in events] == [
            ("platform.notification.created", 1), ("platform.notification.read", 2)]
        assert all("新通知" not in r["payload"] for r in events)
        office.repo.insert(c, "iam_field_rules", office.tenant, {
            "entity": "oa.notice", "field": "title", "role_id": "admin_officer", "access": "none"})
    replay = office.request("alice", path, method="POST", key="one")
    assert "新通知" not in str(replay) and replay["read_at"] == receipts[0]["read_at"]
    with office.repo.transaction() as c:
        position = office.repo.get(c, "org_positions", office.tenant, "alice")
        office.repo.replace(c, "org_positions", office.tenant, "alice", {**position, "roles": ["employee"]},
                            expected_version=position["data_version"])
    assert office.request("alice", "/notifications") == {"items": [], "unread": 0}
    office.request("alice", path, method="POST", key="one", status=404)


def test_read_all_is_atomic_and_exact_retry_does_not_consume_new_reminders(office, monkeypatch):
    office.create(definition(approval(office.ids["alice"], remindHours=1)))
    instant = datetime.now(timezone.utc) + timedelta(hours=2)
    office.svc.workflow.clock = lambda: instant.isoformat()
    assert office.request("admin", "/workflow/tick", {})["reminded"] == 1
    messages = office.request("alice", "/notifications?unread=1")
    assert {m["kind"] for m in messages["items"]} == {"approval", "reminder"}
    append = office.repo.append_event

    def fail_after_event(*args, **kwargs):
        append(*args, **kwargs)
        raise PlatformError(503, "OUTBOX_UNAVAILABLE", "写入失败")

    path = "/notifications/read-all"
    with monkeypatch.context() as patch:
        patch.setattr(office.repo, "append_event", fail_after_event)
        office.request("alice", path, method="POST", key="read", status=503)
    assert office.request("alice", "/notifications?unread=1") == messages
    assert office.request("alice", path, method="POST", key="read") == {"read": 2}
    instant += timedelta(hours=1)
    assert office.request("admin", "/workflow/tick", {})["reminded"] == 1
    assert office.request("alice", path, method="POST", key="read") == {"read": 2}
    assert office.request("alice", "/notifications?unread=1")["unread"] == 1
    assert office.request("alice", path, method="POST") == {"read": 1}
    assert office.request("alice", path, method="POST") == {"read": 0}


def test_inbox_handoffs_ignore_stale_text_and_links_and_require_source_access(office):
    instance = office.create(definition(approval(office.ids["alice"])))
    with office.repo.transaction() as c:
        ref = office.repo.get(c, "workflow_instances", office.tenant, instance)
        for i in range(101):
            office.repo.insert(c, "notifications", office.tenant, {
                "kind": "handoff", "user_id": office.ids["bob"], "instance_id": instance,
                "title": "敏感标题", "body": "敏感正文", "link": "other.private/secret",
            }, document_id=f"handoff-{i}", owner_id=office.ids["bob"],
                company_id=ref["company_id"], dept_id=ref["dept_id"])
    notes = office.request("bob", "/notifications?unread=1")
    assert len(notes["items"]) == 100 and notes["unread"] == 101
    assert "敏感" not in str(notes) and "other.private" not in str(notes)
    assert office.request("bob", "/inbox")["handoffs"] == notes["items"][:50]
    with office.repo.transaction() as c:
        position = office.repo.get(c, "org_positions", office.tenant, "bob")
        updated = office.repo.replace(c, "org_positions", office.tenant, "bob", {**position, "roles": []},
                                      expected_version=position["data_version"])
    assert office.request("bob", "/inbox")["handoffs"] == []
    assert office.request("bob", "/notifications") == {"items": [], "unread": 0}
    office.request("bob", "/notifications/handoff-0/read", method="POST", status=404)
    assert office.request("bob", "/notifications/read-all", method="POST") == {"read": 0}
    with office.repo.transaction() as c:
        office.repo.replace(c, "org_positions", office.tenant, "bob", position | {"data_version": updated["data_version"]},
                            expected_version=updated["data_version"])
    assert office.request("bob", "/notifications/read-all", method="POST") == {"read": 101}
    assert office.request("bob", "/inbox")["handoffs"] == []
    assert office.request("alice", "/notifications")["unread"] == 1
