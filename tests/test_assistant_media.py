"""Local real HTTP fixtures, private filesystem effects and durable media accounting."""
import base64
import io
import json
import threading
import time
import wave
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from hive.assistant.media import ASSETS, BASE, JOBS, AssistantMedia
from hive.assistant.media_api import install_media_routes
from hive.assistant.service import AssistantService
from hive.auth import Auth, SecretVault
from hive.models import GrantCreate, ProviderCreate
from hive.runtime import Runtime
from hive.store import AccessError, ConflictError, NotFoundError, Store

PNG = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+yWQAAAABJRU5ErkJggg==")
MP3 = b"ID3\x04\x00\x00\x00\x00\x00\x00" + b"fixture-audio-bytes"
MP4 = b"\x00\x00\x00\x18ftypisom\x00\x00\x02\x00isomiso2" + b"fixture-video-bytes"


def audio():
    stream = io.BytesIO()
    with wave.open(stream, "wb") as writer:
        writer.setnchannels(1)
        writer.setsampwidth(2)
        writer.setframerate(8000)
        writer.writeframes(b"\x00\x00" * 16)
    return stream.getvalue()


@pytest.fixture
def upstream():
    state = {"seen": [], "status": 200, "gate": None, "entered": threading.Event(), "image_url": None,
        "video_done": False, "invalid_image": False, "bad_mime": False}

    class Handler(BaseHTTPRequestHandler):
        def respond(self, body, mime="application/json"):
            if not isinstance(body, bytes):
                body = json.dumps(body).encode()
            self.send_response(state["status"])
            self.send_header("Content-Type", "text/html" if state["bad_mime"] else mime)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            try:
                self.wfile.write(body)
            except (BrokenPipeError, ConnectionResetError):
                pass

        def do_POST(self):
            raw = self.rfile.read(int(self.headers["Content-Length"]))
            body = json.loads(raw) if self.headers.get("Content-Type", "").startswith("application/json") else raw
            state["seen"].append(("POST", self.path, dict(self.headers), body))
            state["entered"].set()
            if state["gate"]:
                state["gate"].wait(5)
            if state["status"] != 200:
                return self.respond({"error": {"message": "SECRET MUST NOT APPEAR fixture-secret"}})
            if self.path.endswith("images/generations"):
                entry = {"url": state["image_url"]} if state["image_url"] else {"b64_json": base64.b64encode(b"bad" if state["invalid_image"] else PNG).decode()}
                return self.respond({"data": [entry], "usage": {"total_tokens": 45}})
            if self.path.endswith("audio/speech"):
                return self.respond(MP3, "audio/mpeg")
            if self.path.endswith("audio/transcriptions"):
                return self.respond({"text": "会议实际转写", "usage": {"total_tokens": 19}})
            if self.path.endswith("interactions"):
                return self.respond({"id": "v1_fixture", "status": "in_progress"})
            return self.respond({"error": "unexpected route"})

        def do_GET(self):
            state["seen"].append(("GET", self.path, dict(self.headers), None))
            if state.get("get_gate"):
                state["entered"].set()
                state["get_gate"].wait(5)
            if state["status"] != 200:
                return self.respond({"error": "read failed"})
            if self.path.endswith("interactions/v1_fixture"):
                result = {"id": "v1_fixture", "status": "completed" if state["video_done"] else "in_progress"}
                if state["video_done"]:
                    result.update(steps=[{"type": "model_output", "content": [{"type": "video", "mime_type": "video/mp4", "data": base64.b64encode(MP4).decode()}]}],
                        usage={"total_tokens": 88})
                return self.respond(result)
            return self.respond(PNG, "image/png")

        def log_message(self, *_):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield "http://127.0.0.1:" + str(server.server_port) + "/v1", state
    if state["gate"]:
        state["gate"].set()
    server.shutdown()
    server.server_close()
    thread.join()


