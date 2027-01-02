"""Project cleanup tests use disposable SQLite and local encrypted fixtures only."""

import json
import uuid
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import pytest
from test_security_domain import activate_run, body, project, run
from test_security_domain import domain as _domain

from hive.auth import SecretVault
from hive.security_workbench.maintenance import CONFIRMATION, PLANS, SecurityMaintenance
from hive.security_workbench.repository import stable
from hive.store import AccessError, ConflictError, NotFoundError, utc_now

domain = _domain
PASSWORD = "correct horse battery"


def request(plan, **changes):
    return {"password": PASSWORD, "confirmation": CONFIRMATION,
            **{key: plan[key] for key in ("project_version", "preview_nonce", "snapshot_digest")}, **changes}


def seed(domain, kind, fields, *, task_id=None, owner=None, scope="private", identifier=None):
    """Create a historical fixture, including malformed legacy rows, in tmp_path."""
    service, actor, *_ = domain
    identifier, stamp = identifier or uuid.uuid4().hex, utc_now()
    with service.store._transaction() as c:
        c.execute("INSERT INTO documents(kind,id,tenant_id,owner_id,scope,task_id,data,version,created_at,updated_at) "
                  "VALUES(?,?,?,?,?,?,?,?,?,?)",
                  (kind, identifier, actor.tenant_id, owner or actor.user_id, scope, task_id,
                   json.dumps(fields), 1, stamp, stamp))
    return identifier


def settle(domain, snapshot, status="completed", task_status="completed"):
    service, actor, *_ = domain
    with service.repo.transaction() as c:
        current = service.get_run(actor, snapshot["id"], c=c)
        task = service.store._get(c, "tasks", current["task_id"], actor)
        service.store._update(c, task, actor, {"status": task_status, "lease_until": 0})
        service.store._update(c, current, actor, {"status": status, "lease_until": 0})


def raw_documents(service):
    with service.store._connect() as c:
        return [dict(row) for row in c.execute("SELECT * FROM documents ORDER BY kind,id")]


def test_preview_is_durable_exact_and_safe_and_keyed_replay(domain):
    service, actor, *_ = domain
    selected = project(domain)
    created, _ = run(domain, selected["id"])
    seed(domain, "artifacts", {"content": "customer-sensitive-content"}, task_id=created["task_id"])
    maintenance = SecurityMaintenance(service)
    plan = maintenance.preview(actor, selected["id"], "preview")
    assert plan == SecurityMaintenance(service).preview(actor, selected["id"], "preview")
    assert plan["feature"] == "项目安全数据清理" and plan["blocked"]
    assert plan["blockers"] == {"active_runs": 1, "active_tasks": 1}
    assert plan["counts"]["artifacts"] == 1
    assert not plan["secure_erasure"] and plan["retained"]["all_files_retained"]
    assert "customer-sensitive-content" not in json.dumps(plan)
    stored = next(row for row in raw_documents(service) if row["kind"] == PLANS)
    assert "customer-sensitive-content" not in stored["data"]
    assert plan["preview_nonce"] not in stored["data"]


