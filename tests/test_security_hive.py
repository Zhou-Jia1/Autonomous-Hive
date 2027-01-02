"""Integration proofs against real Store, Tool operation ledger and Hive workers."""

import asyncio
import io
import json
import time
import zipfile

import pytest
from fastapi.testclient import TestClient

from hive.api import create_app
from hive.mcp_client import tool_allowed
from hive.models import TaskCreate
from hive.security_workbench.repository import RUNS
from hive.security_workbench.sources import upload_source
from hive.security_workbench.worker import SecurityRunner
from hive.store import AccessError, ConflictError


@pytest.fixture
def system(tmp_path, monkeypatch):
    for key in (
        "HIVE_ASSISTANT_WORKER_ENABLED",
        "HIVE_CODING_WORKER_ENABLED",
        "HIVE_SECURITY_WORKER_ENABLED",
        "HIVE_DATABASE_URL",
    ):
        monkeypatch.delenv(key, raising=False)
    app = create_app(tmp_path, run_workers=False)
    actor, token = app.state.auth.register("hive-security@example.com", "test-password-123", "Security")
    store, runtime = app.state.store, app.state.runtime
    grant = store.create(
        "grants",
        {"name": "Security only", "tools": ["security.*"], "domains": [], "daily_tokens": None},
        actor,
    )
    service = runtime.security_workbench
    archive = io.BytesIO()
    with zipfile.ZipFile(archive, "w") as bundle:
        bundle.writestr("app.py", "import pickle\ndef load(raw):\n    return pickle.loads(raw)\n")
    source = upload_source(service, actor, archive.getvalue(), "source.zip", grant["id"])
    project = service.create_project(
        actor,
        {
            "name": "Source audit",
            "environment": "source",
            "grant_id": grant["id"],
            "source_ids": [source["id"]],
        },
        "project",
    )
    yield app, actor, token, grant, project, source
    store.close() if hasattr(store, "close") else None


def start(system, **body):
    app, actor, _, _, project, _ = system
    service = app.state.runtime.security_workbench
    run = service.create_run(actor, project["id"], body, "run")
    runner = SecurityRunner(service)
    return runner, *runner.claim(actor, run["id"])


def test_security_wildcard_has_no_unrelated_effect():
    assert tool_allowed("security.check.execute", ["security.*"])
    assert not tool_allowed("process.run", ["security.*"])
    assert not tool_allowed("securityx.check.execute", ["security.*"])


def test_native_source_run_real_tools_receipts_coverage_and_report(system):
    app, actor, _, _, project, _ = system
    runner, run, task = start(system)
    asyncio.run(runner.execute(actor, run, task))
    saved = runner.service.get_run(actor, run["id"])
    assert saved["status"] == "completed", saved
    workspace = runner.service.workspace(actor, project["id"])
    assert workspace["checks"] and workspace["findings"]
    assert all(item["classification"] != "confirmed" for item in workspace["findings"])
    assert workspace["coverage"]["summary"]["tested"] == 1
    assert workspace["reports"][0]["id"] == saved["report_id"]
    report = json.loads(runner.service.report_content(actor, saved["report_id"]))
    assert report["run_id"] == run["id"] and report["checks"][0]["evidence_ids"]
    operations = app.state.store.query("operations", actor, filters={"task_id": task["id"]}, limit=50)
    assert len(operations) == 1 and operations[0]["status"] == "completed"
    assert operations[0]["receipt"]["sha256"]


def test_recursive_children_inherit_binding_and_old_generation_cannot_commit(system):
    app, actor, _, grant, _, _ = system
    runner, run, task = start(system)
    runtime = app.state.runtime
    with runner.service.repo.trusted():
        child = runtime.create_task(
            actor,
            TaskCreate(title="Scoped child", goal="Review one rule", grant_id=grant["id"]),
            parent_id=task["id"],
            root_id="tampered",
            security_generation=999,
        )
        child = runtime.claim(actor, child["id"])
        grandchild = runtime.create_task(
            actor,
            TaskCreate(title="Leaf", goal="Review location", grant_id=grant["id"]),
            parent_id=child["id"],
        )
    assert grandchild["security_generation"] == child["security_generation"] == run["generation"]
    assert grandchild["root_id"] == child["root_id"] == task["id"]
    saved = runner.service.get_run(actor, run["id"])
    stopped = runner.service.stop_run(actor, run["id"], {"version": saved["version"]}, "stop")
    runner.service.resume_run(actor, run["id"], {"version": stopped["version"]}, "resume")
    with runner.service.repo.trusted(), pytest.raises((ConflictError, AccessError)):
        runtime.commit(actor, child, {"status": "completed"})