@pytest.fixture
def case(tmp_path, upstream):
    base, state = upstream
    store = Store(tmp_path)
    auth = Auth(store)
    owner, _ = auth.register("media@test.local", "media fixture password", "Media")
    peer, _ = auth.register("media-peer@test.local", "media fixture password", "Peer", invite_token=auth.invite(owner))
    vault = SecretVault(tmp_path)
    runtime = Runtime(store, vault, tmp_path)
    service = AssistantService(runtime)
    grant = store.create("grants", GrantCreate(name="Media", tools=["assistant.media"]).model_dump(), owner)
    provider = store.create("providers", {**ProviderCreate(name="Local media fixture", model="gpt-image-2.6-flare", base_url=base).model_dump(),
        "api_key": vault.seal("fixture-secret")}, owner)
    profile = service.create_assistant(owner, {"name": "Media", "provider_id": provider["id"], "grant_id": grant["id"]})
    session = service.create_session(owner, {"assistant_id": profile["id"]})
    media = AssistantMedia(service)
    return SimpleNamespace(store=store, user=owner, peer=peer, service=service, runtime=runtime, grant=grant,
        provider=provider, profile=profile, session=session, media=media, state=state, base=base)


def body(c, kind="image.generate", **extra):
    return {"session_id": c.session["id"], "kind": kind, "prompt": "制作真实媒体", **extra}


def model(c, value):
    c.provider = c.store.update("providers", c.provider["id"], c.user, {"model": value})


def reservation(c, job):
    return next(row for row in c.store.query("reservations", c.user) if row["task_id"] == job["task_id"])


def test_image_http_file_and_single_budget_effect_survive_replay(case):
    c = case
    job = c.media.create(c.user, body(c), "image")
    assert job["status"] == "completed" and len(job["assets"]) == 1
    asset, raw = c.media.asset(c.user, job["assets"][0]["id"])
    assert raw == PNG and c.media._path(asset).read_bytes() == PNG
    assert "127.0.0.1" not in json.dumps(job) and "fixture-secret" not in json.dumps(job)
    assert c.media.create(c.user, body(c), "image")["id"] == job["id"]
    assert len(c.state["seen"]) == 1
    sent = c.state["seen"][0]
    assert sent[1] == "/v1/images/generations" and sent[2]["Authorization"] == "Bearer fixture-secret"
    assert sent[3]["model"] == "gpt-image-2.6-flare" and sent[3]["output_format"] == "png"
    task = c.store.get("tasks", job["task_id"], c.user)
    assert task["execution_engine"] == "assistant_media" and task["tokens_used"] == 45 and task["tokens_reserved"] == 0
    assert reservation(c, job)["accounting_status"] == "reported"
    with pytest.raises(ConflictError):
        c.media.create(c.user, body(c, prompt="changed"), "image")


def test_private_peer_cannot_read_or_change_job_or_asset(case):
    c = case
    job = c.media.create(c.user, body(c), "private")
    for operation, args in [(c.media.get, (job["id"],)), (c.media.asset, (job["assets"][0]["id"],)),
        (c.media.cancel, (job["id"],)), (c.media.health, (c.session["id"],))]:
        with pytest.raises((AccessError, NotFoundError)):
            operation(c.peer, *args)


def test_transcription_upload_multipart_actual_text_and_file(case):
    c = case
    model(c, "gpt-4o-mini-transcribe")
    upload = c.media.upload(c.user, c.session["id"], "会议.wav", audio(), "audio/wav", "upload")
    assert c.media.upload(c.user, c.session["id"], "会议.wav", audio(), "audio/wav", "upload")["id"] == upload["id"]
    request = body(c, "audio.transcribe", input_asset_id=upload["id"])
    job = c.media.create(c.user, request, "transcribe")
    assert job["status"] == "completed" and job["text"] == "会议实际转写"
    assert c.media.asset(c.user, job["assets"][0]["id"])[1].decode() == job["text"]
    sent = c.state["seen"][0]
    assert sent[1] == "/v1/audio/transcriptions" and b"gpt-4o-mini-transcribe" in sent[3] and audio() in sent[3]
    assert reservation(c, job)["actual_tokens"] == 19
    with pytest.raises(ConflictError):
        c.media.upload(c.user, c.session["id"], "会议.wav", audio() + b"different", "audio/wav", "upload")


def test_speech_actual_binary_and_estimated_accounting(case):
    c = case
    model(c, "gpt-4o-mini-tts")
    job = c.media.create(c.user, body(c, "audio.speak", voice="alloy"), "speech")
    assert job["status"] == "completed" and c.media.asset(c.user, job["assets"][0]["id"])[1] == MP3
    assert job["accounting_status"] == "estimated" and job["charged_tokens"] > 0
    assert c.state["seen"][0][3]["response_format"] == "mp3"