def test_cleanup_removes_only_selected_records_tree_artifacts_and_indices_preserves_audit_files(domain):
    service, actor, grant, _ = domain
    selected = project(domain)
    other = service.create_project(actor, body(grant, name="Other"), "other")
    created, asset = run(domain, selected["id"])
    activate_run(domain, created)
    proof = service.record_evidence(actor, selected["id"], {
        "run_id": created["id"], "asset_id": asset["id"], "check_id": "http.configuration",
        "evidence_type": "http_exchange", "content": "immutable-private-original",
    }, "proof")
    child = seed(domain, "tasks", {"status": "completed", "parent_id": created["task_id"],
                                   "root_id": created["task_id"]})
    artifact = seed(domain, "artifacts", {"content": "derived"}, task_id=child)
    memory = seed(domain, "memories", {"source_task_ids": [created["task_id"], child]})
    operation = seed(domain, "operations", {"status": "completed", "name": "provider.request"}, task_id=child)
    ordinary = seed(domain, "notes", {"project_id": selected["id"], "security_project_id": selected["id"]})
    source = seed(domain, "knowledge_sources", {"status": "ready"}, task_id=child)
    with service.store._transaction() as c:
        c.execute("INSERT INTO memory_terms VALUES(?,?,?)", (actor.tenant_id, memory, "test"))
        c.execute("INSERT INTO knowledge_chunks VALUES(?,?,?,?,?,?,?,?)",
                  ("chunk", actor.tenant_id, source, 0, "derived", None, "label", "digest"))
        c.execute("INSERT INTO knowledge_terms VALUES(?,?,?)", (actor.tenant_id, "derived", "chunk"))
    settle(domain, created)
    external = service.data_dir / "external-user-file.txt"
    external.write_text("must remain", encoding="utf-8")
    files_before = {str(path): path.read_bytes() for path in service.data_dir.rglob("*.sealed")}
    with service.store._connect() as c:
        audits_before = c.execute("SELECT COUNT(*) FROM events").fetchone()[0]
        users_before = c.execute("SELECT COUNT(*) FROM users").fetchone()[0]
        sessions_before = c.execute("SELECT COUNT(*) FROM sessions").fetchone()[0]
    maintenance = SecurityMaintenance(service)
    plan = maintenance.preview(actor, selected["id"])
    assert not plan["blocked"]
    assert plan["retained"]["encrypted_original_bytes"] == sum(map(len, files_before.values()))
    result = maintenance.reset(actor, selected["id"], request(plan), "cleanup")
    assert result["deleted_documents"] == plan["total_documents"] and result["status"] == "completed"
    assert result["deleted_counts"] == plan["counts"]
    docs = raw_documents(service)
    deleted = {selected["id"], created["id"], created["task_id"], asset["id"], proof["id"], child, artifact, memory, source}
    assert not any(row["id"] in deleted for row in docs)
    assert {other["id"], grant["id"], operation, ordinary} <= {row["id"] for row in docs}
    assert any(row["kind"] == "security_commands" for row in docs)
    assert any(row["kind"] == PLANS for row in docs)
    assert external.read_text(encoding="utf-8") == "must remain"
    assert {str(path): path.read_bytes() for path in service.data_dir.rglob("*.sealed")} == files_before
    assert service.archive.read(actor, proof["sha256"]) == b"immutable-private-original"
    with service.store._connect() as c:
        assert c.execute("SELECT COUNT(*) FROM events").fetchone()[0] > audits_before
        assert c.execute("SELECT COUNT(*) FROM users").fetchone()[0] == users_before
        assert c.execute("SELECT COUNT(*) FROM sessions").fetchone()[0] == sessions_before
        assert c.execute("SELECT COUNT(*) FROM memory_terms").fetchone()[0] == 0
        assert c.execute("SELECT COUNT(*) FROM knowledge_chunks").fetchone()[0] == 0
        assert c.execute("SELECT COUNT(*) FROM knowledge_terms").fetchone()[0] == 0


@pytest.mark.parametrize("patch", [{"password": ""}, {"password": "wrong-secret-password"},
                                  {"password": None}, {"password": 123}])
def test_password_reauthentication_required_without_creating_session_or_persisting_password(domain, patch):
    service, actor, *_ = domain
    selected = project(domain)
    maintenance = SecurityMaintenance(service)
    plan = maintenance.preview(actor, selected["id"])
    before = raw_documents(service)
    with service.store._connect() as c:
        sessions = c.execute("SELECT COUNT(*) FROM sessions").fetchone()[0]
    with pytest.raises(AccessError) as error:
        maintenance.reset(actor, selected["id"], request(plan, **patch), "bad-password")
    assert "wrong-secret-password" not in str(error.value)
    assert raw_documents(service) == before
    with service.store._connect() as c:
        assert c.execute("SELECT COUNT(*) FROM sessions").fetchone()[0] == sessions


@pytest.mark.parametrize("change", ["missing_password", "unknown_field", "wrong_confirmation", "bool_version"])
def test_reset_strict_fields_and_explicit_chinese_confirmation(domain, change):
    service, actor, *_ = domain
    selected = project(domain)
    maintenance = SecurityMaintenance(service)
    data = request(maintenance.preview(actor, selected["id"]))
    if change == "missing_password":
        del data["password"]
    elif change == "unknown_field":
        data["all_projects"] = True
    elif change == "wrong_confirmation":
        data["confirmation"] = "确认"
    else:
        data["project_version"] = True
    with pytest.raises(ValueError):
        maintenance.reset(actor, selected["id"], data, "bad")
    assert service.project(actor, selected["id"])


