"""Independent actual HTTP/SQLite/PostgreSQL boundary probes, no fake source facts."""
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from uuid import uuid4

from fastapi.testclient import TestClient
from test_enterprise_decimal import decimal_case as decimal_fixture
from test_enterprise_decimal import decimal_pg_url as postgres_fixture
from test_enterprise_work_items import work_case as work_fixture

from hive.enterprise.permissions import AccessPolicy
from hive.enterprise.work_items import WorkItemService

decimal_case = decimal_fixture
decimal_pg_url = postgres_fixture
work_case = work_fixture


def drain(service, now=None):
    for _ in range(5):
        service.tick(now=now, limit=1000)


def owner_client(c):
    _, token = c.auth.login("decimal@test.example", "decimal test password")
    return TestClient(c.client.app, headers={"Authorization": "Bearer " + token})


def item_for(client, source_id):
    response = client.get("/api/enterprise/work-items")
    assert response.status_code == 200, response.text
    return next(item for item in response.json()["items"] if item["source_id"] == source_id)


def count(c, table, where="", args=()):
    allowed = {"enterprise_work_items", "enterprise_work_notifications", "enterprise_work_commands", "enterprise_work_schedules"}
    assert table in allowed
    with c.store._read_snapshot() as connection:
        return connection.execute("SELECT COUNT(*) AS n FROM " + table + where, args).fetchone()["n"]


def assert_no_sentinel(response, c):
    assert c.record["title"] not in response.text
    assert c.record["values"]["details"] not in response.text


def transfer_to_owner(c):
    response = c.client.post(f'/api/enterprise/processes/{c.process["id"]}/actions', json={
        "version": c.process["version"], "action": "transfer", "target_user_id": c.owner.user_id,
        "comment": "独立加固：实际交接责任给发起人"})
    assert response.status_code == 200, response.text
    assert response.json()["assignee_ids"] == [c.owner.user_id]
    return response.json()


def new_process(c, nodes):
    definition = c.processes.create_definition(c.owner, {"name": "独立真实阶段与版本", "object_key": "work_case", "nodes": nodes})
    record = c.records.create(c.owner, {"object_key": "work_case", "title": "独立真实多阶段事项", "scope": "team",
        "values": {"details": "独立同键与CAS资料"}})
    process = c.processes.start(c.owner, {"record_id": record["id"], "definition_id": definition["id"], "idempotency_key": uuid4().hex})
    return record, process


def policy_body(item, now, *, escalation=None):
    return {"version": item["version"], "source_version": item["source_version"], "idempotency_key": uuid4().hex,
        "due_at": (now - timedelta(minutes=1)).isoformat(), "repeat_minutes": 15,
        "reason": "独立加固：明确本站期限而不改正式业务期限",
        "escalate_after_minutes": 0 if escalation else None, "escalate_user_ids": escalation or []}