def test_current_video_interaction_status_download_and_no_repeat(case):
    c = case
    model(c, "gemini-omni-1.2-flash")
    job = c.media.create(c.user, body(c, "video.generate", seconds=8, aspect_ratio="9:16"), "video")
    assert job["status"] == "waiting_provider" and not job["assets"]
    assert reservation(c, job)["status"] == "reserved"
    sent = c.state["seen"][0]
    assert sent[1] == "/v1/interactions" and sent[2]["x-goog-api-key"] == "fixture-secret"
    assert sent[2]["Api-Revision"] == "2026-05-20" and "Authorization" not in sent[2]
    assert sent[3]["background"] is True and sent[3]["response_format"]["duration"] == "8s"
    assert c.media.refresh(c.user, job["id"])["status"] == "waiting_provider"
    c.state["video_done"] = True
    completed = c.media.refresh(c.user, job["id"])
    assert completed["status"] == "completed"
    assert c.media.asset(c.user, completed["assets"][0]["id"])[1] == MP4
    assert reservation(c, job)["actual_tokens"] == 88
    c.media.refresh(c.user, job["id"])
    c.media.create(c.user, body(c, "video.generate", seconds=8, aspect_ratio="9:16"), "video")
    assert [item[0] for item in c.state["seen"]] == ["POST", "GET", "GET"]


@pytest.mark.parametrize("status,expected,charged", [(400, "failed", False), (503, "unknown", True)])
def test_upstream_failures_are_durable_redacted_and_never_regenerated(case, status, expected, charged):
    c = case
    c.state["status"] = status
    job = c.media.create(c.user, body(c), "reject")
    assert job["status"] == expected and bool(job["charged_tokens"]) is charged
    assert "SECRET" not in json.dumps(job)
    c.media.create(c.user, body(c), "reject")
    assert len(c.state["seen"]) == 1 and reservation(c, job)["status"] == "settled"


def test_budget_denial_prevents_any_http_effect(case):
    c = case
    c.store.update("grants", c.grant["id"], c.user, {"daily_tokens": 100})
    job = c.media.create(c.user, body(c), "no-budget")
    assert job["status"] == "failed" and job["request_sent"] is False
    assert not c.state["seen"] and not c.store.query("reservations", c.user)


@pytest.mark.parametrize("change", ["grant", "provider", "profile"])
def test_current_authority_is_rechecked_before_delivering_returned_bytes(case, change):
    c = case
    c.state["gate"] = threading.Event()
    with ThreadPoolExecutor(1) as pool:
        future = pool.submit(c.media.create, c.user, body(c), "revoke")
        assert c.state["entered"].wait(5)
        if change == "grant":
            c.store.update("grants", c.grant["id"], c.user, {"revoked": True})
        elif change == "provider":
            c.store.update("providers", c.provider["id"], c.user, {"enabled": False})
        else:
            c.store.update("assistant_profiles", c.profile["id"], c.user, {"enabled": False})
        c.state["gate"].set()
        with pytest.raises(AccessError):
            future.result(5)
    reservations = c.store.query("reservations", c.user)
    assert len(reservations) == 1 and reservations[0]["status"] == "settled" and reservations[0]["actual_tokens"] > 0
    assert not c.store.query(ASSETS, c.user)


def test_cancellation_during_http_is_conservative_and_suppresses_late_assets(case):
    c = case
    c.state["gate"] = threading.Event()
    with ThreadPoolExecutor(1) as pool:
        future = pool.submit(c.media.create, c.user, body(c), "cancel")
        assert c.state["entered"].wait(5)
        row = c.store.query(JOBS, c.user)[0]
        stopped = c.media.cancel(c.user, row["id"])
        assert stopped["status"] == "cancelled" and stopped["charged_tokens"] > 0
        c.state["gate"].set()
        assert future.result(5)["status"] == "cancelled"
    assert not c.store.query(ASSETS, c.user)
    assert len(c.state["seen"]) == 1 and reservation(c, stopped)["status"] == "settled"


def test_references_are_validated_before_create_and_again_at_asset_download(case):
    c = case
    source = c.service.features.create_memory(c.user, {"assistant_id": c.profile["id"], "content": "source"}, key="source")
    ref = {"kind": "assistant_memory", "id": source["id"]}
    job = c.media.create(c.user, body(c, reference_sources=[ref]), "source-job")
    c.store.update("assistant_memories", source["id"], c.user, {"deleted_at": "2026-11-29T00:00:00Z"})
    with pytest.raises(AccessError):
        c.media.asset(c.user, job["assets"][0]["id"])
    with pytest.raises(AccessError):
        c.media.create(c.user, body(c, reference_sources=[ref]), "blocked-source")
    assert len(c.state["seen"]) == 1


