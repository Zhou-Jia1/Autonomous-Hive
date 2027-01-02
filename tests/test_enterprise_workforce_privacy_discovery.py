"""Current-policy recovery, genuine upload discovery, and damaged-derived facts."""

import hashlib
import json
import os
import re
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from test_enterprise_workforce_privacy import (
    cmd,
    durable_state,
    prepare,
    started,
)
from test_enterprise_workforce_privacy import (
    decimal_case as decimal_fixture,
)
from test_enterprise_workforce_privacy import (
    decimal_pg_url as pg_fixture,
)
from test_enterprise_workforce_privacy import (
    workforce_case as workforce_fixture,
)

from hive.enterprise.permissions import AccessPolicy
from hive.store import AccessError, ConflictError, NotFoundError

decimal_case = decimal_fixture
decimal_pg_url = pg_fixture
workforce_case = workforce_fixture


def test_http_discovery_binding_real_upload_and_identity_fence(workforce_case):
    from hive.api import create_app

    c = workforce_case
    app = create_app(c.store.data_dir, run_workers=False, database_url=getattr(c.store, "database_url", None))
    base = "/api/enterprise/workforce"
    _hr, token = c.auth.login("decimal@test.example", "decimal test password")

    def headers(user, bearer):
        return {
            "Authorization": "Bearer " + bearer,
            "X-Work-Tenant-Id": user.tenant_id,
            "X-Work-User-Id": user.user_id,
            "X-Work-Identity-Version": str(user.identity_version),
        }

    with TestClient(app) as client:
        before = durable_state(c)
        bootstrap = client.get(base + "/bootstrap", headers=headers(c.hr, token))
        assert bootstrap.status_code == 200, bootstrap.text
        assert bootstrap.json()["identity"]["user_id"] == c.hr.user_id
        assert (
            client.get(base + "/inbox?section=employees", headers=headers(c.hr, token)).json()["items"] == []
        )
        assert durable_state(c) == before
        person = client.post(
            base + "/employees",
            headers=headers(c.hr, token),
            json=cmd(employee_code="D-001", display_name="明确本人", unit_id=c.unit["id"]),
        )
        assert person.status_code == 200, person.text
        person = person.json()
        pending = client.post(
            base + "/employees/" + person["employee_id"] + "/bindings",
            headers=headers(c.hr, token),
            json=cmd(
                person["version"],
                account_id=c.employee.user_id,
                start_date="2026-01-01",
                end_date="2027-12-31",
                timezone="Asia/Shanghai",
            ),
        )
        assert pending.status_code == 200, pending.text
        pending = pending.json()
        mine = headers(c.employee, c.employee_token)
        inbox = client.get(base + "/inbox?section=bindings_pending", headers=mine).json()
        assert len(inbox["items"]) == 1 and inbox["items"][0]["actions"]["confirm"] is True
        assert inbox["count_is_total"] is False
        confirmed = client.post(
            base + "/bindings/" + pending["binding_id"] + "/confirm",
            headers=mine,
            json=cmd(pending["version"]),
        )
        assert confirmed.status_code == 200, confirmed.text
        current = client.get(base + "/employees/" + person["employee_id"], headers=mine).json()
        assert current["binding_version"] == confirmed.json()["version"]
        assert current["actions"]["create_evidence"] is True
        body = cmd(
            employee_id=person["employee_id"],
            binding_id=pending["binding_id"],
            employee_version=current["version"],
            binding_version=current["binding_version"],
            title="PRIVATE-DISCOVERY-TITLE",
            description="PRIVATE-DISCOVERY-DESCRIPTION",
        )
        created = client.post(base + "/evidence-records", headers=mine, json=body)
        assert created.status_code == 200, created.text
        original = created.json()
        assert client.post(base + "/evidence-records", headers=mine, json=body).json() == original
        recovery = client.get(base + "/commands/" + body["idempotency_key"], headers=mine).json()
        assert recovery["receipt"] == original and "request_json" not in recovery
        assert client.get(
            base + "/commands/" + body["idempotency_key"], headers=headers(c.manager, c.manager_token)
        ).json() == {"found": False}
        uploaded = client.post(
            "/api/enterprise/records/" + original["record_id"] + "/materials",
            headers=mine,
            data={"version": original["version"], "idempotency_key": "native-upload-key"},
            files={"file": ("PRIVATE-DISCOVERY-FILENAME.txt", c.blob, "text/plain")},
        )
        assert uploaded.status_code == 200, uploaded.text
        uploaded = uploaded.json()
        evidence = client.get(base + "/inbox?section=evidence", headers=mine).json()
        assert original["record_id"] in {item["record_id"] for item in evidence["items"]}
        manager = headers(c.manager, c.manager_token)
        assert client.get(base + "/inbox?section=evidence", headers=manager).json()["items"] == []
        assert (
            client.get("/api/enterprise/records/" + original["record_id"], headers=manager).status_code == 403
        )
        now = datetime.now(UTC)
        grant = client.post(
            base + "/evidence-grants",
            headers=mine,
            json=cmd(
                employee_id=person["employee_id"],
                binding_id=pending["binding_id"],
                record_id=original["record_id"],
                material_id=uploaded["material"]["id"],
                source_version=uploaded["record"]["version"],
                material_version=uploaded["material"]["version"],
                purpose="workforce.evidence.verify",
                rule_version="native-r1",
                verifier_user_id=c.checker.user_id,
                starts_at=(now - timedelta(minutes=1)).isoformat(),
                expires_at=(now + timedelta(days=1)).isoformat(),
            ),
        )
        assert grant.status_code == 200, grant.text
        grant = grant.json()
        checker = headers(c.checker, c.checker_token)
        sent = client.get(base + "/inbox?section=grants_sent", headers=mine).json()["items"]
        received = client.get(base + "/inbox?section=grants_received", headers=checker).json()["items"]
        assert (
            sent[0]["employee_id"] == person["employee_id"] and sent[0]["binding_id"] == pending["binding_id"]
        )
        assert received[0]["rule_version"] == "native-r1" and "record_id" not in received[0]
        assert "PRIVATE-" not in str(received) and uploaded["material"]["sha256"] not in str(received)
        assert client.get(base + "/inbox?section=grants_received", headers=manager).json()["items"] == []
        assert (
            client.get(base + "/evidence-grants/" + grant["grant_id"] + "/download", headers=checker).content
            == c.blob
        )
        verified = client.post(
            base + "/evidence-grants/" + grant["grant_id"] + "/verify",
            headers=checker,
            json=cmd(grant["version"], result="checked", rule_version="native-r1"),
        )
        assert verified.status_code == 200, verified.text
        receipts = client.get(
            base + "/evidence-grants/" + grant["grant_id"] + "/receipts", headers=mine
        ).json()
        assert receipts["items"][0]["receipt_id"] == verified.json()["receipt_id"]
        summary = c.service.publish_summary(
            c.employee,
            cmd(
                employee_id=person["employee_id"],
                binding_id=pending["binding_id"],
                grant_id=grant["grant_id"],
                receipt_id=verified.json()["receipt_id"],
                start_at="2026-11-13T09:00:00+08:00",
                end_at="2026-11-13T13:00:00+08:00",
                timezone="Asia/Shanghai",
                unit="days",
                quantity="0.5",
                rule_version="native-r1",
                approver_user_ids=[c.manager.user_id],
                availability_user_ids=[c.planner.user_id],
                release_expires_at=(now + timedelta(days=2)).isoformat(),
            ),
        )
        submitted = started(c, summary)
        contract = {
            "backend": "postgres" if hasattr(c.store, "pool") else "sqlite",
            "bootstrap": bootstrap.json(),
            "evidence_create": original,
            "evidence_create_recovery": recovery,
            "receipts": receipts,
            "summary_owner": c.service.summary(c.employee, summary["summary_id"]),
            "summary_manager": c.service.summary(c.manager, summary["summary_id"]),
            "inbox": {
                role: {
                    section: c.service.inbox(actor, section) for section in bootstrap.json()["inbox_sections"]
                }
                for role, actor in (
                    ("hr", c.hr),
                    ("employee", c.employee),
                    ("checker", c.checker),
                    ("manager", c.manager),
                )
            },
        }
        c.service.act(
            c.manager,
            summary["summary_id"],
            cmd(
                submitted["version"],
                process_version=submitted["process_version"],
                action="approve",
                comment="本人真实核对安全摘要",
            ),
        )
        contract["availability_planner"] = c.service.availability(
            c.planner, person["employee_id"], "2026-11-13T00:00:00Z", "2026-11-14T00:00:00Z"
        )
        if target := os.environ.get("HIVE_WORKFORCE_DTO_OUTPUT"):
            # Anonymous copies preserve field types/relations. Credentials and
            # source bytes are never captured; own title/name/hash are redacted.
            serialized = json.dumps(contract, ensure_ascii=False)
            serialized = re.sub(
                r"\b[0-9a-f]{32,64}\b",
                lambda match: hashlib.sha256(("anonymous:" + match[0]).encode()).hexdigest()[: len(match[0])],
                serialized,
            )
            for private in (
                "PRIVATE-DISCOVERY-TITLE",
                "PRIVATE-DISCOVERY-DESCRIPTION",
                "PRIVATE-DISCOVERY-FILENAME.txt",
                "PRIVATE-MEDICAL-NAME-SENTINEL",
                "PRIVATE-DIAGNOSIS-SENTINEL.txt",
            ):
                serialized = serialized.replace(private, "本人私有材料（已脱敏）")
            output = Path(target)
            output.mkdir(parents=True, exist_ok=True)
            (output / (contract["backend"] + ".json")).write_text(serialized, encoding="utf-8")
        stale = {**mine, "X-Work-Identity-Version": str(c.employee.identity_version + 1)}
        state = durable_state(c)
        denied = client.post(
            base + "/evidence-records", headers=stale, json={**body, "idempotency_key": "stale-identity"}
        )
        assert denied.status_code == 409 and denied.json()["detail"]["code"] == "identity_changed"
        assert durable_state(c) == state


