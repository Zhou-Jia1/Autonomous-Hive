"""Real private bytes, independent accounts, actual human process and SQL persistence."""

import hashlib
import io
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi import FastAPI, Header
from fastapi.testclient import TestClient
from test_enterprise_decimal import decimal_case as decimal_fixture
from test_enterprise_decimal import decimal_pg_url as postgres_fixture

from hive.auth import Auth
from hive.enterprise.materials import RecordMaterials
from hive.enterprise.organisation import OrganisationService, UnitCreate
from hive.enterprise.processes import ProcessService
from hive.provider import ModelProvider
from hive.store import AccessError, NotFoundError

decimal_case = decimal_fixture
decimal_pg_url = postgres_fixture


def cmd(version=0, **fields):
    return {"version": version, "idempotency_key": uuid4().hex, **fields}


@pytest.fixture
def workforce_case(decimal_case, monkeypatch):
    from hive.enterprise.workforce_privacy import WorkforcePrivacyService

    store, hr, records = decimal_case
    auth = Auth(store)
    people = {}
    for key in ("employee", "checker", "manager", "planner"):
        user, token = auth.register(
            key + "@workforce.test", "workforce privacy password", key, invite_token=auth.invite(hr)
        )
        people[key] = user
        people[key + "_token"] = token
    other, other_token = auth.register("other@workforce.test", "workforce other password", "other tenant")
    unit = OrganisationService(store).create_unit(hr, UnitCreate(name="真实人员单位", type="department"))
    records.publish_schema(
        hr,
        {
            "key": "private_evidence",
            "name": "本人私有证明",
            "fields": [{"key": "private_reason", "label": "私有原文", "type": "string"}],
        },
    )
    proof = records.create(
        people["employee"],
        {
            "object_key": "private_evidence",
            "title": "PRIVATE-MEDICAL-NAME-SENTINEL",
            "scope": "private",
            "values": {"private_reason": "PRIVATE-MEDICAL-REASON-SENTINEL"},
        },
    )
    materials = RecordMaterials(store)
    blob = b"PRIVATE-HR-BYTES-SENTINEL actual nonempty original\n"
    uploaded = materials.upload(
        people["employee"],
        proof["id"],
        proof["version"],
        uuid4().hex,
        "PRIVATE-DIAGNOSIS-SENTINEL.txt",
        io.BytesIO(blob),
    )
    service = WorkforcePrivacyService(store)
    attempts = []

    async def blocked(*args, **kwargs):
        attempts.append(True)
        raise AssertionError("External model requests forbidden in workforce privacy tests")

    monkeypatch.setattr(ModelProvider, "request", blocked)
    c = SimpleNamespace(
        store=store,
        hr=hr,
        auth=auth,
        records=records,
        materials=materials,
        service=service,
        unit=unit,
        proof=uploaded["record"],
        material=uploaded["material"],
        blob=blob,
        other=other,
        other_token=other_token,
        **people,
    )
    yield c
    assert attempts == []


def prepare(c, release_days=3):
    person = c.service.register_employee(
        c.hr, cmd(employee_code="E-001", display_name="明确登记员工", unit_id=c.unit["id"])
    )
    binding = c.service.propose_binding(
        c.hr,
        person["employee_id"],
        cmd(
            person["version"],
            account_id=c.employee.user_id,
            start_date="2026-01-01",
            end_date="2027-12-31",
            timezone="Asia/Shanghai",
        ),
    )
    c.service.confirm_binding(c.employee, binding["binding_id"], cmd(binding["version"]))
    now = datetime.now(UTC)
    grant = c.service.create_grant(
        c.employee,
        cmd(
            employee_id=person["employee_id"],
            binding_id=binding["binding_id"],
            record_id=c.proof["id"],
            material_id=c.material["id"],
            source_version=c.proof["version"],
            material_version=c.material["version"],
            purpose="workforce.evidence.verify",
            rule_version="manual-r1",
            verifier_user_id=c.checker.user_id,
            starts_at=(now - timedelta(minutes=1)).isoformat(),
            expires_at=(now + timedelta(days=2)).isoformat(),
        ),
    )
    c.service.download(c.checker, grant["grant_id"])
    receipt = c.service.verify(
        c.checker, grant["grant_id"], cmd(grant["version"], result="checked", rule_version="manual-r1")
    )
    summary = c.service.publish_summary(
        c.employee,
        cmd(
            employee_id=person["employee_id"],
            binding_id=binding["binding_id"],
            grant_id=grant["grant_id"],
            receipt_id=receipt["receipt_id"],
            start_at="2026-11-13T09:00:00+08:00",
            end_at="2026-11-13T13:00:00+08:00",
            timezone="Asia/Shanghai",
            unit="days",
            quantity="0.5",
            rule_version="manual-r1",
            approver_user_ids=[c.manager.user_id],
            availability_user_ids=[c.planner.user_id],
            release_expires_at=(now + timedelta(days=release_days)).isoformat(),
        ),
    )
    return person, binding, grant, receipt, summary