@pytest.mark.parametrize("field,value", [("base_url", "https://attacker.invalid"), ("api_key", "secret"), ("model", "arbitrary")])
def test_client_cannot_supply_connection_secrets_or_model(case, field, value):
    with pytest.raises(ValueError):
        case.media.create(case.user, body(case, **{field: value}), "untrusted")
    assert not case.state["seen"]


def test_settings_reference_visible_connections_only_and_no_paid_probe(case):
    c = case
    initial = c.media.settings(c.user, c.session["id"])
    updated = c.media.update_settings(c.user, {**initial, "providers": {"image.generate": {"provider_id": c.provider["id"], "protocol": "openai"}}})
    assert updated["version"] == 1
    with pytest.raises(ConflictError):
        c.media.update_settings(c.user, initial)
    health = c.media.health(c.user, c.session["id"])
    assert next(item for item in health["scenarios"] if item["kind"] == "image.generate")["upstream_verified"] is False
    assert not c.state["seen"]
    model(c, "sora-2")
    assert not next(item for item in c.media.health(c.user, c.session["id"])["scenarios"] if item["kind"] == "video.generate")["ready"]


@pytest.mark.parametrize("failure", ["signature", "content_type", "ssrf"])
def test_invalid_or_private_upstream_asset_is_not_saved_or_automatically_retried(case, failure):
    c = case
    if failure == "signature":
        c.state["invalid_image"] = True
    elif failure == "content_type":
        c.state["bad_mime"] = True
    else:
        c.state["image_url"] = "https://127.0.0.1/private"
    job = c.media.create(c.user, body(c), "invalid")
    assert job["status"] == "unknown" and not job["assets"]
    c.media.create(c.user, body(c), "invalid")
    assert len(c.state["seen"]) == 1


def test_authenticated_http_routes_serve_private_bytes_and_bounded_raw_upload(case):
    c = case
    app = FastAPI()
    install_media_routes(app, c.service, lambda request: c.user)
    with TestClient(app) as client:
        response = client.post(BASE + "/jobs", json=body(c), headers={"Idempotency-Key": "http"})
        assert response.status_code == 202, response.text
        assert response.json()["status"] == "prepared"
        job = client.get(BASE + "/jobs/" + response.json()["id"]).json()
        assert client.get(BASE + "/jobs", params={"session_id": c.session["id"]}).json()["items"][0]["id"] == job["id"]
        download = client.get(job["assets"][0]["download_url"])
        assert download.content == PNG and "no-store" in download.headers["cache-control"]
        assert download.headers["x-content-type-options"] == "nosniff"
        upload = client.post(BASE + "/uploads", params={"session_id": c.session["id"], "name": "audio.wav"}, content=audio(),
            headers={"Content-Type": "audio/wav", "Idempotency-Key": "http-upload"})
        assert upload.status_code == 201 and upload.json()["bytes"] == len(audio())
        huge = client.post(BASE + "/uploads", params={"session_id": c.session["id"], "name": "audio.wav"}, content=b"",
            headers={"Content-Type": "audio/wav", "Content-Length": str(100 * 1024 * 1024), "Idempotency-Key": "huge"})
        assert huge.status_code == 413


def test_prepared_receipt_has_no_effect_and_safe_resume_claims_once(case):
    c = case
    receipt = c.media.prepare(c.user, body(c), "prepare")
    assert receipt["status"] == "prepared" and receipt["request_sent"] is False
    assert not c.state["seen"] and not c.store.query("reservations", c.user)
    with ThreadPoolExecutor(2) as pool:
        results = list(pool.map(lambda _: c.media.execute_prepared(c.user, receipt["id"]), range(2)))
    assert any(result["status"] == "completed" for result in results)
    assert len(c.state["seen"]) == 1 and len(c.store.query("reservations", c.user)) == 1


def test_expired_sent_dispatch_reconciles_unknown_without_network_replay(case):
    c = case
    receipt = c.media.prepare(c.user, body(c), "crash")
    row = c.store.get(JOBS, receipt["id"], c.user)
    c.store.reserve_budget(c.user, row["task_id"], c.grant["id"], row["reservation_id"], row["estimate"], time.time() + 60)
    c.store.update(JOBS, row["id"], c.user, {"status": "running", "request_sent": True, "lease_until": time.time() - 10})
    assert c.media.reconcile(c.user) == {"reconciled": 1}
    job = c.media.execute_prepared(c.user, row["id"])
    assert job["status"] == "unknown" and job["accounting_status"] == "unknown"
    assert reservation(c, job)["actual_tokens"] == row["estimate"] and not c.state["seen"]


