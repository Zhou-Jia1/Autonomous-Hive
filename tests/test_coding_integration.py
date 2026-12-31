"""Real session, persistence, source boundaries and coding lifecycle regressions."""
import asyncio
import io
import json
import stat
import zipfile

import httpx
import pytest
from fastapi.testclient import TestClient

from hive.api import create_app
from hive.coding.engine import DockerEngine
from hive.coding.models import CodingRunCreate
from hive.coding.service import RUNS
from hive.coding.sources import unpack_source
from hive.models import GrantCreate, ProviderCreate, TaskCreate
from hive.provider import ModelProvider
from hive.store import AccessError, ConflictError, NotFoundError


def source_zip(entries=None):
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w") as archive:
        for name, value in (entries or {"source/src/value.js": "export const value = 0;\n"}).items():
            archive.writestr(name, value)
    return output.getvalue()


class FakeEngine:
    def __init__(self):
        self.containers = {}
        self.starts = 0
        self.stops = []

    def health(self):
        return {"ready": True, "docker": True, "image": True}

    def inspect(self, run):
        return self.containers.get((run["id"], run["generation"]))

    def start(self, run, directory, relay_token):
        self.starts += 1
        self.containers[(run["id"], run["generation"])] = {"running": True, "exit_code": 0, "id": run["id"]}
        return run["id"]

    def stop(self, run):
        self.stops.append(run["id"])
        if self.inspect(run):
            self.inspect(run)["running"] = False

    def remove(self, run):
        self.containers.pop((run["id"], run["generation"]), None)


@pytest.fixture
def coding(tmp_path):
    app = create_app(tmp_path, run_workers=False)
    service = app.state.runtime.tools.coding
    service.engine = FakeEngine()
    auth = app.state.auth
    user, token = auth.register("coding@example.test", "coding test password", "编码用户")
    other, _ = auth.register("other@example.test", "coding test password", "其他租户")
    teammate, _ = auth.register("teammate@example.test", "coding test password", "同团队用户", invite_token=auth.invite(user))
    grant = app.state.store.create("grants", GrantCreate(name="编码授权", tools=["coding.*"]).model_dump(), user)
    provider = app.state.store.create("providers", {**ProviderCreate(name="测试连接", base_url="http://localhost:1/v1", model="fixture").model_dump(),
        "api_key": app.state.runtime.vault.seal("actual-provider-secret")}, user)
    source = service.upload(user, source_zip(), "source.zip", grant["id"])
    body = CodingRunCreate(repository_id=source["id"], goal="修复 value 并通过测试", grant_id=grant["id"], provider_id=provider["id"])
    return app, service, user, other, teammate, grant, provider, source, body, token


def test_create_is_atomic_idempotent_and_tenant_owned(coding):
    app, service, user, other, teammate, _, _, _, body, _ = coding
    first = service.create(user, body, "same-request")
    assert service.create(user, body, "same-request")["id"] == first["id"]
    assert len(app.state.store.list("tasks", user)) == 1
    with pytest.raises(ConflictError):
        service.create(user, body.model_copy(update={"goal": "另一目标"}), "same-request")
    for stranger in (other, teammate):
        with pytest.raises((AccessError, NotFoundError)):
            service.get(stranger, first["id"])
    serialized = json.dumps(first)
    assert "relay_token" not in serialized and "relay_hash" not in serialized
    assert "actual-provider-secret" not in serialized
    assert app.state.store.get("tasks", first["task_id"], user)["token_budget"] is None


@pytest.mark.parametrize("entries", [
    {"../escape": "x"}, {"/absolute": "x"}, {"C:/windows": "x"},
    {"A.txt": "one", "a.txt": "two"},
    {"CON.txt": "one"}, {"name. ": "one"},
])
def test_zip_paths_are_checked_before_source_publication(tmp_path, entries):
    with pytest.raises(ValueError):
        unpack_source(source_zip(entries), tmp_path / "import")
    assert not (tmp_path / "import").exists()