def test_stale_resource_or_project_preview_nonce_and_expiry_reject_without_deletion(domain, monkeypatch):
    service, actor, grant, *_ = domain
    selected = project(domain)
    maintenance = SecurityMaintenance(service)
    stale = maintenance.preview(actor, selected["id"])
    service.add_asset(actor, selected["id"], {"url": "https://example.com/app"}, "asset")
    with pytest.raises(ConflictError, match="数据已变化"):
        maintenance.reset(actor, selected["id"], request(stale), "changed")
    version_stale = maintenance.preview(actor, selected["id"])
    service.update_project(actor, selected["id"], {"version": selected["version"], "name": "Updated"}, "update")
    with pytest.raises(ConflictError, match="版本已变化"):
        maintenance.reset(actor, selected["id"], request(version_stale), "version")
    fresh = maintenance.preview(actor, selected["id"])
    other = service.create_project(actor, body(grant, name="Other"), "other")
    with pytest.raises(ConflictError):
        maintenance.reset(actor, other["id"], request(fresh), "other")
    with pytest.raises(ConflictError):
        maintenance.reset(actor, selected["id"], request(fresh, preview_nonce="0" * 64), "unknown")
    monkeypatch.setattr("hive.security_workbench.maintenance.time.time", lambda: fresh["expires_at"])
    with pytest.raises(ConflictError, match="失效"):
        maintenance.reset(actor, selected["id"], request(fresh), "expired")
    assert service.project(actor, selected["id"])


def test_owner_tenant_and_current_identity_are_required_for_preview_and_reset(domain):
    service, actor, _, auth = domain
    selected = project(domain)
    maintenance = SecurityMaintenance(service)
    plan = maintenance.preview(actor, selected["id"])
    other, _ = auth.register("same-tenant@example.com", PASSWORD, "Other", invite_token=auth.invite(actor))
    outsider, _ = auth.register("outsider@example.com", PASSWORD, "Outside")
    for user in (other, outsider):
        with pytest.raises((AccessError, NotFoundError)):
            maintenance.preview(user, selected["id"])
        with pytest.raises((AccessError, NotFoundError)):
            maintenance.reset(user, selected["id"], request(plan), "cleanup")
    # A fresh in-process Principal cannot bypass current membership status.
    with service.store._transaction() as c:
        c.execute("DELETE FROM sessions WHERE user_id=?", (actor.user_id,))
        c.execute("DELETE FROM users WHERE id=?", (actor.user_id,))
    with pytest.raises(AccessError):
        maintenance.reset(actor, selected["id"], request(plan), "disabled")


@pytest.mark.parametrize("kind,status,expected", [
    ("coding_jobs", "queued", "active_jobs"), ("coding_jobs", "running", "active_jobs"),
    ("coding_jobs", "prepared", "active_jobs"), ("coding_jobs", "unknown", "active_jobs"),
    ("operations", "started", "unsettled_operations"), ("operations", "unknown", "unsettled_operations"),
    ("operations", "prepared", "unsettled_operations"), ("operations", None, "unsettled_operations"),
    ("operations", "unrecognized", "unsettled_operations"),
])
def test_native_task_bound_jobs_and_uncertain_operations_block_cleanup(domain, kind, status, expected):
    service, actor, *_ = domain
    selected = project(domain)
    created, _ = run(domain, selected["id"])
    seed(domain, kind, {"status": status}, task_id=created["task_id"])
    settle(domain, created)
    maintenance = SecurityMaintenance(service)
    plan = maintenance.preview(actor, selected["id"])
    assert plan["blocked"] and plan["blockers"][expected] == 1
    before = raw_documents(service)
    with pytest.raises(ConflictError, match="活动任务"):
        maintenance.reset(actor, selected["id"], request(plan), "blocked")
    assert raw_documents(service) == before