def test_cancelled_unsent_intent_is_never_dispatched_or_charged(case):
    c = case
    receipt = c.media.prepare(c.user, body(c), "unsent")
    stopped = c.media.cancel(c.user, receipt["id"])
    assert stopped["status"] == "cancelled" and stopped["charged_tokens"] == 0
    assert c.media.execute_prepared(c.user, receipt["id"])["status"] == "cancelled"
    assert not c.state["seen"] and not c.store.query("reservations", c.user)


def test_source_revoked_while_request_is_inflight_still_settles_and_delivers_nothing(case):
    c = case
    source = c.service.features.create_memory(c.user, {"assistant_id": c.profile["id"], "content": "source"}, key="inflight-source")
    refs = [{"kind": "assistant_memory", "id": source["id"]}]
    c.state["gate"] = threading.Event()
    with ThreadPoolExecutor(1) as pool:
        future = pool.submit(c.media.create, c.user, body(c, reference_sources=refs), "inflight-source")
        assert c.state["entered"].wait(5)
        c.store.update("assistant_memories", source["id"], c.user, {"deleted_at": "2026-11-29T00:00:00Z"})
        c.state["gate"].set()
        with pytest.raises(AccessError):
            future.result(5)
    # Reconciliation is owner-bound and remains possible after source access loss.
    with c.store._read_snapshot() as conn:
        reservation_row = conn.execute("SELECT * FROM documents WHERE kind='reservations' AND owner_id=?", (c.user.user_id,)).fetchone()
        saved = c.store._document(reservation_row)
    assert saved["status"] == "settled" and saved["actual_tokens"] > 0
    assert not list(c.media.root.rglob("*.part"))


def test_assignment_revocation_stops_returned_data_and_preserves_accounting(case):
    c = case
    org = c.service.identity.bootstrap(c.user, {"company_name": "Local fixture organization"})
    assignment = org["assignment"]
    c.session = c.service.create_session(c.user, {"assistant_id": c.profile["id"], "assignment_id": assignment["id"]})
    c.state["gate"] = threading.Event()
    with ThreadPoolExecutor(1) as pool:
        future = pool.submit(c.media.create, c.user, body(c), "assignment")
        assert c.state["entered"].wait(5)
        with c.service.repo.transaction() as conn:
            original = c.service.repo.get(conn, "org_assignments", c.user.tenant_id, assignment["id"])
            updated = {key: value for key, value in original.items() if key not in {"id", "tenant_id", "owner_id", "company_id", "dept_id", "data_version", "created_at", "updated_at"}}
            c.service.repo.replace(conn, "org_assignments", c.user.tenant_id, assignment["id"], {**updated, "status": "ended"}, expected_version=original["data_version"])
        c.state["gate"].set()
        with pytest.raises(AccessError):
            future.result(5)
    with c.store._read_snapshot() as conn:
        rows = [c.store._document(row) for row in conn.execute("SELECT * FROM documents WHERE kind='reservations' AND owner_id=?", (c.user.user_id,))]
    assert len(rows) == 1 and rows[0]["status"] == "settled" and rows[0]["actual_tokens"] > 0
    with pytest.raises(AccessError):
        c.media.list(c.user, c.session["id"])


def test_asset_download_pins_public_dns_and_strips_all_credentials(case, monkeypatch):
    import httpx

    import hive.assistant.media as module
    c = case
    c.store.update("grants", c.grant["id"], c.user, {"domains": ["assets.example"]})
    receipt = c.media.prepare(c.user, body(c), "external")
    row = c.store.get(JOBS, receipt["id"], c.user)
    seen = []

    def handler(request):
        seen.append(request)
        return httpx.Response(200, content=PNG, headers={"Content-Type": "image/png"})

    original = httpx.Client
    monkeypatch.setattr(module.socket, "getaddrinfo", lambda *a, **k: [(2, 1, 6, "", ("8.8.8.8", 443))])
    monkeypatch.setattr(module.httpx, "Client", lambda **kw: original(transport=httpx.MockTransport(handler), **kw))
    blob, mime = c.media._external_asset(c.user, row, "https://assets.example/generated.png?sig=fixture")
    assert blob == PNG and mime == "image/png"
    assert len(seen) == 1 and seen[0].url.host == "8.8.8.8"
    assert seen[0].headers["host"] == "assets.example"
    assert "authorization" not in seen[0].headers and "x-goog-api-key" not in seen[0].headers
    assert seen[0].extensions["sni_hostname"] == "assets.example"