def test_committed_read_replay_after_actual_acl_loss_and_cross_tenant_has_no_body(work_case):
    c = work_case
    drain(c.service)
    item = item_for(c.client, c.process["id"])
    notices = c.client.get("/api/enterprise/work-notifications").json()["items"]
    notice = next(row for row in notices if row["item_id"] == item["id"])
    request = {"version": notice["version"], "idempotency_key": uuid4().hex}
    before = c.processes.get(c.owner, c.process["id"])
    # Ignore the first response as an unknown transport outcome, then revoke the
    # actual source field. A saved read command is not a stale-body capability.
    first = c.client.post(f'/api/enterprise/work-notifications/{notice["id"]}/read', json=request)
    assert first.status_code == 200 and first.json()["business_completed"] is False
    assert c.processes.get(c.owner, c.process["id"]) == before
    prior = count(c, "enterprise_work_notifications", " WHERE recipient_id=?", (c.reviewer.user_id,))
    AccessPolicy(c.store).save(c.owner, "work_case", {"version": 0, "fields": {"details": {"read": [{"type": "owner"}]}}})
    replay = c.client.post(f'/api/enterprise/work-notifications/{notice["id"]}/read', json=request)
    assert replay.status_code == 403, replay.text
    assert_no_sentinel(replay, c)
    for endpoint in ("/api/enterprise/work-items", "/api/enterprise/work-notifications"):
        response = c.client.get(endpoint)
        assert response.status_code == 200 and response.json()["items"] == []
        assert_no_sentinel(response, c)
    detail = c.client.get('/api/enterprise/work-items/' + item["id"])
    assert detail.status_code == 403
    assert_no_sentinel(detail, c)
    drain(WorkItemService(c.store), datetime.now(UTC) + timedelta(days=7))
    assert count(c, "enterprise_work_notifications", " WHERE recipient_id=?", (c.reviewer.user_id,)) == prior
    outsider, token = c.auth.register("hardening-outside@work.test", "synthetic outside password", "其他租户")
    assert outsider.tenant_id != c.owner.tenant_id
    with TestClient(c.client.app, headers={"Authorization": "Bearer " + token}) as client:
        for endpoint in ("/api/enterprise/work-items", "/api/enterprise/work-notifications"):
            response = client.get(endpoint)
            assert response.status_code == 200 and response.json()["items"] == []
            assert_no_sentinel(response, c)
        for endpoint in ('/api/enterprise/work-items/' + item["id"],):
            response = client.get(endpoint)
            assert response.status_code in {403, 404}
            assert_no_sentinel(response, c)
        response = client.post(f'/api/enterprise/work-notifications/{notice["id"]}/read', json=request)
        assert response.status_code in {403, 404}
        assert_no_sentinel(response, c)


def test_escalation_read_cannot_approve_and_disabled_target_does_not_receive_more(work_case):
    c = work_case
    transfer_to_owner(c)
    now = datetime.now(UTC)
    drain(c.service, now)
    with owner_client(c) as client:
        item = item_for(client, c.process["id"])
        body = policy_body(item, now, escalation=[c.reviewer.user_id])
        response = client.post(f'/api/enterprise/work-items/{item["id"]}/schedule', json=body)
        assert response.status_code == 200, response.text
    drain(c.service, now)
    escalation = item_for(c.client, c.process["id"])
    assert escalation["recipient_role"] == "escalation" and escalation["actions"] == []
    before = c.processes.get(c.owner, c.process["id"])
    assert before["assignee_ids"] == [c.owner.user_id]
    forbidden = c.client.post(escalation["action_endpoint"], json={"version": before["version"],
        "action": "approve", "comment": "升级收件人没有获得审批人身份"})
    assert forbidden.status_code == 403, forbidden.text
    notice = next(row for row in c.client.get("/api/enterprise/work-notifications").json()["items"] if row["phase"] == "escalated")
    read = c.client.post(f'/api/enterprise/work-notifications/{notice["id"]}/read', json={"version": notice["version"], "idempotency_key": uuid4().hex})
    assert read.status_code == 200 and read.json()["business_completed"] is False
    assert c.processes.get(c.owner, c.process["id"]) == before
    prior = count(c, "enterprise_work_notifications", " WHERE recipient_id=?", (c.reviewer.user_id,))
    c.auth.set_member_status(c.owner, c.reviewer.user_id, {"version": 0, "enabled": False, "reason": "独立测试停用升级目标"})
    for endpoint in ("/api/enterprise/work-items", "/api/enterprise/work-notifications"):
        response = c.client.get(endpoint)
        assert response.status_code == 403
        assert_no_sentinel(response, c)
    drain(WorkItemService(c.store), now + timedelta(hours=2))
    assert count(c, "enterprise_work_notifications", " WHERE recipient_id=?", (c.reviewer.user_id,)) == prior
    assert c.processes.get(c.owner, c.process["id"]) == before