def test_real_private_evidence_safe_approval_and_minimal_busy_closed_loop(workforce_case):
    from hive.enterprise.workforce_api import install_workforce_routes

    c = workforce_case
    person, _binding, grant, receipt, summary = prepare(c)
    for user in (c.hr, c.checker, c.manager, c.planner, c.other):
        with pytest.raises((AccessError, NotFoundError)):
            c.records.get(user, c.proof["id"])
        with pytest.raises((AccessError, NotFoundError)):
            c.materials.download(user, c.material["id"])
    payload, digest = c.service.download(c.checker, grant["grant_id"])
    assert payload == c.blob and digest == hashlib.sha256(c.blob).hexdigest()
    safe = c.records.get(c.manager, summary["summary_id"])
    assert safe["scope"] == "private" and safe["values"] == summary["values"]
    assert "PRIVATE-" not in str(safe) and c.material["sha256"] not in str(safe)
    definition = ProcessService(c.store, None).create_definition(
        c.hr,
        {
            "name": "真实主管审批摘要",
            "object_key": "workforce_leave_summary",
            "nodes": [
                {"id": "review", "type": "approval", "assignee_ids": [c.manager.user_id], "next": "end"},
                {"id": "end", "type": "end"},
            ],
        },
    )
    submitted = c.service.submit(
        c.employee, summary["summary_id"], cmd(summary["version"], definition_id=definition["id"])
    )
    approved = c.service.act(
        c.manager,
        summary["summary_id"],
        cmd(
            submitted["version"],
            process_version=submitted["process_version"],
            action="approve",
            comment="本人核对完整白名单业务输入",
        ),
    )
    assert approved["approval_status"] == "completed"
    busy = c.service.availability(
        c.planner, person["employee_id"], "2026-11-13T00:00:00Z", "2026-11-14T00:00:00Z"
    )
    assert len(busy["intervals"]) == 1 and busy["intervals"][0]["state"] == "busy"
    assert set(busy["intervals"][0]) == {"start_at", "end_at", "state", "version"}
    with c.store._transaction() as db:
        actor = c.service._admit(db, c.planner)
        assert (
            c.service.availability_guard(
                db, actor, c.employee.user_id, "2026-11-13T00:00:00Z", "2026-11-14T00:00:00Z"
            )
            == busy
        )
    assert "PRIVATE-" not in str(busy) and c.material["id"] not in str(busy)
    app = FastAPI()

    def principal(authorization: str = Header()):
        return c.auth.authenticate(authorization.removeprefix("Bearer "))

    install_workforce_routes(app, c.store, None, principal)
    with TestClient(app, headers={"Authorization": "Bearer " + c.checker_token}) as client:
        downloaded = client.get(
            "/api/enterprise/workforce/evidence-grants/" + grant["grant_id"] + "/download"
        )
        assert downloaded.status_code == 200 and downloaded.content == c.blob
    c.service.revoke_grant(c.employee, grant["grant_id"], cmd(grant["version"]))
    assert c.service.summary(c.manager, summary["summary_id"])["current_verification"] == "unknown"
    assert c.service.summary(c.manager, summary["summary_id"])["approval_status"] == "completed"
    assert (
        c.service.availability(
            c.planner, person["employee_id"], "2026-11-13T00:00:00Z", "2026-11-14T00:00:00Z"
        )["intervals"][0]["state"]
        == "unknown"
    )
    with c.store._read_snapshot() as db:
        stored = db.execute(
            "SELECT data FROM enterprise_workforce_verification_receipts WHERE id=?", (receipt["receipt_id"],)
        ).fetchone()
        assert stored and '"result":"checked"' in stored["data"]