def test_generic_documents_cannot_forge_results_change_bindings_or_delete(system):
    app, actor, _, _, project, _ = system
    _runner, run, task = start(system)
    store = app.state.store
    with pytest.raises(AccessError):
        store.create(
            "security_evidence", {"project_id": project["id"], "projection": {"confirmed": True}}, actor
        )
    with pytest.raises(AccessError):
        store.update("tasks", task["id"], actor, {"security_generation": 1000})
    with pytest.raises(AccessError):
        store.create("artifacts", {"status": "verified"}, actor, task_id=task["id"])
    with pytest.raises(AccessError):
        store.delete(RUNS, run["id"], actor)


def test_native_tool_slice_cannot_use_general_network_or_commands(system):
    app, actor, _, _, _, _ = system
    runner, _, task = start(system)
    tools = app.state.runtime.tools
    assert {item["name"] for item in tools.available(actor, task)} <= {
        "security.check.execute",
        "security.assets.list",
        "security.coverage.read",
        "security.evidence.read",
        "security.finding.propose",
        "security.assurance.read",
        "security.verification.read",
        "security.verification.execute",
        "security.intelligence.read",
        "security.knowledge.search",
    }
    for name in ("web.read", "http.request", "process.run", "python.run"):
        with runner.service.repo.trusted(), pytest.raises(AccessError):
            tools.authorized(actor, task, name)
    ordinary = app.state.runtime.create_task(
        actor, TaskCreate(title="Normal", goal="Normal", grant_id=task["grant_id"])
    )
    assert not any(item["name"].startswith("security.") for item in tools.available(actor, ordinary))


def test_evidence_tool_returns_projection_never_encrypted_original(system):
    app, actor, _, _, project, _ = system
    runner, run, task = start(system)
    evidence = runner.service.record_evidence(
        actor,
        project["id"],
        {
            "run_id": run["id"],
            "content": json.dumps(
                {
                    "request": {
                        "url": "https://example.com/?key=hidden",
                        "headers": [{"name": "Authorization", "value": "credential-marker"}],
                    },
                    "response": {"status": 200, "content": {"text": "private-customer-marker"}},
                }
            ),
            "media_type": "application/json",
        },
        "proof",
    )
    from hive.security_workbench.tools import dispatch

    with runner.service.repo.trusted():
        result = asyncio.run(
            dispatch(
                app.state.runtime.tools, actor, task, "security.evidence.read", {"id": evidence["id"]}, "read"
            )
        )
    assert "private-customer-marker" not in json.dumps(result)
    assert "credential-marker" not in json.dumps(result)
    assert "private-customer-marker" in runner.service.evidence_content(actor, evidence["id"]).decode()


def test_unknown_tool_outcome_recovers_only_existing_domain_proof(system):
    app, actor, _, _, _, _ = system
    runner, run, task = start(system)
    tools = app.state.runtime.tools
    arguments = {"asset_id": run["assets"][0], "check_id": run["checks"][0]}
    # Crash after the domain commit but before the generic tool receipt commit.
    original = tools.archive

    def broken_archive(*args, **kwargs):
        raise OSError("simulated receipt storage outage")

    tools.archive = broken_archive
    with runner.service.repo.trusted(), pytest.raises(OSError):
        asyncio.run(tools.execute(actor, task, "security.check.execute", arguments, "one-action"))
    tools.archive = original

    class NeverExecute:
        def execute(self, *args):
            pytest.fail("confirmed domain receipt must recover without executing another check")

    runner.service.executor = NeverExecute()
    with runner.service.repo.trusted():
        receipt = asyncio.run(tools.execute(actor, task, "security.check.execute", arguments, "one-action"))
    assert receipt["operation_id"]
    assert len(runner.service.workspace(actor, run["project_id"])["checks"]) == 1


def test_shutdown_or_restart_keeps_evidence_and_requires_explicit_resume(system):
    _, actor, _, _, _, _ = system
    runner, run, task = start(system)
    with runner.service.repo.trusted():
        runner.store.update(RUNS, run["id"], actor, {"lease_until": time.time() - 1})
    restarted = SecurityRunner(runner.service)
    restarted.recover()
    saved = restarted.service.get_run(actor, run["id"])
    assert saved["status"] == "failed"
    assert restarted.store.get("tasks", task["id"], actor)["status"] == "blocked"
    resumed = restarted.service.resume_run(actor, saved["id"], {"version": saved["version"]}, "resume")
    assert resumed["status"] == "queued" and resumed["generation"] > run["generation"]