def test_zip_links_and_git_control_files(tmp_path):
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w") as archive:
        info = zipfile.ZipInfo("link")
        info.create_system = 3
        info.external_attr = (stat.S_IFLNK | 0o777) << 16
        archive.writestr(info, "/etc/passwd")
    with pytest.raises(ValueError):
        unpack_source(output.getvalue(), tmp_path / "link")
    source, facts = unpack_source(source_zip({"repo/.git/config": "unsafe", "repo/.swarm/config.json": "unsafe", "repo/a.py": "pass"}), tmp_path / "safe")
    assert facts["files"] == 1
    assert not (source / ".git").exists()


def test_lifecycle_recovery_does_not_start_duplicate_container(coding):
    _, service, user, _, _, _, _, _, body, _ = coding
    run = service.create(user, body, "run")
    service.tick()
    current = service._owned(user, RUNS, run["id"])
    assert current["status"] == "running"
    assert service.engine.starts == 1
    service._system_update(current, {"status": "starting", "lease_until": 0})
    service.tick()
    assert service.engine.starts == 1
    assert service.get(user, run["id"])["status"] == "running"


def test_fast_relay_accounting_does_not_hold_the_starting_lease(coding, monkeypatch):
    app, service, user, _, _, _, _, _, body, _ = coding
    run = service.create(user, body, "fast-relay")
    original = service.engine.start
    def start(current, directory, token):
        result = original(current, directory, token)
        app.state.store.update(RUNS, current["id"], user, {"model_calls": 1, "tokens_used": 10})
        return result
    monkeypatch.setattr(service.engine, "start", start)
    service.tick()
    saved = service.get(user, run["id"])
    assert saved["status"] == "running" and saved["model_calls"] == 1


def test_cancel_before_launch_and_revoke_during_execution(coding):
    app, service, user, _, _, grant, _, _, body, _ = coding
    queued = service.create(user, body, "cancel-queued")
    service.cancel(user, queued["id"], "用户停止")
    service.tick()
    assert service.engine.starts == 0
    assert service.get(user, queued["id"])["status"] == "cancelled"
    running = service.create(user, body, "revoke-running")
    service.tick()
    app.state.store.update("grants", grant["id"], user, {"revoked": True})
    service.tick()
    assert running["id"] in service.engine.stops
    with pytest.raises(AccessError):
        service.get(user, running["id"])
    assert app.state.store.get(RUNS, running["id"], user)["status"] == "cancelled"


def test_success_publishes_candidate_and_preserves_source(coding):
    app, service, user, _, _, _, _, source, body, _ = coding
    run = service.create(user, body, "success")
    service.tick()
    row = service._owned(user, RUNS, run["id"])
    output = service.directory(row) / "output"
    (output / "result.json").write_text(json.dumps({"state": "passed", "runId": "fixture-run",
        "integrationBranch": "swarm/fixture/integration", "changed_files": ["src/value.js"], "delivery": "verified_candidate"}), encoding="utf-8")
    (output / "candidate.zip").write_bytes(source_zip({"src/value.js": "export const value = 42;\n"}))
    (output / "changes.patch").write_text("fixture patch", encoding="utf-8")
    service.engine.inspect(row)["running"] = False
    service.tick()
    saved = service.get(user, run["id"])
    assert saved["status"] == "passed"
    assert app.state.store.get("tasks", run["task_id"], user)["status"] == "completed"
    assert (service.source_directory(source) / source["source_subdirectory"] / "src/value.js").read_text() == "export const value = 0;\n"
    assert app.state.store.list("artifacts", user, task_id=run["task_id"])[0]["output"]["coding_run_id"] == run["id"]


def test_source_drift_fails_without_dispatch(coding):
    _, service, user, _, _, _, _, source, body, _ = coding
    run = service.create(user, body, "drift")
    path = service.source_directory(source) / source["source_subdirectory"] / "src/value.js"
    path.write_text("tampered", encoding="utf-8")
    service.tick()
    assert service.engine.starts == 0
    assert service.get(user, run["id"])["status"] == "failed"