def definition(c):
    return ProcessService(c.store, None).create_definition(
        c.hr,
        {
            "name": "仅真实主管人工审批",
            "object_key": "workforce_leave_summary",
            "nodes": [
                {"id": "review", "type": "approval", "assignee_ids": [c.manager.user_id], "next": "end"},
                {"id": "end", "type": "end"},
            ],
        },
    )


def started(c, summary):
    return c.service.submit(
        c.employee, summary["summary_id"], cmd(summary["version"], definition_id=definition(c)["id"])
    )


def durable_state(c):
    tables = (
        "documents",
        "events",
        "enterprise_workforce_summary_registry",
        "enterprise_workforce_commands",
        "enterprise_workforce_audits",
    )
    with c.store._read_snapshot() as db:
        return {
            table: [
                dict(row)
                for row in db.execute(
                    "SELECT * FROM " + table + " ORDER BY " + ("kind,id" if table == "documents" else "id")
                )
            ]
            for table in tables
        }


def test_store_http_and_original_process_cannot_forge_copy_or_rewrite(workforce_case):
    from hive.enterprise.records import RECORDS

    c = workforce_case
    _, _, grant, _, summary = prepare(c)
    identifier = summary["summary_id"]
    real = c.store.get(RECORDS, identifier, c.employee)
    fields = {
        key: value
        for key, value in real.items()
        if key
        not in {
            "id",
            "kind",
            "tenant_id",
            "owner_id",
            "scope",
            "task_id",
            "version",
            "created_at",
            "updated_at",
        }
    }
    for actor in (c.employee, c.hr):
        for change in (
            {"status": "approved"},
            {"scope": "team"},
            {"object_key": "private_evidence"},
            {"workforce_privacy_origin": {}},
            {"values": {"verified": True}},
        ):
            with pytest.raises(AccessError):
                c.store.update(RECORDS, identifier, actor, change)
        with pytest.raises(AccessError):
            c.store.create(RECORDS, fields, actor, scope="private")
        with pytest.raises(AccessError):
            c.store.delete(RECORDS, identifier, actor)
        with pytest.raises(AccessError):
            c.store.create(
                "enterprise_workforce_verification_receipts", {"result": "checked", "verified": True}, actor
            )
    with pytest.raises(AccessError):
        c.records.create(
            c.employee,
            {
                "object_key": "workforce_leave_summary",
                "title": "伪造摘要",
                "scope": "private",
                "values": summary["values"],
            },
        )
    with pytest.raises(AccessError):
        c.records.edit(c.employee, identifier, {"version": real["version"], "values": summary["values"]})
    with pytest.raises(AccessError):
        c.materials.upload(
            c.employee,
            identifier,
            real["version"],
            uuid4().hex,
            "unsafe.txt",
            io.BytesIO(b"hidden new original"),
        )
    native = ProcessService(c.store, None)
    d = definition(c)
    before = durable_state(c)
    with pytest.raises(AccessError):
        native.start(
            c.employee, {"record_id": identifier, "definition_id": d["id"], "idempotency_key": uuid4().hex}
        )
    assert durable_state(c) == before
    submit = c.service.submit(c.employee, identifier, cmd(1, definition_id=d["id"]))
    before = durable_state(c)
    with pytest.raises(AccessError):
        native.act(
            c.manager,
            submit["process_id"],
            {
                "version": submit["process_version"],
                "action": "approve",
                "comment": "普通流程入口不能绕封闭服务",
            },
        )
    with pytest.raises(AccessError):
        c.service.act(
            c.manager,
            identifier,
            cmd(
                submit["version"],
                process_version=submit["process_version"],
                action="transfer",
                comment="不能转回申请人代批",
                target_user_id=c.employee.user_id,
            ),
        )
    assert durable_state(c) == before
    for actor in (c.checker, c.planner, c.hr, c.other):
        with pytest.raises((AccessError, NotFoundError)):
            c.records.get(actor, identifier)
        assert "PRIVATE-" not in c.records.export_csv(actor, "workforce_leave_summary")
        events = str(c.store.events(actor))
        assert c.proof["id"] not in events and c.material["sha256"] not in events
    with pytest.raises((AccessError, NotFoundError)):
        c.service.download(c.manager, grant["grant_id"])
    with pytest.raises((AccessError, NotFoundError)):
        c.service.download(c.checker, grant["grant_id"], "planning.busy")


