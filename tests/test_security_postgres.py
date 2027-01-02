"""PostgreSQL row/advisory locks against the shared test cluster only."""

import os
from concurrent.futures import ThreadPoolExecutor

import pytest
from test_postgres import pg_store as _pg_store_fixture

from hive.auth import Auth, SecretVault
from hive.runtime import Runtime
from hive.security_workbench.repository import ASSETS, RUNS
from hive.security_workbench.service import SecurityService
from hive.security_workbench.worker import SecurityRunner
from hive.store import AccessError, ConflictError

pytestmark = pytest.mark.skipif(
    not os.environ.get("HIVE_TEST_DATABASE_URL"), reason="Use the one shared PostgreSQL test cluster"
)
pg_store = _pg_store_fixture


def setup(store, directory):
    actor, _ = Auth(store).register("security-pg@example.test", "pg-security-password", "Security PG")
    grant = store.create("grants", {"name": "Security", "tools": ["security.*"], "domains": []}, actor)
    runtime = Runtime(store, SecretVault(directory), directory)
    service = SecurityService(runtime)
    project = service.create_project(
        actor, {"name": "Lab PG", "environment": "lab", "grant_id": grant["id"]}, "project"
    )
    run = service.create_run(actor, project["id"], {}, "run")
    return service, actor, grant, project, run


def test_pg_only_one_run_claim_and_late_result_after_stop_is_rejected(pg_store, tmp_path):
    service, actor, _, project, run = setup(pg_store, tmp_path)
    runners = [SecurityRunner(service), SecurityRunner(service)]

    def claim(runner):
        try:
            return runner.claim(actor, run["id"])
        except ConflictError:
            return None

    with ThreadPoolExecutor(max_workers=2) as pool:
        claimed = list(pool.map(claim, runners))
    assert sum(item is not None for item in claimed) == 1
    current, task = next(item for item in claimed if item)
    stopped = service.stop_run(actor, run["id"], {"version": current["version"]}, "stop")
    with pytest.raises(ConflictError):
        service.record_check_result(
            actor,
            run["id"],
            run["assets"][0],
            "lab.http_fixture",
            {"status": "passed"},
            "late",
            generation=current["generation"],
        )
    assert stopped["generation"] > current["generation"]
    assert not service.workspace(actor, project["id"])["checks"]
    with pytest.raises((AccessError, ConflictError)):
        service.admit_task(actor, task)


def test_pg_receipt_same_key_once_and_immutable_evidence_rollback(pg_store, tmp_path):
    service, actor, _, project, run = setup(pg_store, tmp_path)
    result = {
        "status": "observed",
        "evidence": [{"content": "preserve exact bytes\n", "media_type": "text/plain"}],
        "observations": [{"title": "Configuration observation", "severity": "info"}],
    }

    def record(_):
        return service.record_check_result(
            actor, run["id"], run["assets"][0], "lab.http_fixture", result, "same"
        )

    with ThreadPoolExecutor(max_workers=2) as pool:
        receipts = list(pool.map(record, range(2)))
    assert receipts[0]["id"] == receipts[1]["id"]
    assert len(service.workspace(actor, project["id"])["evidence"]) == 1
    proof = service.get_evidence(actor, receipts[0]["evidence_ids"][0])
    assert service.evidence_content(actor, proof["id"]) == b"preserve exact bytes\n"
    with service.repo.trusted(), pytest.raises(AccessError):
        pg_store.update("security_evidence", proof["id"], actor, {"projection": {"body": "fake"}})
    assert service.get_evidence(actor, proof["id"])["version"] == proof["version"]
    before = service.events(actor, project["id"])
    with pytest.raises(RuntimeError), service.repo.transaction() as c:
        pg_store._create(
            c, ASSETS, {"project_id": project["id"], "asset_type": "lab"}, actor, "private", None
        )
        service.repo.event(c, actor, project["id"], "test.rollback", {})
        raise RuntimeError("rollback")
    assert service.events(actor, project["id"]) == before


def test_pg_retire_expired_worker_then_resume_fences_new_owner(pg_store, tmp_path):
    service, actor, _, _, run = setup(pg_store, tmp_path)
    first = SecurityRunner(service)
    run, _ = first.claim(actor, run["id"])
    with service.repo.trusted():
        pg_store.update(RUNS, run["id"], actor, {"lease_until": 0})
    second = SecurityRunner(service)
    second.recover()
    retired = service.get_run(actor, run["id"])
    assert retired["status"] == "failed"
    resumed = service.resume_run(actor, run["id"], {"version": retired["version"]}, "resume")
    claimed, _ = second.claim(actor, resumed["id"])
    first.retire(run, "obsolete finalizer")
    assert service.get_run(actor, run["id"])["worker_id"] == claimed["worker_id"] == second.worker_id