def test_explicit_escalation_target_must_be_current_source_reader_and_same_tenant(work_case):
    c = work_case
    transfer_to_owner(c)
    now = datetime.now(UTC)
    drain(c.service, now)
    outsider, _ = c.auth.register("foreign-target@work.test", "synthetic foreign password", "外租户升级目标")
    with owner_client(c) as client:
        item = item_for(client, c.process["id"])
        bad = policy_body(item, now, escalation=[outsider.user_id])
        response = client.post(f'/api/enterprise/work-items/{item["id"]}/schedule', json=bad)
        assert response.status_code in {403, 404}, response.text
        assert count(c, "enterprise_work_schedules") == 0 and count(c, "enterprise_work_commands") == 0
        body = policy_body(item, now, escalation=[c.reviewer.user_id])
        body["due_at"] = (now + timedelta(minutes=10)).isoformat()
        response = client.post(f'/api/enterprise/work-items/{item["id"]}/schedule', json=body)
        assert response.status_code == 200, response.text
    AccessPolicy(c.store).save(c.owner, "work_case", {"version": 0, "fields": {"details": {"read": [{"type": "owner"}]}}})
    drain(WorkItemService(c.store), now + timedelta(hours=1))
    assert count(c, "enterprise_work_items", " WHERE recipient_id=? AND recipient_role='escalation'", (c.reviewer.user_id,)) == 0
    assert c.client.get("/api/enterprise/work-items").json()["items"] == []
    assert c.client.get("/api/enterprise/work-notifications").json()["items"] == []


def test_actual_partial_approval_changes_source_version_without_rebinding_original_sla(work_case):
    c = work_case
    _, process = new_process(c, [{"id": "review", "type": "approval", "approval": "all",
        "assignee_ids": [c.owner.user_id, c.reviewer.user_id], "next": "end"}, {"id": "end", "type": "end"}])
    now = datetime.now(UTC)
    drain(c.service, now)
    with owner_client(c) as client:
        item = item_for(client, process["id"])
        old = policy_body(item, now)
        # Actual partial human approval retains node/assignees but bumps source
        # version. The projection row has deliberately not been refreshed yet.
        partial = c.client.post(f'/api/enterprise/processes/{process["id"]}/actions', json={
            "version": process["version"], "action": "approve", "comment": "本人完成其中一票"})
        assert partial.status_code == 200 and partial.json()["status"] == "waiting_approval"
        stale = client.post(f'/api/enterprise/work-items/{item["id"]}/schedule', json=old)
        assert stale.status_code == 409, stale.text
        assert count(c, "enterprise_work_schedules") == 0 and count(c, "enterprise_work_commands") == 0
        fresh = item_for(client, process["id"])
        assert fresh["id"] == item["id"] and fresh["source_version"] > item["source_version"]
        body = policy_body(fresh, now)
        committed = client.post(f'/api/enterprise/work-items/{item["id"]}/schedule', json=body)
        assert committed.status_code == 200, committed.text
        assert client.post(f'/api/enterprise/work-items/{item["id"]}/schedule', json=body).json()["replayed"] is True
        assert count(c, "enterprise_work_schedules") == 1 and count(c, "enterprise_work_commands") == 1
        assert c.processes.get(c.owner, process["id"])["status"] == "waiting_approval"


def test_real_stage_transition_old_committed_key_cannot_bind_new_item(work_case):
    c = work_case
    _, process = new_process(c, [{"id": "first", "type": "approval", "assignee_ids": [c.owner.user_id], "next": "second"},
        {"id": "second", "type": "approval", "assignee_ids": [c.owner.user_id], "next": "end"}, {"id": "end", "type": "end"}])
    now = datetime.now(UTC)
    drain(c.service, now)
    with owner_client(c) as client:
        old = item_for(client, process["id"])
        body = policy_body(old, now)
        response = client.post(f'/api/enterprise/work-items/{old["id"]}/schedule', json=body)
        assert response.status_code == 200, response.text
        advance = client.post(old["action_endpoint"], json={"version": old["source_version"], "action": "approve", "comment": "本人只完成第一阶段"})
        assert advance.status_code == 200 and advance.json()["current_node"] == "second"
        replay = client.post(f'/api/enterprise/work-items/{old["id"]}/schedule', json=body)
        assert replay.status_code == 200 and replay.json()["replayed"] is True
        assert replay.json()["item"]["id"] == old["id"] and replay.json()["item"]["state"] == "closed"
        stale = client.post(f'/api/enterprise/work-items/{old["id"]}/schedule', json={**body, "idempotency_key": uuid4().hex})
        assert stale.status_code == 409, stale.text
        drain(WorkItemService(c.store), now)
        current = item_for(client, process["id"])
        assert current["id"] != old["id"] and current["schedule"]["schedule_version"] == 0
        wrong_target = client.post(f'/api/enterprise/work-items/{current["id"]}/schedule', json={
            **body, "version": current["version"], "source_version": current["source_version"]})
        assert wrong_target.status_code == 409, wrong_target.text
        assert count(c, "enterprise_work_schedules") == 1 and count(c, "enterprise_work_commands") == 1
        assert c.processes.get(c.owner, process["id"])["current_node"] == "second"


