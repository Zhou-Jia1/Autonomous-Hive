"""Persistent assistant authority, idempotency and session-event contracts."""

import pytest

from hive.assistant.service import AssistantService
from hive.auth import Auth, SecretVault
from hive.models import GrantCreate, ProviderCreate
from hive.runtime import Runtime
from hive.store import AccessError, ConflictError, NotFoundError, Store


@pytest.fixture
def assistant(tmp_path):
    store = Store(tmp_path)
    auth = Auth(store)
    user, _ = auth.register("assistant@test.example", "assistant test password", "助理用户")
    other, _ = auth.register("other@test.example", "assistant test password", "其他团队")
    peer, _ = auth.register(
        "peer@test.example", "assistant test password", "同团队", invite_token=auth.invite(user)
    )
    vault = SecretVault(tmp_path)
    runtime = Runtime(store, vault, tmp_path)
    service = AssistantService(runtime)
    grant = store.create(
        "grants",
        GrantCreate(name="日常工作", tools=["files.read", "files.write", "json.query"]).model_dump(),
        user,
    )
    provider = store.create(
        "providers",
        {
            **ProviderCreate(name="本地测试", model="fixture").model_dump(),
            "api_key": vault.seal("fixture-secret"),
        },
        user,
    )
    profile = service.create_assistant(
        user,
        {
            "name": "我的助理",
            "instructions": "根据证据工作",
            "provider_id": provider["id"],
            "grant_id": grant["id"],
        },
    )
    session = service.create_session(user, {"assistant_id": profile["id"]})
    return service, store, runtime, user, other, peer, profile, session, grant, provider


def test_turn_submission_is_atomic_and_replays_the_same_task(assistant):
    service, store, _, user, _, _, _, session, _, _ = assistant
    first = service.submit_turn(user, session["id"], {"content": "查看当前工作"}, "request-1")
    again = service.submit_turn(user, session["id"], {"content": "查看当前工作"}, "request-1")
    assert first["turn"]["id"] == again["turn"]["id"]
    assert first["task_id"] == again["task_id"]
    assert len(store.query("assistant_turns", user)) == 1
    assert len(service.detail(user, session["id"])["messages"]) == 2
    with pytest.raises(ConflictError):
        service.submit_turn(user, session["id"], {"content": "另一输入"}, "request-1")


def test_private_conversations_and_events_reject_peers_and_other_tenants(assistant):
    service, _, _, user, other, peer, _, session, _, _ = assistant
    service.submit_turn(user, session["id"], {"content": "私人内容"}, "private")
    for stranger in (other, peer):
        with pytest.raises((AccessError, NotFoundError)):
            service.detail(stranger, session["id"])
        with pytest.raises((AccessError, NotFoundError)):
            service.events(stranger, session["id"])


def test_stream_snapshot_and_cursor_are_consistent(assistant):
    service, _, _, user, _, _, _, session, _, _ = assistant
    created = service.submit_turn(user, session["id"], {"content": "你好"}, "stream")
    service.append_text(user, created["turn"]["id"], "第一段")
    detail = service.detail(user, session["id"])
    assert detail["messages"][-1]["content"] == "第一段"
    assert not service.events(user, session["id"], after=detail["event_cursor"])["items"]
    service.append_text(user, created["turn"]["id"], "第二段")
    later = service.events(user, session["id"], after=detail["event_cursor"])
    assert [e["payload"]["text"] for e in later["items"] if e["event_type"] == "assistant.text_delta"] == [
        "第二段"
    ]


def test_new_turns_do_not_use_a_revoked_grant(assistant):
    service, store, _, user, _, _, _, session, grant, _ = assistant
    store.update("grants", grant["id"], user, {"revoked": True})
    with pytest.raises(AccessError):
        service.submit_turn(user, session["id"], {"content": "不能执行"}, "revoked")
    assert not store.query("assistant_turns", user)


def test_assistant_versions_and_running_snapshot_are_separate(assistant):
    service, _, _, user, _, _, profile, session, _, _ = assistant
    created = service.submit_turn(user, session["id"], {"content": "使用旧版本"}, "snapshot")
    service.update_assistant(
        user, profile["id"], {"version": profile["version"], "instructions": "新版本规则"}
    )
    turn = service.get_turn(user, created["turn"]["id"])
    assert turn["assistant_snapshot"]["instructions"] == "根据证据工作"
    with pytest.raises(ConflictError):
        service.update_assistant(user, profile["id"], {"version": profile["version"], "name": "过期更新"})