def test_scoped_maintenance_does_not_wake_unrelated_goals_and_feedback_cannot_detach(system):
    app, actor, _, _, _, _ = system
    runner, run, task = start(system)
    goal = app.state.store.create(
        "goals",
        {
            "name": "Ordinary sleeping universe",
            "objective": "Keep asleep",
            "enabled": True,
            "interval_seconds": 300,
            "next_run_at": 0,
            "mode": "hive",
        },
        actor,
    )
    with runner.service.repo.trusted():
        app.state.runtime.maintenance(root_ids={task["id"]})
    assert app.state.store.query("tasks", actor, filters={"goal_id": goal["id"]}, limit=10) == []
    asyncio.run(runner.execute(actor, run, task))
    with pytest.raises(AccessError):
        app.state.runtime.create_task(
            actor, TaskCreate(title="Detached", goal=task["goal"]), previous_task_id=task["id"]
        )


def test_resume_cannot_turn_unknown_external_outcome_into_new_execution(system):
    _, actor, _, _, _, _ = system
    runner, run, task = start(system)

    class UnknownEffect:
        def __init__(self):
            self.calls = 0

        def execute(self, *args):
            self.calls += 1
            raise OSError("An external effect may have happened but no result was returned")

    executor = runner.service.executor = UnknownEffect()
    asyncio.run(runner.execute(actor, run, task))
    saved = runner.service.get_run(actor, run["id"])
    with pytest.raises(ConflictError, match="未确定"):
        runner.service.resume_run(actor, saved["id"], {"version": saved["version"]}, "resume")
    assert executor.calls == 1


def test_retired_children_release_leases_without_cancelling_new_generation(system):
    app, actor, _, grant, _, _ = system
    runner, run, task = start(system)
    runtime = app.state.runtime
    with runner.service.repo.trusted():
        old = runtime.create_task(
            actor, TaskCreate(title="Old", goal="Old work", grant_id=grant["id"]), parent_id=task["id"]
        )
        old = runtime.claim(actor, old["id"])
    stopped = runner.service.stop_run(actor, run["id"], {"version": run["version"]}, "stop")
    resumed = runner.service.resume_run(actor, run["id"], {"version": stopped["version"]}, "resume")
    current_run, current_root = runner.claim(actor, resumed["id"])
    with runner.service.repo.trusted():
        new = runtime.create_task(
            actor,
            TaskCreate(title="New", goal="New work", grant_id=grant["id"]),
            parent_id=current_root["id"],
        )
    runner.retire_children({**run, "status": "stopped"}, "Stopped previous generation")
    old_now = runner.store.get("tasks", old["id"], actor)
    assert old_now["status"] == "cancelled" and old_now["lease_until"] == 0
    assert old_now["lease_epoch"] > old["lease_epoch"]
    assert runner.store.get("tasks", new["id"], actor)["status"] == "queued"
    assert runner.service.get_run(actor, current_run["id"])["status"] == "running"


@pytest.mark.asyncio
async def test_threaded_watchdog_cancels_on_the_owning_event_loop(system):
    import threading

    app, actor, _, grant, _, _ = system
    runner, run, task = start(system)
    with runner.service.repo.trusted():
        child = app.state.runtime.create_task(
            actor,
            TaskCreate(title="Pending", goal="Wait for stop", grant_id=grant["id"]),
            parent_id=task["id"],
        )
        child = app.state.runtime.claim(actor, child["id"])
    loop = asyncio.get_running_loop()
    previous = loop.get_debug()
    loop.set_debug(True)
    owner_thread = threading.get_ident()

    class ThreadBoundTask(asyncio.Task):
        def cancel(self, *args, **kwargs):
            if threading.get_ident() != owner_thread:
                raise RuntimeError("Non-thread-safe task cancellation")
            return super().cancel(*args, **kwargs)

    activity = ThreadBoundTask(asyncio.sleep(60), loop=loop)
    runner.native[child["id"]] = activity
    try:
        await asyncio.sleep(0)
        await asyncio.to_thread(runner.retire_children, {**run, "status": "stopped"}, "Watchdog stop")
        await asyncio.gather(activity, return_exceptions=True)
        assert activity.cancelled()
        current = runner.store.get("tasks", child["id"], actor)
        assert current["lease_until"] == 0 and current["lease_epoch"] > child["lease_epoch"]
    finally:
        activity.cancel()
        await asyncio.gather(activity, return_exceptions=True)
        loop.set_debug(previous)