def test_projection_crash_before_done_rolls_back_then_real_restart_workers_do_not_repeat_source(work_case, monkeypatch):
    c = work_case
    original_process = c.processes.get(c.owner, c.process["id"])
    original_record = c.records.get(c.owner, c.record["id"])
    c.service.ingest(1000)
    actual = c.service._sync
    witnessed = []

    def fail_after_actual_projection(connection, *args, **kwargs):
        actual(connection, *args, **kwargs)
        witnessed.append(connection.execute("SELECT COUNT(*) AS n FROM enterprise_work_notifications").fetchone()["n"])
        raise OSError("Synthetic crash after actual projection and before durable outbox done")

    monkeypatch.setattr(c.service, "_sync", fail_after_actual_projection)
    c.service.tick(limit=1000)
    assert witnessed and all(number >= 1 for number in witnessed)
    assert count(c, "enterprise_work_items") == 0 and count(c, "enterprise_work_notifications") == 0
    with c.store._read_snapshot() as connection:
        pending = list(connection.execute("SELECT state,attempts,next_attempt_at FROM enterprise_work_outbox"))
    assert pending and all(row["state"] == "pending" and row["attempts"] >= 1 and row["next_attempt_at"] for row in pending)
    retry_at = max(datetime.fromisoformat(row["next_attempt_at"]) for row in pending) + timedelta(seconds=1)
    workers = [WorkItemService(c.store), WorkItemService(c.store)]
    with ThreadPoolExecutor(2) as executor:
        list(executor.map(lambda service: service.tick(now=retry_at, limit=1000), workers))
    drain(workers[0], retry_at)
    assert count(c, "enterprise_work_items", " WHERE recipient_id=? AND recipient_role='responsible'", (c.reviewer.user_id,)) == 1
    assert count(c, "enterprise_work_items", " WHERE recipient_id=? AND recipient_role='owner_tracking'", (c.owner.user_id,)) == 1
    assert count(c, "enterprise_work_notifications", " WHERE recipient_id=?", (c.reviewer.user_id,)) == 1
    assert count(c, "enterprise_work_notifications", " WHERE recipient_id=?", (c.owner.user_id,)) == 1
    with c.store._read_snapshot() as connection:
        done = list(connection.execute("SELECT state,attempts FROM enterprise_work_outbox"))
    assert all(row["state"] == "done" and row["attempts"] >= 2 for row in done)
    assert c.processes.get(c.owner, c.process["id"]) == original_process
    assert c.records.get(c.owner, c.record["id"]) == original_record


def test_poison_pending_source_does_not_starve_next_real_source_in_bounded_batches(work_case, monkeypatch):
    c = work_case
    _, healthy = new_process(c, [{"id": "review", "type": "approval", "assignee_ids": [c.reviewer.user_id], "next": "end"},
        {"id": "end", "type": "end"}])
    bad_before = c.processes.get(c.owner, c.process["id"])
    healthy_before = c.processes.get(c.owner, healthy["id"])
    c.service.ingest(1000)
    actual = c.service._sync
    failed_calls = []

    def persistent_one_source_failure(connection, user, source, identifier, now):
        result = actual(connection, user, source, identifier, now)
        if identifier == c.process["id"]:
            failed_calls.append(identifier)
            raise OSError("Synthetic persistent environment failure confined to one actual source")
        return result

    monkeypatch.setattr(c.service, "_sync", persistent_one_source_failure)
    # Every source is real and readable; only the first source's transaction is
    # poisoned. A bounded scheduler must let the independent later source run.
    for _ in range(6):
        c.service.tick(limit=1)
    visible = c.client.get("/api/enterprise/work-items")
    assert visible.status_code == 200, visible.text
    assert failed_calls
    assert any(item["source_id"] == healthy["id"] for item in visible.json()["items"]), \
        "A retained failed outbox row monopolized every bounded batch and starved a separate real source"
    assert c.processes.get(c.owner, c.process["id"]) == bad_before
    assert c.processes.get(c.owner, healthy["id"]) == healthy_before


