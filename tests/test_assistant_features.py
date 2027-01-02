"""Assistant feature acceptance using isolated accounts and real durable Store."""
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from test_assistant_service import assistant as _assistant_fixture

from hive.assistant.features import AssistantFeatures
from hive.auth import Auth, SecretVault
from hive.store import AccessError, ConflictError, Store

assistant = _assistant_fixture


class FeatureService:
    def __init__(self, directory):
        self.store = Store(directory)
        self.auth = Auth(self.store)
        self.vault = SecretVault(directory)
        self.data_dir = directory
        self.runtime = SimpleNamespace()
        self.submissions = {}

    def get_assistant(self, actor, identifier, *, c=None):
        return (self.store._get(c, "assistant_profiles", identifier, actor) if c is not None
            else self.store.get("assistant_profiles", identifier, actor))

    def get_session(self, actor, identifier, *, c=None):
        session = (self.store._get(c, "assistant_sessions", identifier, actor) if c is not None
            else self.store.get("assistant_sessions", identifier, actor))
        if session.get("revoked"):
            raise AccessError("Source session authorization changed")
        return session

    def authorize_session(self, actor, session, c=None):
        if c is None:
            self.get_session(actor, session["id"])
        else:
            self.store._get(c, "assistant_sessions", session["id"], actor)

    def submit_turn(self, actor, session_id, body, key, *, scenario=None):
        self.get_session(actor, session_id)
        if key not in self.submissions:
            turn = self.store.create("assistant_turns", {"session_id": session_id, "status": "queued"}, actor)
            self.submissions[key] = {"turn": turn, "task_id": None, "event_cursor": 0}
        return self.submissions[key]


@pytest.fixture
def feature_env(tmp_path):
    service = FeatureService(tmp_path)
    user, _ = service.auth.register("feature@example.com", "correct horse battery", "Feature")
    invite = service.auth.invite(user)
    other, _ = service.auth.register("peer@example.com", "correct horse battery", "Peer", invite_token=invite)
    assistant = service.store.create("assistant_profiles", {"name": "Research"}, user)
    session = service.store.create("assistant_sessions", {"assistant_id": assistant["id"]}, user)
    return service, AssistantFeatures(service), user, other, assistant, session


def test_memory_provenance_cas_private_and_delete(feature_env):
    service, features, user, other, assistant, session = feature_env
    memory = features.create_memory(user, {"assistant_id": assistant["id"], "session_id": session["id"],
        "content": "Prefer concise explanations", "source": {"kind": "manual"}})
    assert memory["scope"] == "private"
    assert features.list_memories(other) == []
    with pytest.raises((AccessError, ValueError)):
        features.update_memory(other, memory["id"], {"version": 1, "content": "steal"})
    changed = features.update_memory(user, memory["id"], {"version": 1, "content": "Use Chinese"})
    with pytest.raises(ConflictError):
        features.update_memory(user, memory["id"], {"version": 1, "content": "stale"})
    assert changed["history"][0]["content"] == "Prefer concise explanations"
    features.delete_memory(user, changed["id"], changed["version"])
    assert features.list_memories(user) == []
    assert AssistantFeatures(service).list_memories(user) == []


def test_skill_evaluation_publish_rollback_and_private_history(feature_env):
    _, features, user, other, assistant, _ = feature_env
    skill = features.create_skill(user, {"assistant_id": assistant["id"], "name": "Review", "content": "Check evidence"})
    initial = skill["active_version_id"]
    skill = features.add_skill_version(user, skill["id"], {"version": skill["version"], "content": "Verify sources",
        "evaluation": {"passed": True, "evidence": "Fixture assertions passed"}})
    skill = features.publish_skill(user, skill["id"], {"version": skill["version"], "target_version_id": skill["active_version_id"]})
    assert skill["published_version_id"] == skill["active_version_id"]
    skill = features.rollback_skill(user, skill["id"], {"version": skill["version"], "target_version_id": initial})
    assert skill["active_version_id"] == initial
    assert features.list_skills(other) == []