def test_summary_current_object_and_field_policy_fences_get_inbox_and_original_receipts(workforce_case):
    c = workforce_case
    _, _, _, _, summary = prepare(c)
    submitted = started(c, summary)
    with c.store._read_snapshot() as db:
        row = db.execute(
            "SELECT request_json FROM enterprise_workforce_commands WHERE action='summary.publish' AND target_id=?",
            (summary["summary_id"],),
        ).fetchone()
        key = json.loads(row["request_json"])["idempotency_key"]
    assert c.service.command_status(c.employee, key)["receipt"] == summary
    assert c.service.inbox(c.manager, "approvals")["items"][0]["summary_id"] == summary["summary_id"]
    policies = AccessPolicy(c.store)
    policy = policies.save(
        c.hr, "workforce_leave_summary", {"version": 0, "fields": {"quantity": {"read": []}}}
    )
    for actor in (c.employee, c.manager):
        with pytest.raises((AccessError, NotFoundError)):
            c.service.summary(actor, summary["summary_id"])
        assert c.service.inbox(actor, "summaries")["items"] == []
        assert c.service.inbox(actor, "approvals")["items"] == []
    with pytest.raises((AccessError, NotFoundError)):
        c.service.command_status(c.employee, key)
    with c.store._read_snapshot() as db:
        original_body = json.loads(
            db.execute(
                "SELECT request_json FROM enterprise_workforce_commands WHERE action='summary.publish' AND target_id=?",
                (summary["summary_id"],),
            ).fetchone()["request_json"]
        )
    with pytest.raises((AccessError, NotFoundError)):
        c.service.publish_summary(c.employee, original_body)
    with pytest.raises((AccessError, NotFoundError)):
        c.service.act(
            c.manager,
            summary["summary_id"],
            cmd(
                submitted["version"],
                process_version=submitted["process_version"],
                action="approve",
                comment="当前完整字段已撤销",
            ),
        )
    policy = policies.save(
        c.hr, "workforce_leave_summary", {"version": policy["version"], "actions": {"read": []}}
    )
    with pytest.raises((AccessError, NotFoundError)):
        c.service.summary(c.manager, summary["summary_id"])
    assert c.service.inbox(c.manager, "summaries")["items"] == []
    with pytest.raises((AccessError, NotFoundError)):
        c.service.command_status(c.employee, key)