def test_retry_deferral_survives_restart_and_actual_new_source_event_then_recovers_once(work_case, monkeypatch):
    c = work_case
    now = datetime.now(UTC)
    c.service.ingest(1000)
    actual = c.service._sync

    def fail_after_real_projection(connection, *args, **kwargs):
        actual(connection, *args, **kwargs)
        raise OSError("Synthetic temporary per-source failure, not a business rejection")

    monkeypatch.setattr(c.service, "_sync", fail_after_real_projection)
    c.service.tick(now=now, limit=1000)
    assert count(c, "enterprise_work_items") == 0 and count(c, "enterprise_work_notifications") == 0
    with c.store._read_snapshot() as connection:
        first = list(connection.execute("SELECT id,state,next_attempt_at,last_error_code FROM enterprise_work_outbox"))
    assert first and all(row["state"] == "pending" and row["last_error_code"] == "projection_failed" for row in first)
    retry_at = max(datetime.fromisoformat(row["next_attempt_at"]) for row in first)
    # A real authenticated transfer produces the new event. No manually forged
    # doc.changed event, approved flag or source status is used.
    current = c.processes.get(c.reviewer, c.process["id"])
    transfer = c.client.post(f'/api/enterprise/processes/{c.process["id"]}/actions', json={"version": current["version"],
        "action": "transfer", "target_user_id": c.owner.user_id, "comment": "真实新事件不能冲破旧来源退避"})
    assert transfer.status_code == 200, transfer.text
    process_after_transfer = c.processes.get(c.owner, c.process["id"])
    record_after_transfer = c.records.get(c.owner, c.record["id"])
    restarted = WorkItemService(c.store)
    restarted.ingest(1000)
    with c.store._read_snapshot() as connection:
        inherited = list(connection.execute("SELECT id,state,next_attempt_at,last_error_code FROM enterprise_work_outbox"))
    assert len(inherited) > len(first)
    assert all(row["state"] == "pending" and datetime.fromisoformat(row["next_attempt_at"]) >= retry_at for row in inherited)
    observed = []
    resumed_actual = restarted._sync

    def observe_sync(*args, **kwargs):
        observed.append(True)
        return resumed_actual(*args, **kwargs)

    monkeypatch.setattr(restarted, "_sync", observe_sync)
    restarted.tick(now=now + timedelta(seconds=1), limit=1000)
    assert not observed and count(c, "enterprise_work_items") == 0
    resumed_now = retry_at + timedelta(seconds=1)
    workers = [restarted, WorkItemService(c.store)]
    with ThreadPoolExecutor(2) as executor:
        list(executor.map(lambda service: service.tick(now=resumed_now, limit=1000), workers))
    drain(workers[1], resumed_now)
    assert count(c, "enterprise_work_items") == 1
    assert count(c, "enterprise_work_items", " WHERE recipient_id=? AND recipient_role='responsible'", (c.owner.user_id,)) == 1
    assert count(c, "enterprise_work_notifications") == 1
    with c.store._read_snapshot() as connection:
        done = list(connection.execute("SELECT state,next_attempt_at,last_error_code FROM enterprise_work_outbox"))
    assert all(row["state"] == "done" and row["next_attempt_at"] == "" and row["last_error_code"] is None for row in done)
    assert c.processes.get(c.owner, c.process["id"]) == process_after_transfer
    assert c.records.get(c.owner, c.record["id"]) == record_after_transfer


