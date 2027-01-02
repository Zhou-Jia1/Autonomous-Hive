"""Shared-cluster production locking checks; no new cluster or network execution."""

import os
import threading
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FutureTimeout

import pytest
from test_postgres import pg_store as _pg_store_fixture
from test_security_postgres import setup

from hive.security_workbench.deployment import DeploymentService
from hive.security_workbench.verification import VerificationService
from hive.store import AccessError

pg_store = _pg_store_fixture
pytestmark = pytest.mark.skipif(
    not os.environ.get("HIVE_TEST_DATABASE_URL"), reason="Shared test cluster required"
)


def test_deployment_retries_across_connections_share_one_private_receipt(pg_store, tmp_path):
    service, actor, grant, project, _ = setup(pg_store, tmp_path)
    deployment = DeploymentService(service)
    start = threading.Barrier(3)

    def submit():
        start.wait(timeout=10)
        return deployment.record(actor, project["id"], {"page_after": "available"}, "concurrent-retry")

    with ThreadPoolExecutor(max_workers=3) as pool:
        requests = [pool.submit(submit) for _ in range(3)]
        records = [request.result(timeout=15) for request in requests]
    assert records[0] == records[1] == records[2]
    page = deployment.history(actor, project["id"], 10, 0)
    assert page["items"] == [records[0]] and page["next_offset"] is None
    with pg_store._read_snapshot() as c:
        count = c.execute(
            "SELECT COUNT(*) FROM events WHERE event_type=?", ("security.deployment.recorded",)
        ).fetchone()[0]
        assert count == 1
    pg_store.update("grants", grant["id"], actor, {"revoked": True})
    with pytest.raises(AccessError):
        deployment.record(actor, project["id"], {"page_after": "available"}, "concurrent-retry")


def test_authority_revocation_serializes_with_offline_verification(pg_store, tmp_path, monkeypatch):
    service, actor, grant, project, _ = setup(pg_store, tmp_path)
    verifier = VerificationService(service)
    entered, release = threading.Event(), threading.Event()
    original = verifier._evaluate

    def evaluate(*args):
        entered.set()
        assert release.wait(5)
        return original(*args)

    monkeypatch.setattr(verifier, "_evaluate", evaluate)
    with ThreadPoolExecutor(max_workers=2) as pool:
        verifying = pool.submit(
            verifier.verify, actor, project["id"], {"check_id": "jwt.configuration", "sample": {}}, "verify"
        )
        assert entered.wait(5)
        revoking = pool.submit(pg_store.update, "grants", grant["id"], actor, {"revoked": True})
        try:
            with pytest.raises(FutureTimeout):
                revoking.result(timeout=0.2)
        finally:
            release.set()
        assert verifying.result(timeout=5)["status"] == "unknown"
        assert revoking.result(timeout=5)["revoked"]
    with pytest.raises(AccessError):
        verifier.verify(actor, project["id"], {"check_id": "jwt.configuration", "sample": {}}, "after-revoke")


def test_report_capture_and_receipt_write_share_project_lock(pg_store, tmp_path, monkeypatch):
    import hive.security_workbench.service as domain_module

    service, actor, _, project, run = setup(pg_store, tmp_path)
    entered, release = threading.Event(), threading.Event()
    original = domain_module.rows

    def rows(store, c, user, kind, project_id=None):
        result = original(store, c, user, kind, project_id)
        if kind == "security_findings" and not entered.is_set():
            entered.set()
            assert release.wait(5)
        return result

    monkeypatch.setattr(domain_module, "rows", rows)
    with ThreadPoolExecutor(max_workers=2) as pool:
        report = pool.submit(service.create_report, actor, project["id"], {"run_id": run["id"]}, "snapshot")
        assert entered.wait(5)
        receipt = pool.submit(
            service.record_check_result,
            actor,
            run["id"],
            run["assets"][0],
            "lab.http_fixture",
            {
                "status": "observed",
                "evidence": [{"content": "real local test receipt"}],
                "observations": [{"title": "Captured configuration", "classification": "observation"}],
            },
            "receipt",
        )
        try:
            with pytest.raises(FutureTimeout):
                receipt.result(timeout=0.2)
        finally:
            release.set()
        first = report.result(timeout=5)
        assert receipt.result(timeout=5)["status"] == "observed"
    import json

    frozen = json.loads(service.report_content(actor, first["id"]))
    assert frozen["checks"] == frozen["findings"] == frozen["evidence"] == []
    second = service.create_report(actor, project["id"], {"run_id": run["id"]}, "next-snapshot")
    current = json.loads(service.report_content(actor, second["id"]))
    finding_ids = {row["id"] for row in current["findings"]}
    evidence_ids = {row["id"] for row in current["evidence"]}
    assert current["checks"]
    assert all(
        set(row["finding_ids"]) <= finding_ids and set(row["evidence_ids"]) <= evidence_ids
        for row in current["checks"]
    )


def test_persistent_governor_one_winner_across_postgres_connections(pg_store, tmp_path):
    import time

    from hive.security_workbench.governance import GovernanceService

    service, actor, grant, _, _ = setup(pg_store, tmp_path)
    pg_store.update("grants", grant["id"], actor, {"domains": ["example.com"]})
    project = service.create_project(
        actor, {"name": "HTTP", "grant_id": grant["id"], "targets": [{"url": "https://example.com"}]}, "http"
    )
    asset = service.add_asset(actor, project["id"], {"url": "https://example.com"}, "asset")
    run = service.create_run(actor, project["id"], {}, "http-run")
    governor = GovernanceService(service)
    governor.update(actor, project["id"], {"version": 0, "max_requests": 1, "per_host_requests": 1}, "policy")

    def reserve(_):
        try:
            governor.reserve(actor, run, asset, asset["url"], "GET", time.time() + 10)
            return True
        except AccessError:
            return False

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(reserve, range(2))) == [False, True]