def test_minimal_busy_rejects_damaged_summary_metadata_and_process_snapshot(workforce_case):
    c = workforce_case
    person, _, _, receipt, summary = prepare(c)
    submitted = started(c, summary)
    approved = c.service.act(
        c.manager,
        summary["summary_id"],
        cmd(
            submitted["version"],
            process_version=submitted["process_version"],
            action="approve",
            comment="真实完整摘要批准",
        ),
    )

    def busy():
        return c.service.availability(
            c.planner, person["employee_id"], "2026-11-13T00:00:00Z", "2026-11-14T00:00:00Z"
        )["intervals"][0]["state"]

    assert busy() == "busy"
    with c.store._read_snapshot() as db:
        original = dict(
            db.execute(
                "SELECT * FROM documents WHERE kind='enterprise_processes' AND id=?",
                (approved["process_id"],),
            ).fetchone()
        )
    broken = json.loads(original["data"])
    broken["snapshot"]["quantity"] = "999"
    # Deliberate storage corruption tests integrity, never fabricates an approval.
    with c.store._transaction() as db:
        db.execute(
            "UPDATE documents SET data=? WHERE kind='enterprise_processes' AND id=?",
            (c.store._json(broken), approved["process_id"]),
        )
    assert busy() == "unknown"
    with pytest.raises((AccessError, NotFoundError)):
        c.store.get("enterprise_processes", approved["process_id"], c.manager)
    with c.store._transaction() as db:
        db.execute(
            "UPDATE documents SET data=? WHERE kind='enterprise_processes' AND id=?",
            (original["data"], approved["process_id"]),
        )
    assert busy() == "busy"
    for column, value in (("scope", "team"), ("owner_id", c.manager.user_id), ("task_id", "broken-task")):
        with c.store._transaction() as db:
            old = db.execute(
                "SELECT " + column + " FROM documents WHERE kind='enterprise_records' AND id=?",
                (summary["summary_id"],),
            ).fetchone()[column]
            db.execute(
                "UPDATE documents SET " + column + "=? WHERE kind='enterprise_records' AND id=?",
                (value, summary["summary_id"]),
            )
        assert busy() == "unknown"
        with c.store._transaction() as db:
            db.execute(
                "UPDATE documents SET " + column + "=? WHERE kind='enterprise_records' AND id=?",
                (old, summary["summary_id"]),
            )
        assert busy() == "busy"
    assert c.service.receipts(c.employee, receipt["grant_id"])["items"][0]["result"] == "checked"