def test_actual_source_completion_closes_durable_owner_tracking_as_well_as_responsible(work_case):
    c = work_case
    drain(c.service)
    with owner_client(c) as client:
        tracking = item_for(client, c.process["id"])
        assert tracking["recipient_role"] == "owner_tracking" and tracking["actions"] == []
    responsible = item_for(c.client, c.process["id"])
    completed = c.client.post(responsible["action_endpoint"], json={"version": responsible["source_version"],
        "action": "approve", "comment": "实际原审批人完成来源，持久投影应同步关闭"})
    assert completed.status_code == 200 and completed.json()["status"] == "completed"
    assert c.records.get(c.owner, c.record["id"])["status"] == "approved"
    drain(WorkItemService(c.store), datetime.now(UTC) + timedelta(days=1))
    with c.store._read_snapshot() as connection:
        persisted = list(connection.execute("SELECT id,state,recipient_role FROM enterprise_work_items WHERE source='process' AND source_id=?", (c.process["id"],)))
    assert {row["recipient_role"] for row in persisted} == {"owner_tracking", "responsible"}
    assert all(row["state"] == "closed" for row in persisted), \
        "The public recomputed closed view concealed a durable owner_tracking row that remained open forever"


def test_existing_open_source_sweep_failure_cannot_block_independent_due_notifications(work_case, monkeypatch):
    c = work_case
    now = datetime.now(UTC)
    with owner_client(c) as client:
        cancelled = client.post(f'/api/enterprise/processes/{c.process["id"]}/actions', json={
            "version": c.process["version"], "action": "cancel", "comment": "仅关闭夹具默认来源，建立恰两条独立新来源"})
        assert cancelled.status_code == 200 and cancelled.json()["status"] == "cancelled"
        sources = []
        for node in ("one", "two"):
            _, process = new_process(c, [{"id": node, "type": "approval", "assignee_ids": [c.owner.user_id], "next": "end"},
                {"id": "end", "type": "end"}])
            sources.append(process)
        drain(c.service, now)
        items = client.get("/api/enterprise/work-items").json()["items"]
        assert len(items) == 2 and all(item["recipient_role"] == "responsible" for item in items)
        ordered = sorted(items, key=lambda item: item["id"])
        bad, healthy = ordered
        body = policy_body(healthy, now)
        body.update(due_at=(now + timedelta(minutes=10)).isoformat(), remind_before_minutes=0)
        response = client.post(f'/api/enterprise/work-items/{healthy["id"]}/schedule', json=body)
        assert response.status_code == 200, response.text
        drain(c.service, now)  # All source outboxes are done before timer-only probes.
        with c.store._read_snapshot() as connection:
            assert connection.execute("SELECT COUNT(*) AS n FROM enterprise_work_outbox WHERE state='pending'").fetchone()["n"] == 0
        source_before = {process["id"]: c.processes.get(c.owner, process["id"]) for process in sources}
        original = c.service._sync

        def fail_only_existing_source(connection, user, source, identifier, clock):
            result = original(connection, user, source, identifier, clock)
            if identifier == bad["source_id"]:
                raise OSError("Synthetic persistent failure while sweeping one existing open source")
            return result

        monkeypatch.setattr(c.service, "_sync", fail_only_existing_source)
        escaped = []
        for limit, clock, expected_slots in ((1, now + timedelta(minutes=11), 1), (100, now + timedelta(minutes=31), 2)):
            for _ in range(6):
                try:
                    c.service.tick(now=clock, limit=limit)
                except OSError:
                    escaped.append(limit)
            for process in sources:
                assert c.processes.get(c.owner, process["id"]) == source_before[process["id"]]
            notices = client.get("/api/enterprise/work-notifications").json()["items"]
            overdue = [notice for notice in notices if notice["item_id"] == healthy["id"] and notice["phase"] == "overdue"]
            assert len(overdue) == expected_slots, \
                f"Timer sweep with batch {limit} repeatedly aborted at one bad source before the healthy due slot"
        assert not escaped, "One source's unexpected environment failure escaped the per-source timer bulkhead"