@pytest.mark.parametrize("variant", ["team", "foreign_owner", "mixed_sources", "foreign_child", "malformed_sources"])
def test_shared_or_ambiguous_native_bindings_fail_closed(domain, variant):
    service, actor, *_ = domain
    selected = project(domain)
    created, _ = run(domain, selected["id"])
    settle(domain, created)
    if variant == "team":
        seed(domain, "artifacts", {}, task_id=created["task_id"], scope="team")
    elif variant == "foreign_owner":
        seed(domain, "artifacts", {}, task_id=created["task_id"], owner="other")
    elif variant == "mixed_sources":
        seed(domain, "memories", {"source_task_ids": [created["task_id"], "ordinary-task"]})
    elif variant == "malformed_sources":
        seed(domain, "memories", {"source_task_ids": "ordinary-task"}, task_id=created["task_id"])
    else:
        seed(domain, "tasks", {"status": "completed", "parent_id": created["task_id"],
                               "root_id": "foreign-root"})
    maintenance = SecurityMaintenance(service)
    plan = maintenance.preview(actor, selected["id"])
    assert plan["blocked"]
    with pytest.raises(ConflictError):
        maintenance.reset(actor, selected["id"], request(plan), "cleanup")
    assert service.project(actor, selected["id"])


def test_exact_replay_survives_project_missing_new_service_and_nonce_expiry(domain, monkeypatch):
    service, actor, *_ = domain
    selected = project(domain)
    maintenance = SecurityMaintenance(service)
    plan = maintenance.preview(actor, selected["id"])
    data = request(plan)
    receipt = maintenance.reset(actor, selected["id"], data, "cleanup")
    with pytest.raises(NotFoundError):
        service.project(actor, selected["id"])
    monkeypatch.setattr("hive.security_workbench.maintenance.time.time", lambda: plan["expires_at"] + 1)
    assert SecurityMaintenance(service).reset(actor, selected["id"], data, "cleanup") == receipt
    with pytest.raises(ConflictError, match="不同的内容"):
        maintenance.reset(actor, selected["id"], request(plan, snapshot_digest="0" * 64), "cleanup")
    persisted = json.dumps(raw_documents(service))
    assert PASSWORD not in persisted and "password_hash" not in persisted


def test_concurrent_cleanup_has_one_durable_outcome_and_exact_replays(domain):
    service, actor, *_ = domain
    selected = project(domain)
    maintenance = SecurityMaintenance(service)
    first, second = maintenance.preview(actor, selected["id"]), maintenance.preview(actor, selected["id"])

    def cleanup(args):
        plan, key = args
        try:
            return maintenance.reset(actor, selected["id"], request(plan), key)
        except NotFoundError:
            return None

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(cleanup, [(first, "first"), (second, "second")]))
    assert len([result for result in results if result]) == 1
    winner = 0 if results[0] else 1
    winning_plan, winning_key = (first, "first") if winner == 0 else (second, "second")
    with ThreadPoolExecutor(max_workers=2) as pool:
        assert list(pool.map(cleanup, [(winning_plan, winning_key)] * 2)) == [results[winner]] * 2
    with service.store._connect() as c:
        assert c.execute("SELECT COUNT(*) FROM events WHERE event_type='security.maintenance.completed'").fetchone()[0] == 1


def test_cleanup_failure_rolls_back_all_documents_and_plan(domain, monkeypatch):
    service, actor, *_ = domain
    selected = project(domain)
    service.add_asset(actor, selected["id"], {"url": "https://example.com/app"}, "asset")
    maintenance = SecurityMaintenance(service)
    plan = maintenance.preview(actor, selected["id"])
    before = raw_documents(service)

    def fail(*args, **kwargs):
        raise RuntimeError("fixture write failure")

    monkeypatch.setattr(service.repo, "complete", fail)
    with pytest.raises(RuntimeError, match="fixture write failure"):
        maintenance.reset(actor, selected["id"], request(plan), "cleanup")
    assert raw_documents(service) == before