def test_cookie_api_auth_origin_exact_contract_and_security_only_upload(system):
    app, _, token, grant, _, _ = system
    with TestClient(app) as client:
        assert client.get("/api/platform/v1/security/projects").status_code == 401
        client.cookies.set("hive_session", token)
        assert client.get("/api/platform/v1/security/projects").status_code == 200
        bad = client.post(
            "/api/platform/v1/security/projects", json={}, headers={"Origin": "https://evil.test"}
        )
        assert bad.status_code == 403
        result = client.post(
            "/api/platform/v1/security/projects",
            json={"name": "Lab", "environment": "lab", "grant_id": grant["id"]},
            headers={"Origin": "http://testserver", "Idempotency-Key": "lab"},
        )
        assert result.status_code == 201, result.text
        wrong = client.post(
            f"/api/platform/v1/security/projects/{result.json()['id']}/runs",
            json={"mode": "hive"},
            headers={"Origin": "http://testserver", "Idempotency-Key": "bad"},
        )
        assert wrong.status_code == 422, wrong.text
        archive = io.BytesIO()
        with zipfile.ZipFile(archive, "w") as bundle:
            bundle.writestr("README.md", "Review this source; never execute it.")
        uploaded = client.post(
            "/api/platform/v1/security/sources",
            files={"file": ("source.zip", archive.getvalue())},
            data={"grant_id": grant["id"]},
            headers={"Origin": "http://testserver", "Idempotency-Key": "upload"},
        )
        assert uploaded.status_code == 201, uploaded.text
        assert uploaded.json()["status"] == "ready"


@pytest.mark.asyncio
async def test_real_hive_genes_verifier_dehydration_and_private_learning(system):
    from hive.models import Decision
    from hive.provider import ModelResult

    app, actor, _, _, project, _ = system
    service, runtime = app.state.runtime.security_workbench, app.state.runtime
    provider = app.state.store.create(
        "providers",
        {
            "name": "Local test decisions",
            "model": "fixture",
            "base_url": "http://127.0.0.1:1",
            "api_key": runtime.vault.seal(""),
            "max_output_tokens": 256,
            "timeout_seconds": 5,
            "enabled": True,
        },
        actor,
    )
    service.update_project(
        actor, project["id"], {"version": project["version"], "provider_id": provider["id"]}, "model"
    )
    calls = []

    class LocalProvider:
        async def decide(self, provider, key, system_prompt, context):
            calls.append(context)
            assert context["security_blackboard"]["project"]["id"] == project["id"]
            assert all(item["name"].startswith("security.") for item in context["tools"])
            if context.get("verification_input"):
                decision = Decision(
                    action="complete",
                    summary="Independent fixture review",
                    output={"passed": True, "issues": []},
                )
            elif not context["recent_operations"]:
                decision = Decision(
                    action="tool",
                    summary="Review immutable source",
                    tool="security.check.execute",
                    arguments={
                        "asset_id": context["security_blackboard"]["run"]["assets"][0],
                        "check_id": "source.static_candidates",
                    },
                )
            else:
                decision = Decision(
                    action="complete",
                    summary="Source candidate review completed",
                    output={"report": "Static candidates require manual confirmation."},
                    evidence=[context["recent_operations"][0]["id"]],
                    lessons=[
                        {
                            "problem": "Untrusted source review",
                            "root_cause": "Patterns are candidates, not exploit proof.",
                            "solution": "Use immutable snapshots and preserve candidate evidence.",
                        }
                    ],
                )
            return ModelResult(decision, 20, {"fixture": True})

    runtime.provider = LocalProvider()
    run = service.create_run(actor, project["id"], {"execution": "hive"}, "hive")
    runner = SecurityRunner(service)
    run, task = runner.claim(actor, run["id"])
    try:
        await asyncio.wait_for(runner.execute(actor, run, task), timeout=30)
        saved = service.get_run(actor, run["id"])
        assert saved["status"] == "completed", saved
        workers = app.state.store.query("tasks", actor, filters={"root_id": task["id"]}, limit=30)
        assert any(worker.get("is_verifier") for worker in workers)
        assert any(worker.get("verified_artifact") for worker in workers)
        assert len(calls) >= 3
        genes = app.state.store.query("genes", actor, limit=30)
        assert genes and all(item.get("receipt", {}).get("sha256") for item in genes)
        memories = app.state.store.query("memories", actor, limit=30)
        assert memories and all(item["scope"] == "private" for item in memories)
    finally:
        await runner.close()