def test_routine_timezone_recovery_dedup_and_revocation(feature_env):
    service, features, user, _, _, session = feature_env
    routine = features.create_routine(user, {"session_id": session["id"], "name": "Daily", "content": "Review backlog",
        "cron": "0 9 * * *", "timezone": "Asia/Shanghai", "enabled": True})
    due = datetime.fromisoformat(routine["next_run_at"])
    assert due.astimezone(__import__("zoneinfo").ZoneInfo("Asia/Shanghai")).hour == 9
    recovered = AssistantFeatures(service)
    recovered.tick(now=due + timedelta(minutes=2))
    recovered.tick(now=due + timedelta(minutes=3))
    runs = recovered.list_routine_runs(user, routine["id"])
    assert len(runs) == 1 and runs[0]["status"] == "submitted"
    assert len(service.submissions) == 1
    with service.store._transaction() as c:
        c.execute("UPDATE users SET role='admin' WHERE id=?", (feature_env[3].user_id,))
    administrator = service.store.principal(feature_env[3].user_id)
    service.auth.set_member_status(administrator, user.user_id, {"enabled": False, "version": 0, "reason": "test"})
    recovered.tick(now=due + timedelta(days=1, minutes=2))
    assert len(service.submissions) == 1


def test_webhook_signature_replay_and_persistent_dedup(feature_env):
    import hashlib
    import hmac
    import time
    service, features, user, _, _, session = feature_env
    routine = features.create_routine(user, {"session_id": session["id"], "name": "Event", "content": "Review",
        "cron": "0 9 * * *", "timezone": "UTC", "enabled": True})
    token = features.create_webhook_token(user, routine["id"], routine["version"])["token"]
    stamp, event_id, body = str(int(time.time())), "invoice-42", b'{"event":"ready"}'
    signature = hmac.new(token.encode(), stamp.encode() + b"." + event_id.encode() + b"." + body, hashlib.sha256).hexdigest()
    first = features.webhook(routine["id"], stamp, event_id, signature, body)
    again = AssistantFeatures(service).webhook(routine["id"], stamp, event_id, signature, body)
    assert first["id"] == again["id"]
    assert len(service.submissions) == 1
    with pytest.raises(AccessError):
        features.webhook(routine["id"], stamp, event_id, "bad", body)


def test_canvas_preview_sandbox_and_version_history(feature_env):
    _, features, user, other, assistant, session = feature_env
    canvas = features.create_canvas(user, {"assistant_id": assistant["id"], "session_id": session["id"],
        "title": "Chart", "html": "<script>fetch('/api/me')</script>"})
    _html, headers = features.preview_canvas(user, canvas["id"])
    assert "sandbox allow-scripts" in headers["Content-Security-Policy"]
    assert "connect-src 'none'" in headers["Content-Security-Policy"]
    assert "allow-same-origin" not in headers["Content-Security-Policy"]
    assert headers["Referrer-Policy"] == "no-referrer"
    assert features.list_canvases(other) == []
    changed = features.update_canvas(user, canvas["id"], {"version": 1, "html": "<p>second</p>"})
    assert changed["versions"][0]["html"] == canvas["html"]


def test_create_idempotency_and_cross_tenant_provenance(feature_env):
    service, features, user, _, assistant, session = feature_env
    body = {"assistant_id": assistant["id"], "content": "remember"}
    first = features.create_memory(user, body, key="memory-1")
    second = features.create_memory(user, body, key="memory-1")
    assert first["id"] == second["id"]
    with pytest.raises(ConflictError):
        features.create_memory(user, {**body, "content": "different"}, key="memory-1")
    foreign, _ = service.auth.register("foreign@example.com", "correct horse battery", "Foreign")
    assert features.list_memories(foreign) == []
    with pytest.raises((AccessError, ValueError)):
        features.create_memory(foreign, {**body, "session_id": session["id"]})
    message = service.store.create("assistant_messages", {"session_id": session["id"], "content": "source"}, user)
    memory = features.create_memory(user, {**body, "session_id": session["id"],
        "source": {"kind": "message", "message_id": message["id"]}})
    assert memory["source"]["recorded_by"] == user.user_id
    expired = features.create_memory(user, {**body, "expires_at": "2000-01-01T00:00:00Z"})
    assert expired["id"] not in {item["id"] for item in features.retrieve_memories(user, assistant["id"])}


def test_cron_calendar_dst_and_validation():
    from hive.assistant.feature_models import Cron
    # The nonexistent 02:30 on spring-forward Sunday is skipped.
    cron = Cron("30 2 * * *", "America/New_York")
    upcoming = cron.next(datetime(2026, 3, 8, 5, 0, tzinfo=UTC))
    assert upcoming.isoformat() == "2026-03-09T06:30:00+00:00"
    assert Cron("*/15 * * * *", "UTC").next(datetime(2026, 1, 1, 0, 0, tzinfo=UTC)).minute == 15
    for expression in ("60 * * * *", "* * *", "*/0 * * * *", "* * * JAN *"):
        with pytest.raises(ValueError):
            Cron(expression, "UTC")