def test_stopped_run_paused_root_can_be_cleaned_but_live_child_cannot(domain):
    service, actor, *_ = domain
    selected = project(domain)
    created, _ = run(domain, selected["id"])
    settle(domain, created, status="stopped", task_status="paused")
    maintenance = SecurityMaintenance(service)
    assert not maintenance.preview(actor, selected["id"])["blocked"]
    seed(domain, "tasks", {"status": "running", "parent_id": created["task_id"], "root_id": created["task_id"]})
    assert maintenance.preview(actor, selected["id"])["blockers"] == {"active_tasks": 1}


def test_new_retained_audit_after_preview_invalidates_the_plan(domain):
    service, actor, *_ = domain
    selected = project(domain)
    created, _ = run(domain, selected["id"])
    settle(domain, created)
    maintenance = SecurityMaintenance(service)
    plan = maintenance.preview(actor, selected["id"])
    seed(domain, "operations", {"status": "completed", "name": "provider.request"}, task_id=created["task_id"])
    with pytest.raises(ConflictError, match="数据已变化"):
        maintenance.reset(actor, selected["id"], request(plan), "cleanup")
    fresh = maintenance.preview(actor, selected["id"])
    assert "operations" not in fresh["counts"]
    assert maintenance.reset(actor, selected["id"], request(fresh), "fresh")["status"] == "completed"


def test_missing_original_blocks_cleanup_and_reports_unavailable_retained_bytes(domain):
    service, actor, *_ = domain
    selected = project(domain)
    created, asset = run(domain, selected["id"])
    proof = service.record_evidence(actor, selected["id"], {
        "run_id": created["id"], "asset_id": asset["id"], "check_id": "http.configuration",
        "evidence_type": "http_exchange", "content": "local temporary fixture",
    }, "proof")
    settle(domain, created)
    original = next(service.data_dir.rglob(proof["sha256"] + ".sealed"))
    original.unlink()
    maintenance = SecurityMaintenance(service)
    plan = maintenance.preview(actor, selected["id"])
    assert plan["retained"]["encrypted_originals"] == 1
    assert plan["retained"]["unavailable_originals"] == 1
    assert plan["retained"]["encrypted_original_bytes"] == 0
    assert plan["blockers"] == {"archive_inventory_unavailable": 1}
    with pytest.raises(ConflictError):
        maintenance.reset(actor, selected["id"], request(plan), "cleanup")


def test_unrelated_queued_work_does_not_block_or_enter_cleanup(domain):
    service, actor, *_ = domain
    selected = project(domain)
    task = seed(domain, "tasks", {"status": "running", "title": "ordinary"})
    job = seed(domain, "coding_jobs", {"status": "queued"}, task_id=task)
    maintenance = SecurityMaintenance(service)
    plan = maintenance.preview(actor, selected["id"])
    assert not plan["blocked"] and plan["counts"] == {"security_projects": 1}
    maintenance.reset(actor, selected["id"], request(plan), "cleanup")
    assert {task, job} <= {row["id"] for row in raw_documents(service)}


@pytest.mark.parametrize("kind", ["users", "grants", "providers", "agents", "enterprise_settings", "notes"])
def test_control_plane_or_unknown_kind_with_task_binding_is_preserved_and_blocks_cleanup(domain, kind):
    service, actor, *_ = domain
    selected = project(domain)
    created, _ = run(domain, selected["id"])
    settle(domain, created)
    protected = seed(domain, kind, {"name": "retained configuration"}, task_id=created["task_id"])
    maintenance = SecurityMaintenance(service)
    plan = maintenance.preview(actor, selected["id"])
    assert kind not in plan["counts"]
    assert plan["blockers"] == {"unsupported_or_control_plane_binding": 1}
    with pytest.raises(ConflictError):
        maintenance.reset(actor, selected["id"], request(plan), "cleanup")
    assert protected in {row["id"] for row in raw_documents(service)}