def test_reports_for_parallel_projects_do_not_lock_each_others_findings(pg_store, tmp_path, monkeypatch):
    import hive.security_workbench.service as domain_module

    service, actor, grant, first, _ = setup(pg_store, tmp_path)
    second = service.create_project(
        actor, {"name": "Other universe", "environment": "lab", "grant_id": grant["id"]}, "second"
    )
    for p in [first, second]:
        service.create_finding(actor, p["id"], {"title": p["name"]}, "finding-" + p["id"])
    barrier = threading.Barrier(2)
    original = domain_module.rows

    def rows(store, c, user, kind, project_id=None):
        result = original(store, c, user, kind, project_id)
        if kind == "security_findings":
            barrier.wait(4)
        return result

    monkeypatch.setattr(domain_module, "rows", rows)
    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [
            pool.submit(service.create_report, actor, p["id"], {}, "parallel-" + p["id"])
            for p in [first, second]
        ]
        reports = [future.result(timeout=7) for future in futures]
    assert [report["project_id"] for report in reports] == [first["id"], second["id"]]


def test_project_cleanup_pg_stop_preview_password_and_concurrent_replay(pg_store, tmp_path):
    from hive.security_workbench.maintenance import SecurityMaintenance

    service, actor, grant, project, run = setup(pg_store, tmp_path)
    service.stop_run(actor, run["id"], {"version": run["version"]}, "stop")
    maintenance = SecurityMaintenance(service)
    plan = maintenance.preview(actor, project["id"], key="preview")
    assert plan["status"] == "ready", plan
    body = {key: plan[key] for key in ["confirmation", "project_version", "preview_nonce", "snapshot_digest"]}
    body["password"] = "pg-security-password"
    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [
            pool.submit(maintenance.reset, actor, project["id"], body, "exact-reset") for _ in range(2)
        ]
        results = [future.result(timeout=7) for future in futures]
    assert results[0] == results[1] and results[0]["status"] == "completed"
    assert pg_store.get("grants", grant["id"], actor)["id"] == grant["id"]


def test_pg_native_offline_unknown_result_recovers_without_rerunning(pg_store, tmp_path, monkeypatch):
    import asyncio

    from hive.security_workbench.worker import SecurityRunner

    service, actor, _, project, run = setup(pg_store, tmp_path)
    runner = SecurityRunner(service)
    current, task = runner.claim(actor, run["id"])
    evidence = service.record_evidence(
        actor,
        project["id"],
        {
            "run_id": current["id"],
            "asset_id": current["assets"][0],
            "content": "{}",
            "media_type": "application/json",
            "metadata": {"check_id": "jwt.configuration"},
        },
        "sample",
    )
    tools = service.runtime.tools
    original = tools.archive

    def interrupted(*_args, **_kwargs):
        raise OSError("synthetic post-commit archive interruption")

    monkeypatch.setattr(tools, "archive", interrupted)
    args = {"check_id": "jwt.configuration", "asset_id": current["assets"][0], "evidence_id": evidence["id"]}
    with service.repo.trusted(), pytest.raises(OSError):
        asyncio.run(tools.execute(actor, task, "security.verification.execute", args, "native-pg"))
    monkeypatch.setattr(tools, "archive", original)
    monkeypatch.setattr(
        VerificationService, "_evaluate", lambda *_args: pytest.fail("durable result re-evaluated")
    )
    with service.repo.trusted():
        recovered = asyncio.run(
            tools.execute(actor, task, "security.verification.execute", args, "native-pg")
        )
    assert recovered.get("operation_id")
    assert len(VerificationService(service).list_results(actor, project["id"])) == 1


def test_pg_metadata_import_and_native_validation_share_consistent_project_lock(pg_store, tmp_path):
    from hive.security_workbench.intelligence import IntelligenceService
    from hive.security_workbench.worker import SecurityRunner

    service, actor, _, project, run = setup(pg_store, tmp_path)
    current, task = SecurityRunner(service).claim(actor, run["id"])
    evidence = service.record_evidence(
        actor,
        project["id"],
        {
            "run_id": current["id"],
            "asset_id": current["assets"][0],
            "content": "{}",
            "media_type": "application/json",
        },
        "sample",
    )
    body = {
        "project_version": project["version"],
        "source_type": "manual",
        "source_url": "https://example.com/metadata",
        "source_published_at": "2026-11-01T12:00:00Z",
        "records": [
            {
                "advisory_id": "CVE-2026-12345",
                "title": "Local synthetic fixture",
                "published_at": "2026-11-01T10:00:00Z",
            }
        ],
    }
    with ThreadPoolExecutor(max_workers=2) as pool:
        importing = pool.submit(
            IntelligenceService(service).import_metadata, actor, project["id"], body, "import"
        )
        verifying = pool.submit(
            VerificationService(service).verify,
            actor,
            project["id"],
            {"check_id": "jwt.configuration", "evidence_id": evidence["id"]},
            "hive:pg-concurrent",
            task=task,
            asset_id=current["assets"][0],
        )
        assert importing.result(timeout=7)["immutable"] is True
        assert verifying.result(timeout=7)["status"] == "unknown"