def test_real_cas_idempotent_original_receipt_and_atomic_rollback(workforce_case, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from contextlib import contextmanager

    from hive.enterprise.records import RecordService
    from hive.store import ConflictError

    c = workforce_case
    _, _, _, _, summary = prepare(c)
    d = definition(c)
    body = cmd(1, definition_id=d["id"])
    original_transaction = c.store._transaction

    @contextmanager
    def response_lost_after_commit():
        with original_transaction() as connection:
            yield connection
        raise ConnectionError("controlled response loss after a real SQL commit")

    with monkeypatch.context() as fault:
        fault.setattr(c.store, "_transaction", response_lost_after_commit)
        with pytest.raises(ConnectionError):
            c.service.submit(c.employee, summary["summary_id"], body)
    submitted = c.service.submit(c.employee, summary["summary_id"], body)
    with c.store._read_snapshot() as db:
        assert (
            db.execute("SELECT COUNT(*) AS n FROM documents WHERE kind='enterprise_processes'").fetchone()[
                "n"
            ]
            == 1
        )
    before = durable_state(c)
    original_revision = RecordService._revision

    def fail_after_record_write(self, connection, principal, record, action):
        if action == "approved":
            raise RuntimeError("controlled fault before original approval transaction commit")
        return original_revision(self, connection, principal, record, action)

    approve = cmd(
        submitted["version"],
        process_version=submitted["process_version"],
        action="approve",
        comment="PRIVATE-ACTION-COMMENT-SENTINEL",
    )
    with monkeypatch.context() as fault:
        fault.setattr(RecordService, "_revision", fail_after_record_write)
        with pytest.raises(RuntimeError):
            c.service.act(c.manager, summary["summary_id"], approve)
    assert durable_state(c) == before  # No half-approved record/process, command or early event.
    with ThreadPoolExecutor(2) as pool:
        results = list(pool.map(lambda _: c.service.act(c.manager, summary["summary_id"], approve), range(2)))
    assert results[0] == results[1] and results[0]["approval_status"] == "completed"
    assert (
        c.service.submit(c.employee, summary["summary_id"], body) == submitted
    )  # Exact old receipt after later approval.
    with pytest.raises(ConflictError):
        c.service.act(c.manager, summary["summary_id"], {**approve, "comment": "同键改正文"})
    with pytest.raises(ConflictError):
        c.service.act(
            c.manager,
            summary["summary_id"],
            cmd(
                submitted["version"],
                process_version=submitted["process_version"],
                action="reject",
                comment="过期版本",
            ),
        )
    native = ProcessService(c.store, None).get(c.manager, submitted["process_id"])
    assert "PRIVATE-ACTION-COMMENT-SENTINEL" not in str(native)
    with c.store._read_snapshot() as db:
        assert (
            db.execute(
                "SELECT request_json FROM enterprise_workforce_commands WHERE action='summary.act' AND target_id=?",
                (summary["summary_id"],),
            )
            .fetchone()["request_json"]
            .find("PRIVATE-ACTION-COMMENT-SENTINEL")
            >= 0
        )
    assert len([h for h in native["history"] if h["action"] == "approve"]) == 1
    assert (
        next(h for h in native["history"] if h["action"] == "approve")["execution_origin"]["actor_id"]
        == c.manager.user_id
    )


def test_epoch_changes_and_damaged_actual_blob_keep_history_unknown(workforce_case):
    c = workforce_case
    person, _, grant, receipt, summary = prepare(c)
    submitted = started(c, summary)
    approved = c.service.act(
        c.manager,
        summary["summary_id"],
        cmd(
            submitted["version"],
            process_version=submitted["process_version"],
            action="approve",
            comment="真实人工批准",
        ),
    )
    path = c.materials._path(c.materials.verify(c.employee, c.material["id"]))
    path.write_bytes(b"controlled corrupted synthetic fixture")
    assert c.service.summary(c.manager, summary["summary_id"])["current_verification"] == "unknown"
    assert c.service.summary(c.manager, summary["summary_id"])["approval_status"] == "completed"
    assert c.service.receipts(c.employee, grant["grant_id"])["items"][0] == receipt
    with pytest.raises(AccessError):
        c.service.download(c.checker, grant["grant_id"])
    assert (
        c.service.availability(
            c.planner, person["employee_id"], "2026-11-13T00:00:00Z", "2026-11-14T00:00:00Z"
        )["intervals"][0]["state"]
        == "unknown"
    )
    c.auth.set_member_status(
        c.hr, c.checker.user_id, {"version": 0, "enabled": False, "reason": "核验人实际停用"}
    )
    c.auth.set_member_status(
        c.hr, c.checker.user_id, {"version": 1, "enabled": True, "reason": "核验人重新启用"}
    )
    current = c.store.principal(c.checker.user_id)
    with pytest.raises((AccessError, NotFoundError)):
        c.service.download(current, grant["grant_id"])
    assert c.service.summary(c.manager, summary["summary_id"])["current_verification"] == "unknown"
    assert (
        c.service.summary(c.manager, summary["summary_id"])["approval_status"] == approved["approval_status"]
    )
    assert c.service.receipts(c.employee, grant["grant_id"])["items"] == [receipt]


def test_summary_release_expiry_and_new_review_do_not_reuse_stale_claim(workforce_case, monkeypatch):
    from hive.enterprise import workforce_privacy as service_module
    from hive.enterprise import workforce_protection as protection
    from hive.store import ConflictError

    c = workforce_case
    _, _, grant, receipt, summary = prepare(c)
    # Append an explicit second manual conclusion. Old receipt is immutable but no longer current.
    c.service.verify(
        c.checker, grant["grant_id"], cmd(grant["version"], result="insufficient", rule_version="manual-r1")
    )
    assert c.service.summary(c.manager, summary["summary_id"])["current_verification"] == "unknown"
    with pytest.raises(ConflictError):
        started(c, summary)
    assert c.service.receipts(c.employee, grant["grant_id"])["items"][0] == receipt
    # Restore by an actual new human review, not editing the first receipt.
    c.service.verify(
        c.checker, grant["grant_id"], cmd(grant["version"], result="checked", rule_version="manual-r1")
    )
    with c.store._read_snapshot() as db:
        reg = db.execute(
            "SELECT expires_at FROM enterprise_workforce_summary_registry WHERE id=?",
            (summary["summary_id"],),
        ).fetchone()

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            result = datetime.fromisoformat(reg["expires_at"]) + timedelta(seconds=1)
            return result.astimezone(tz) if tz else result.replace(tzinfo=None)

    monkeypatch.setattr(protection, "datetime", Clock)
    monkeypatch.setattr(service_module, "datetime", Clock)
    with pytest.raises(AccessError):
        c.records.get(c.manager, summary["summary_id"])
    assert c.service.summary(c.employee, summary["summary_id"])["current_verification"] == "unknown"
    with pytest.raises((AccessError, ConflictError)):
        started(c, summary)


@pytest.mark.asyncio
async def test_seal_cannot_cross_thread_task_entity_or_survive_finally(workforce_case):
    import asyncio
    from contextvars import copy_context

    from hive.enterprise import workforce_protection as protection

    c = workforce_case
    _, _, _, _, summary = prepare(c)
    with c.store._transaction() as db:
        user = c.service._admit(db, c.employee, write=True)
        assert not protection.sealed(c.store, db, user, summary["summary_id"], {"summary"})
        with protection.summary_scope(c.store, db, user, summary["summary_id"], "summary"):
            assert protection.sealed(c.store, db, user, summary["summary_id"], {"summary"})
            assert not protection.sealed(c.store, db, user, "another-entity", {"summary"})
            context = copy_context()
            result = await asyncio.to_thread(
                context.run, lambda: protection.sealed(c.store, db, user, summary["summary_id"], {"summary"})
            )
            assert result is False

            async def child():
                return protection.sealed(c.store, db, user, summary["summary_id"], {"summary"})

            assert await asyncio.create_task(child()) is False
        assert not protection.sealed(c.store, db, user, summary["summary_id"], {"summary"})


def test_only_hr_can_register_and_binding_confirmation_is_actual_account(workforce_case):
    c = workforce_case
    for actor in (c.employee, c.checker, c.manager, c.planner):
        with pytest.raises(AccessError):
            c.service.register_employee(
                actor, cmd(employee_code="NO-HR", display_name="不能姓名认领", unit_id=c.unit["id"])
            )
    person = c.service.register_employee(
        c.hr, cmd(employee_code="NO-ACCOUNT", display_name="可无账号登记", unit_id=c.unit["id"])
    )
    assert person["binding_id"] is None
    pending = c.service.propose_binding(
        c.hr,
        person["employee_id"],
        cmd(
            person["version"],
            account_id=c.employee.user_id,
            start_date="2026-01-01",
            end_date="2027-12-31",
            timezone="Asia/Shanghai",
        ),
    )
    for actor in (c.hr, c.checker, c.manager, c.other):
        with pytest.raises((AccessError, NotFoundError)):
            c.service.confirm_binding(actor, pending["binding_id"], cmd(pending["version"]))
    confirmed = c.service.confirm_binding(c.employee, pending["binding_id"], cmd(pending["version"]))
    assert confirmed["state"] == "confirmed"
    assert c.service.employee(c.hr, person["employee_id"])["employee_id"] == person["employee_id"]
    assert c.service.employee(c.employee, person["employee_id"])["binding_id"] == pending["binding_id"]
    with pytest.raises(NotFoundError):
        c.service.employee(c.other, person["employee_id"])


def test_normal_data_field_is_not_misread_as_raw_sql_and_no_hidden_busy_counts(workforce_case):
    c = workforce_case
    record = c.store.create(
        "ordinary_notes", {"data": "ordinary non-JSON data", "title": "not a protected source"}, c.employee
    )
    assert c.store.get("ordinary_notes", record["id"], c.employee)["data"] == "ordinary non-JSON data"
    person, _, _, _, _ = prepare(c)
    for actor in (c.checker, c.hr, c.other):
        actual = c.service.availability(
            actor, person["employee_id"], "2026-11-13T00:00:00Z", "2026-11-14T00:00:00Z"
        )
        missing = c.service.availability(
            actor, "unseen-or-missing-employee", "2026-11-13T00:00:00Z", "2026-11-14T00:00:00Z"
        )
        assert (
            actual == missing == {"intervals": [], "uncovered_state": "unknown", "purpose": "planning.busy"}
        )


def test_summary_release_expiry_independently_closes_read_and_approval(workforce_case, monkeypatch):
    from hive.enterprise import workforce_privacy as service_module
    from hive.enterprise import workforce_protection as protection
    from hive.store import ConflictError

    c = workforce_case
    _, _, grant, _, summary = prepare(c, release_days=0.02)
    with c.store._read_snapshot() as db:
        expires = db.execute(
            "SELECT expires_at FROM enterprise_workforce_summary_registry WHERE id=?",
            (summary["summary_id"],),
        ).fetchone()["expires_at"]

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            value = datetime.fromisoformat(expires) + timedelta(seconds=1)
            return value.astimezone(tz) if tz else value.replace(tzinfo=None)

    monkeypatch.setattr(protection, "datetime", Clock)
    monkeypatch.setattr(service_module, "datetime", Clock)
    # Raw evidence grant is still within its independent 2-day window.
    assert c.service.download(c.checker, grant["grant_id"])[0] == c.blob
    with pytest.raises(AccessError):
        c.records.get(c.manager, summary["summary_id"])
    assert c.service.summary(c.employee, summary["summary_id"])["current_verification"] == "unknown"
    with pytest.raises((AccessError, ConflictError)):
        started(c, summary)


def test_actual_generic_http_never_turns_summary_permission_into_proof_permission(workforce_case):
    from hive.api import create_app

    c = workforce_case
    _, _, grant, _, summary = prepare(c)
    app = create_app(c.store.data_dir, run_workers=False, database_url=getattr(c.store, "database_url", None))
    with TestClient(app, headers={"Authorization": "Bearer " + c.manager_token}) as client:
        assert client.get("/api/enterprise/records/" + summary["summary_id"]).status_code == 200
        assert client.get("/api/enterprise/records/" + c.proof["id"]).status_code == 403
        assert client.get("/api/enterprise/records/" + c.proof["id"] + "/materials").status_code == 403
        assert client.get("/api/enterprise/materials/" + c.material["id"] + "/download").status_code == 403
        assert (
            client.get(
                "/api/enterprise/workforce/evidence-grants/" + grant["grant_id"] + "/download"
            ).status_code
            == 404
        )
        fake = client.post(
            "/api/enterprise/records",
            json={
                "object_key": "workforce_leave_summary",
                "title": "不能HTTP伪造",
                "scope": "private",
                "values": summary["values"],
            },
        )
        assert fake.status_code in {403, 422}
        response = client.patch(
            "/api/enterprise/records/" + summary["summary_id"],
            json={"version": 1, "values": summary["values"]},
        )
        assert response.status_code == 403