@pytest.mark.parametrize("source_field", ["source_task_id", "source_task_ids"])
def test_ordinary_task_source_metadata_never_authorizes_deletion(domain, source_field):
    service, actor, *_ = domain
    selected = project(domain)
    created, _ = run(domain, selected["id"])
    settle(domain, created)
    value = [created["task_id"]] if source_field == "source_task_ids" else created["task_id"]
    ordinary = service.store.create("tasks", {"status": "completed", source_field: value}, actor)
    maintenance = SecurityMaintenance(service)
    plan = maintenance.preview(actor, selected["id"])
    assert plan["counts"]["tasks"] == 1
    assert plan["blockers"] == {"ambiguous_task_source_metadata": 1}
    with pytest.raises(ConflictError):
        maintenance.reset(actor, selected["id"], request(plan), "cleanup")
    assert service.store.get("tasks", ordinary["id"], actor)["id"] == ordinary["id"]


def test_legacy_cross_run_binding_is_preserved_and_blocks_cleanup(domain):
    service, actor, *_ = domain
    selected = project(domain)
    created, _ = run(domain, selected["id"])
    settle(domain, created)
    child = seed(domain, "tasks", {"status": "completed", "security_project_id": selected["id"],
                                   "security_run_id": "foreign-run", "parent_id": created["task_id"],
                                   "root_id": created["task_id"]})
    maintenance = SecurityMaintenance(service)
    plan = maintenance.preview(actor, selected["id"])
    assert plan["blockers"] == {"mixed_project_binding": 1}
    assert plan["counts"]["tasks"] == 1
    with pytest.raises(ConflictError):
        maintenance.reset(actor, selected["id"], request(plan), "cleanup")
    assert child in {row["id"] for row in raw_documents(service)}


@pytest.mark.parametrize("inbound", [False, True])
def test_cross_project_canonical_security_reference_blocks_cleanup(domain, inbound):
    service, actor, grant, *_ = domain
    selected = project(domain)
    other = service.create_project(actor, body(grant, name="Other"), "other")
    created, _ = run(domain, selected["id"])
    settle(domain, created)
    if inbound:
        record = seed(domain, "security_findings", {"project_id": other["id"], "run_id": created["id"]})
        expected = "external_project_reference"
    else:
        other_run, _ = run((service, actor, grant, domain[3]), other["id"])
        record = seed(domain, "security_findings", {"project_id": selected["id"], "run_id": other_run["id"]})
        expected = "invalid_security_reference"
    maintenance = SecurityMaintenance(service)
    plan = maintenance.preview(actor, selected["id"])
    assert plan["blockers"] == {expected: 1}
    with pytest.raises(ConflictError):
        maintenance.reset(actor, selected["id"], request(plan), "cleanup")
    assert record in {row["id"] for row in raw_documents(service)}


def test_password_command_fingerprint_is_vault_keyed_for_exact_replay(domain, tmp_path):
    service, actor, *_ = domain
    selected = project(domain)
    maintenance = SecurityMaintenance(service)
    plan = maintenance.preview(actor, selected["id"], "preview")
    data = request(plan)
    another = SecurityMaintenance(SimpleNamespace(store=service.store, repo=service.repo,
                                                  vault=SecretVault(tmp_path / "another-key")))
    first = maintenance._fingerprint(data)
    assert first != another._fingerprint(data)
    assert first == maintenance._fingerprint(dict(data))
    maintenance.reset(actor, selected["id"], data, "cleanup")
    commands = [json.loads(row["data"]) for row in raw_documents(service) if row["kind"] == "security_commands"]
    reset = next(command for command in commands if command["result"].get("feature") == "项目安全数据清理"
                 and command["result"].get("status") == "completed")
    assert reset["fingerprint"] == stable(first)
    assert reset["fingerprint"] != stable({"request_digest": stable(data)})


@pytest.mark.parametrize("fields", [{"run_id": {"invalid": True}}, {"evidence_ids": [7]},
                                    {"proof_ids": "not-a-list"}, {"baseline_id": "missing"},
                                    {"criteria": [{"asset_id": "foreign-or-missing"}]}])
def test_malformed_or_missing_canonical_reference_fails_closed(domain, fields):
    service, actor, *_ = domain
    selected = project(domain)
    seed(domain, "security_goals", {"project_id": selected["id"], **fields})
    maintenance = SecurityMaintenance(service)
    plan = maintenance.preview(actor, selected["id"])
    assert plan["blockers"] == {"invalid_security_reference": 1}
    with pytest.raises(ConflictError):
        maintenance.reset(actor, selected["id"], request(plan), "cleanup")