def test_model_relay_has_scoped_token_and_existing_budget_accounting(coding, monkeypatch):
    app, service, user, _, _, _, provider, _, body, _ = coding
    run = service.create(user, body, "relay")
    service.tick()
    row = service._owned(user, RUNS, run["id"])
    token = service.vault.open(row["relay_token"])
    seen = {}
    async def request(self, configuration, api_key, resource, payload=None):
        seen.update(api_key=api_key, payload=payload)
        return httpx.Response(200, json={"choices": [{"message": {"role": "assistant", "content": "ok"}}],
            "usage": {"prompt_tokens": 11, "completion_tokens": 7}}), "http://localhost:1/v1"
    monkeypatch.setattr(ModelProvider, "request", request)
    payload = {"model": "forged-model", "messages": [{"role": "user", "content": "hello"}], "max_tokens": 999999}
    with pytest.raises(AccessError):
        asyncio.run(service.relay(run["id"], "wrong-token", payload))
    response = asyncio.run(service.relay(run["id"], token, payload))
    assert response["choices"]
    assert seen["api_key"] == "actual-provider-secret"
    assert seen["payload"]["model"] == provider["model"]
    assert seen["payload"]["max_tokens"] == provider["max_output_tokens"]
    assert service.get(user, run["id"])["tokens_used"] == 18
    task = app.state.store.get("tasks", run["task_id"], user)
    assert task["tokens_used"] == 18 and task["tokens_reserved"] == 0
    assert "actual-provider-secret" not in (service.directory(row) / "input.json").read_text()


def test_real_http_auth_origin_and_input_contract(coding):
    app, _service, _user, _, _, _, _, _, body, token = coding
    with TestClient(app) as client:
        assert client.get("/api/coding/status").status_code == 401
        client.cookies.set("hive_session", token)
        denied = client.post("/api/coding/runs", json=body.model_dump(), headers={"Origin": "https://foreign.example", "Idempotency-Key": "csrf"})
        assert denied.status_code == 403
        response = client.post("/api/coding/runs", json=body.model_dump(), headers={"Origin": "http://testserver", "Idempotency-Key": "http"})
        assert response.status_code == 202, response.text
        assert client.get("/api/coding/runs/" + response.json()["id"]).status_code == 200
        bad = client.post("/api/coding/runs", json={**body.model_dump(), "api_key": "should-not-be-accepted"}, headers={"Origin": "http://testserver"})
        assert bad.status_code == 422


def test_unowned_container_is_never_stopped(monkeypatch):
    engine = DockerEngine()
    monkeypatch.setattr(engine, "command", lambda *args, **kwargs: json.dumps({"Config": {"Labels": {}}, "State": {"Running": True}}))
    with pytest.raises(RuntimeError, match="ownership"):
        engine.stop({"id": "a" * 64, "tenant_id": "tenant", "generation": 1})


def test_resume_rotates_capability_and_rejects_revoked_authority(coding):
    app, service, user, _, _, grant, _, _, body, _ = coding
    created = service.create(user, body, "resume")
    service.tick()
    first = service._owned(user, RUNS, created["id"])
    old_token = service.vault.open(first["relay_token"])
    service.cancel(user, first["id"], "停止")
    service.tick()
    resumed = service.resume(user, first["id"], "恢复")
    assert resumed["generation"] == 2
    assert app.state.store.get("tasks", first["task_id"], user)["status"] == "waiting_external"
    service.tick()
    with pytest.raises(AccessError):
        asyncio.run(service.relay(first["id"], old_token, {"messages": [{"role": "user", "content": "hello"}]}))
    service.cancel(user, first["id"], "再停止")
    service.tick()
    app.state.store.update("grants", grant["id"], user, {"revoked": True})
    with pytest.raises(AccessError):
        service.resume(user, first["id"], "授权已失效")