def test_team_publish_requires_assignment_and_exposes_only_reviewed_version(feature_env):
    from hive.platform_v1.identity import IdentityService
    from hive.platform_v1.persistence import PlatformRepository
    service, features, user, other, assistant, _ = feature_env
    skill = features.create_skill(user, {"assistant_id": assistant["id"], "name": "Review", "content": "PRIVATE DRAFT"})
    skill = features.add_skill_version(user, skill["id"], {"version": 1, "content": "safe reviewed procedure",
        "evaluation": {"passed": True, "evidence": "Manual verification with fixed fixture"}})
    publish = {"version": skill["version"], "target_version_id": skill["active_version_id"],
        "scope": "team", "reviewed_for_team": True}
    with pytest.raises(Exception) as denied:
        features.publish_skill(user, skill["id"], publish)
    assert getattr(denied.value, "status", None) == 403
    repo = PlatformRepository(service.store)
    company = IdentityService(repo).bootstrap(user, {"company_name": "Fixture company"})
    publish["assignment_id"] = company["assignment"]["id"]
    shared = features.publish_skill(user, skill["id"], publish)
    assert shared["publication_scope"] == "team"
    public = service.store.list("assistant_skill_public", user)[0]
    assert "PRIVATE DRAFT" not in str(public)
    assert "versions" not in public and "session_id" not in public
    # Give the peer an actual current organization assignment in this isolated fixture.
    with repo.transaction() as c:
        repo.insert(c, "org_assignments", other.tenant_id, {
            "user_id": other.user_id, "position_id": company["position"]["id"],
            "company_id": company["company"]["id"], "dept_id": company["department"]["id"],
            "kind": "primary", "start": "2020-01-01", "end": None, "status": "active"}, owner_id=user.user_id)
    service.store.update("assistant_profiles", assistant["id"], user, {"scope": "team"})
    visible = features.list_skills(other, assistant["id"])
    assert len(visible) == 1 and visible[0]["read_only"] is True
    assert "PRIVATE DRAFT" not in str(visible)
    assert visible[0]["content"] == "safe reviewed procedure"
    features.rollback_skill(user, skill["id"], {"version": shared["version"], "target_version_id": skill["versions"][0]["id"]})
    assert service.store.list("assistant_skill_public", other) == []


def test_http_feature_routes_real_auth_origin_validation_and_private_preview(feature_env):
    from fastapi import FastAPI, HTTPException
    from fastapi.testclient import TestClient

    from hive.assistant.feature_api import install_feature_routes
    service, features, user, _, assistant, session = feature_env
    _, cookie = service.auth.login("feature@example.com", "correct horse battery")
    app = FastAPI()
    def principal(request):
        try:
            return service.auth.authenticate(request.cookies.get("hive_session"))
        except AccessError:
            raise HTTPException(401)
    install_feature_routes(app, service, principal)
    client = TestClient(app)
    assert client.get("/api/platform/v1/ai/memories").status_code == 401
    client.cookies.set("hive_session", cookie)
    body = {"assistant_id": assistant["id"], "content": "HTTP memory"}
    url = "/api/platform/v1/ai/memories"
    assert client.post(url, json=body, headers={"Idempotency-Key": "http1"}).status_code == 403
    headers = {"Origin": "http://testserver", "Idempotency-Key": "http1"}
    first = client.post(url, json=body, headers=headers)
    assert first.status_code == 201, first.text
    assert client.post(url, json=body, headers=headers).json()["id"] == first.json()["id"]
    invalid = client.post(url, json={**body, "scope": "team"}, headers={**headers, "Idempotency-Key": "http2"})
    assert invalid.status_code == 422
    canvas = features.create_canvas(user, {"assistant_id": assistant["id"], "session_id": session["id"],
        "title": "HTTP canvas", "html": "<p>private</p>"})
    preview = client.get(f"/api/platform/v1/ai/canvases/{canvas['id']}/preview")
    assert preview.status_code == 200
    assert preview.headers["content-type"].startswith("text/html")
    assert "sandbox allow-scripts" in preview.headers["content-security-policy"]
    assert "no-store" in preview.headers["cache-control"]


def test_routine_submits_real_core_turn_and_blocks_revoked_grant(assistant):
    service, store, _, user, _, _, _, session, grant, _ = assistant
    features = service.features
    routine = features.create_routine(user, {"session_id": session["id"], "name": "Core integration",
        "content": "Review current workspace", "cron": "*/5 * * * *", "timezone": "UTC"})
    accepted = features.run_routine(user, routine["id"], "integration-1")
    assert accepted["status"] == "submitted"
    turn = service.get_turn(user, accepted["turn_id"])
    assert turn["mode"] == "task" and turn["status"] == "queued"
    assert store.get("tasks", turn["task_id"], user)["execution_engine"] == "assistant"
    assert features.run_routine(user, routine["id"], "integration-1")["turn_id"] == turn["id"]
    store.update("grants", grant["id"], user, {"revoked": True})
    rejected = features.run_routine(user, routine["id"], "integration-2")
    assert rejected["status"] == "blocked"
    assert len(store.list("assistant_turns", user)) == 1