def test_source_limit_and_upload_signatures_fail_before_any_effect(case):
    c = case
    with pytest.raises(ValueError):
        c.media.prepare(c.user, body(c, reference_sources=[{"id": "x", "kind": "task"}] * 129), "source-limit")
    with pytest.raises(ValueError):
        c.media.upload(c.user, c.session["id"], "fake.wav", b"not audio", "audio/wav", "fake")
    assert not c.state["seen"] and not c.store.query(ASSETS, c.user)


def test_identical_upload_can_resume_a_durable_interrupted_file_intent(case, monkeypatch):
    import hive.assistant.media as module
    c = case
    original = module.os.replace

    def fail(*_):
        raise OSError("fixture disk interruption")

    monkeypatch.setattr(module.os, "replace", fail)
    with pytest.raises(OSError):
        c.media.upload(c.user, c.session["id"], "resume.wav", audio(), "audio/wav", "interrupted-upload")
    assert c.store.query(ASSETS, c.user)[0]["status"] == "writing"
    monkeypatch.setattr(module.os, "replace", original)
    asset = c.media.upload(c.user, c.session["id"], "resume.wav", audio(), "audio/wav", "interrupted-upload")
    assert asset["status"] == "ready" and c.media.asset(c.user, asset["id"])[1] == audio()
    assert len(c.store.query(ASSETS, c.user)) == 1 and not c.state["seen"]


def test_video_refresh_claim_prevents_duplicate_concurrent_file_results(case):
    c = case
    model(c, "gemini-omni-1.2-flash")
    job = c.media.create(c.user, body(c, "video.generate"), "concurrent-refresh")
    c.state.update(video_done=True, get_gate=threading.Event())
    c.state["entered"].clear()
    with ThreadPoolExecutor(1) as pool:
        first = pool.submit(c.media.refresh, c.user, job["id"])
        assert c.state["entered"].wait(5)
        assert c.media.refresh(c.user, job["id"])["status"] == "waiting_provider"
        c.state["get_gate"].set()
        result = first.result(5)
    assert result["status"] == "completed" and len(c.store.query(ASSETS, c.user)) == 1
    assert [item[0] for item in c.state["seen"]] == ["POST", "GET"]


def test_crash_audit_settles_even_when_source_access_was_revoked(case):
    c = case
    source = c.service.features.create_memory(c.user, {"assistant_id": c.profile["id"], "content": "source"}, key="crash-source")
    receipt = c.media.prepare(c.user, body(c, reference_sources=[{"kind": "assistant_memory", "id": source["id"]}]), "crash-source")
    row = c.store.get(JOBS, receipt["id"], c.user)
    c.store.reserve_budget(c.user, row["task_id"], c.grant["id"], row["reservation_id"], row["estimate"], time.time() + 60)
    c.store.update(JOBS, row["id"], c.user, {"status": "running", "request_sent": True, "lease_until": time.time() - 10})
    c.store.update("assistant_memories", source["id"], c.user, {"deleted_at": "2026-11-29T00:00:00Z"})
    assert c.media.reconcile(c.user) == {"reconciled": 1}
    with c.store._read_snapshot() as conn:
        stored = conn.execute("SELECT * FROM documents WHERE kind='reservations' AND id=?", (row["reservation_id"],)).fetchone()
        settled = c.store._document(stored)
    assert settled["status"] == "settled" and settled["actual_tokens"] == row["estimate"]
    with pytest.raises(AccessError):
        c.media.get(c.user, row["id"])
    assert not c.state["seen"]


def test_task_generation_change_during_provider_wait_blocks_stale_delivery(case):
    c = case
    c.state["gate"] = threading.Event()
    with ThreadPoolExecutor(1) as pool:
        pending = pool.submit(c.media.create, c.user, body(c), "task-fence")
        assert c.state["entered"].wait(5)
        job = c.store.query(JOBS, c.user)[0]
        c.store.update("tasks", job["task_id"], c.user, {"lease_epoch": 1})
        c.state["gate"].set()
        result = pending.result(5)
    assert result["status"] == "unknown" and not result["assets"]
    assert reservation(c, result)["status"] == "settled" and result["charged_tokens"] > 0