def test_invalid_driver_result_terminates_instead_of_looping(coding):
    _, service, user, _, _, _, _, _, body, _ = coding
    created = service.create(user, body, "invalid-result")
    service.tick()
    run = service._owned(user, RUNS, created["id"])
    (service.directory(run) / "output/result.json").write_text("[1,2]", encoding="utf-8")
    service.engine.inspect(run)["running"] = False
    service.tick()
    assert service.get(user, run["id"])["status"] == "failed"


def test_passed_driver_without_deliverables_is_rejected(coding):
    app, service, user, _, _, _, _, _, body, _ = coding
    created = service.create(user, body, "missing-delivery")
    service.tick()
    run = service._owned(user, RUNS, created["id"])
    (service.directory(run) / "output/result.json").write_text('{"state":"passed"}', encoding="utf-8")
    service.engine.inspect(run)["running"] = False
    service.tick()
    assert service.get(user, run["id"])["status"] == "failed"
    assert app.state.store.get("tasks", run["task_id"], user)["status"] == "blocked"
    assert not app.state.store.list("artifacts", user, task_id=run["task_id"])


def test_cancel_wins_over_a_stale_running_snapshot(coding):
    _, service, user, _, _, _, _, _, body, _ = coding
    created = service.create(user, body, "cancel-fence")
    service.tick()
    stale = service._owned(user, RUNS, created["id"])
    service.cancel(user, stale["id"], "停止")
    service.engine.remove(stale)
    with pytest.raises(ConflictError):
        service._tick_one(stale)
    assert service.get(user, stale["id"])["status"] == "cancel_requested"


def test_relay_settles_actual_usage_when_authorization_is_revoked(coding, monkeypatch):
    app, service, user, _, _, grant, _, _, body, _ = coding
    created = service.create(user, body, "inflight-revoke")
    service.tick()
    run = service._owned(user, RUNS, created["id"])
    async def request(self, *args, **kwargs):
        app.state.store.update("grants", grant["id"], user, {"revoked": True})
        return httpx.Response(200, json={"choices": [], "usage": {"prompt_tokens": 6, "completion_tokens": 4}}), "fixture"
    monkeypatch.setattr(ModelProvider, "request", request)
    with pytest.raises(AccessError):
        asyncio.run(service.relay(run["id"], service.vault.open(run["relay_token"]), {"messages": [{"role": "user", "content": "hello"}]}))
    task = app.state.store.get("tasks", run["task_id"], user)
    assert task["tokens_used"] == 10 and task["tokens_reserved"] == 0
    assert app.state.store.get(RUNS, run["id"], user)["tokens_used"] == 10


@pytest.mark.asyncio
async def test_interrupted_tool_receipt_recovers_the_committed_job(coding, monkeypatch):
    app, service, user, _, _, grant, provider, _, _, _ = coding
    runtime = app.state.runtime
    tools = runtime.tools
    task = runtime.create_task(user, TaskCreate(title="编码", goal="修改源码", grant_id=grant["id"], provider_id=provider["id"]))
    file = tools.scoped_path(task, "src/value.js")
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_text("export const value = 0;", encoding="utf-8")
    arguments = {"repository": ".", "goal": "修改 value"}
    original = tools.archive
    def interrupted(*args):
        raise asyncio.CancelledError()
    monkeypatch.setattr(tools, "archive", interrupted)
    with pytest.raises(asyncio.CancelledError):
        await tools.execute(user, task, "coding.run", arguments, "receipt-recovery")
    assert len(app.state.store.query(RUNS, user)) == 1
    monkeypatch.setattr(tools, "archive", original)
    monkeypatch.setattr(service, "create", lambda *args, **kwargs: pytest.fail("不应重新派发编码任务"))
    receipt = await tools.execute(user, task, "coding.run", arguments, "receipt-recovery")
    assert receipt["operation_id"]
    assert len(app.state.store.query(RUNS, user)) == 1
    assert app.state.store.list("operations", user, task_id=task["id"])[0]["status"] == "completed"