def test_context_is_bounded_and_rechecks_current_memory_source(feature_env):
    service, features, user, _, profile, session = feature_env
    source_session = service.store.create("assistant_sessions", {"assistant_id": profile["id"]}, user)
    memory = features.create_memory(user, {"assistant_id": profile["id"], "session_id": session["id"],
        "content": "Private source evidence", "source": {"kind": "manual", "session_id": source_session["id"]}})
    draft = features.create_skill(user, {"assistant_id": profile["id"], "name": "Draft", "content": "unpublished"})
    context = features.context(user, profile["id"], session["id"])
    assert context["memories"][0]["id"] == memory["id"]
    assert context["skills"] == []
    draft = features.add_skill_version(user, draft["id"], {"version": draft["version"], "content": "Published procedure",
        "evaluation": {"passed": True, "evidence": "Human reviewed procedure"}})
    features.publish_skill(user, draft["id"], {"version": draft["version"], "target_version_id": draft["active_version_id"]})
    assert features.context(user, profile["id"], session["id"])["skills"][0]["content"] == "Published procedure"
    service.store.update("assistant_sessions", source_session["id"], user, {"revoked": True})
    assert features.list_memories(user) == []
    assert features.context(user, profile["id"], session["id"])["memories"] == []


def test_corrected_memory_history_omits_sources_no_longer_authorized(feature_env):
    service, features, user, _, profile, session = feature_env
    origin = service.store.create("assistant_sessions", {"assistant_id": profile["id"]}, user)
    memory = features.create_memory(user, {"assistant_id": profile["id"], "session_id": session["id"],
        "content": "Old private source", "source": {"kind": "manual", "session_id": origin["id"]}})
    features.update_memory(user, memory["id"], {"version": 1, "content": "New independent note",
        "source": {"kind": "manual", "session_id": session["id"]}})
    service.store.update("assistant_sessions", origin["id"], user, {"revoked": True})
    current = features.list_memories(user)[0]
    assert current["content"] == "New independent note" and current["history"] == []


def test_context_refs_preserve_original_source_after_memory_correction(feature_env):
    service, features, user, _, profile, session = feature_env
    origin = service.store.create("assistant_sessions", {"assistant_id": profile["id"]}, user)
    memory = features.create_memory(user, {"assistant_id": profile["id"], "session_id": session["id"],
        "content": "Originally private evidence", "source": {"kind": "manual", "session_id": origin["id"]}})
    refs = features.source_refs(features.context(user, profile["id"], session["id"]))
    assert features.validate_context_sources(user, refs) is True
    features.update_memory(user, memory["id"], {"version": 1, "content": "Independent correction",
        "source": {"kind": "manual", "session_id": session["id"]}})
    assert features.validate_context_sources(user, refs) is True
    service.store.update("assistant_sessions", origin["id"], user, {"revoked": True})
    with pytest.raises(AccessError):
        features.validate_context_sources(user, refs)
    assert features.context(user, profile["id"], session["id"])["memories"][0]["content"] == "Independent correction"


def test_context_refs_allow_new_skill_versions_but_reject_unpublication(feature_env):
    _, features, user, _, profile, session = feature_env
    skill = features.create_skill(user, {"assistant_id": profile["id"], "name": "Procedure", "content": "Draft"})
    skill = features.add_skill_version(user, skill["id"], {"version": 1, "content": "Published one",
        "evaluation": {"passed": True, "evidence": "Manual case review"}})
    skill = features.publish_skill(user, skill["id"], {"version": skill["version"], "target_version_id": skill["active_version_id"]})
    refs = features.source_refs(features.context(user, profile["id"], session["id"]))
    assert features.validate_context_sources(user, refs)
    skill = features.add_skill_version(user, skill["id"], {"version": skill["version"], "content": "Published two",
        "evaluation": {"passed": True, "evidence": "Second manual case review"}})
    skill = features.publish_skill(user, skill["id"], {"version": skill["version"], "target_version_id": skill["active_version_id"]})
    assert features.validate_context_sources(user, refs)
    features.rollback_skill(user, skill["id"], {"version": skill["version"], "target_version_id": skill["versions"][0]["id"]})
    with pytest.raises(AccessError):
        features.validate_context_sources(user, refs)