def test_damaged_submitted_process_blocks_new_actions_and_keeps_original_facts(workforce_case):
    c = workforce_case
    _, _, _, receipt, summary = prepare(c)
    submitted = started(c, summary)
    with c.store._transaction() as db:
        process = c.store._document(
            db.execute(
                "SELECT * FROM documents WHERE kind='enterprise_processes' AND id=?",
                (submitted["process_id"],),
            ).fetchone()
        )
        process["snapshot"]["quantity"] = "999"
        data = json.loads(
            db.execute(
                "SELECT data FROM documents WHERE kind='enterprise_processes' AND id=?",
                (submitted["process_id"],),
            ).fetchone()["data"]
        )
        data["snapshot"] = process["snapshot"]
        db.execute(
            "UPDATE documents SET data=? WHERE kind='enterprise_processes' AND id=?",
            (c.store._json(data), submitted["process_id"]),
        )
    original = durable_state(c)
    with pytest.raises((AccessError, ConflictError, NotFoundError)):
        c.service.act(
            c.manager,
            summary["summary_id"],
            cmd(
                submitted["version"],
                process_version=submitted["process_version"],
                action="approve",
                comment="损坏来源不可继续批准",
            ),
        )
    assert durable_state(c) == original
    view = c.service.summary(c.manager, summary["summary_id"])
    assert view["current_verification"] == "unknown"
    assert not any(view["actions"][action] for action in ("approve", "reject", "transfer"))
    assert c.service.receipts(c.employee, receipt["grant_id"])["items"][0]["result"] == "checked"


def test_bootstrap_definitions_respect_existing_private_task_parent(workforce_case):
    from hive.enterprise.processes import ProcessService

    c = workforce_case
    task = c.store.create("tasks", {"title": "私有流程定义父任务", "status": "paused"}, c.employee)
    hidden = c.store.create(
        "enterprise_process_definitions",
        {
            "name": "PRIVATE-HIDDEN-DEFINITION",
            "object_key": "workforce_leave_summary",
            "nodes": [{"id": "review", "type": "approval", "assignee_ids": [c.manager.user_id]}],
        },
        c.employee,
        scope="team",
        task_id=task["id"],
    )
    assert hidden["id"] not in {row["id"] for row in ProcessService(c.store, None).definitions(c.manager)}
    assert hidden["id"] not in {row["id"] for row in c.service.bootstrap(c.manager)["definition_options"]}
