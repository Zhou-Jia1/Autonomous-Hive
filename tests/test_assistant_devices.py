import pytest
from test_assistant_features import feature_env as _feature_env

from hive.assistant.devices import DeviceManager, execute_local_command
from hive.store import AccessError, ConflictError

feature_env = _feature_env


def test_binding_poll_safe_command_ack_and_revoke(feature_env, tmp_path):
    service, _, user, other, _, session = feature_env
    devices = DeviceManager(service)
    registration = devices.register(user, {"name": "Fixture", "capabilities": ["diagnostics"]})
    device, token = registration["device"], registration["token"]
    assert "token_hash" not in device and device["online"] is False
    assert devices.list(other) == []
    poll = devices.poll(device["id"], token, {"capabilities": ["diagnostics"]})
    assert poll["commands"] == []
    device = devices.list(user)[0]
    lease = devices.acquire_lease(user, device["id"], {"holder": "automation", "ttl_seconds": 60, "version": device["version"]})
    command = devices.enqueue(user, device["id"], {"session_id": session["id"], "lease_id": lease["id"],
        "action": "diagnostics.echo", "arguments": {"text": "actual execution"}})
    delivery = devices.poll(device["id"], token, {"capabilities": ["diagnostics"]})["commands"][0]
    result = execute_local_command(delivery, tmp_path)
    assert result == {"text": "actual execution"}
    devices.acknowledge(device["id"], token, command["id"], {"delivery_token": delivery["delivery_token"], "status": "succeeded", "result": result})
    assert devices.commands(user, device["id"])[0]["result"] == result
    with pytest.raises(ValueError):
        execute_local_command({"action": "terminal.exec", "arguments": {"command": "whoami"}}, tmp_path)
    devices.revoke(user, device["id"], devices.list(user)[0]["version"])
    with pytest.raises(AccessError):
        devices.poll(device["id"], token, {"capabilities": ["diagnostics"]})


def test_human_lease_preempts_automation_and_path_escape(feature_env, tmp_path):
    service, _, user, _, _, _ = feature_env
    devices = DeviceManager(service)
    registration = devices.register(user, {"name": "Fixture", "capabilities": ["diagnostics"]})
    identifier, token = registration["device"]["id"], registration["token"]
    devices.poll(identifier, token, {"capabilities": ["diagnostics"]})
    automatic = devices.acquire_lease(user, identifier, {"holder": "automation", "ttl_seconds": 60, "version": devices.list(user)[0]["version"]})
    human = devices.acquire_lease(user, identifier, {"holder": "human", "ttl_seconds": 60, "version": devices.list(user)[0]["version"]})
    assert human["id"] != automatic["id"]
    with pytest.raises(ConflictError):
        devices.acquire_lease(user, identifier, {"holder": "automation", "ttl_seconds": 60, "version": devices.list(user)[0]["version"]})
    with pytest.raises((ValueError, AccessError)):
        execute_local_command({"action": "workspace.read", "arguments": {"path": "../vault.key"}}, tmp_path)


def test_human_takeover_denies_delivered_command_execution(feature_env):
    _service, features, user, _, _, session = feature_env
    devices = features.devices
    binding = devices.register(user, {"name": "Fixture"})
    identifier, token = binding["device"]["id"], binding["token"]
    devices.poll(identifier, token, {"capabilities": ["diagnostics"]})
    lease = devices.acquire_lease(user, identifier, {"version": devices.list(user)[0]["version"], "holder": "automation"})
    devices.enqueue(user, identifier, {"session_id": session["id"], "lease_id": lease["id"],
        "action": "diagnostics.echo", "arguments": {"text": "queued"}})
    delivery = devices.poll(identifier, token, {"capabilities": ["diagnostics"]})["commands"][0]
    assert devices.authorize_execution(identifier, token, delivery["id"], delivery["delivery_token"])["authorized"]
    devices.acquire_lease(user, identifier, {"version": devices.list(user)[0]["version"], "holder": "human"})
    with pytest.raises(ConflictError):
        devices.authorize_execution(identifier, token, delivery["id"], delivery["delivery_token"])


def test_local_client_uses_real_http_routes_and_durable_receipt(feature_env, tmp_path):
    import httpx
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from hive.assistant.device_client import DeviceClient
    from hive.assistant.feature_api import install_feature_routes
    service, features, user, _, _, session = feature_env
    app = FastAPI()
    install_feature_routes(app, service, lambda request: user)
    fixture = TestClient(app)
    def route(request):
        response = fixture.request(request.method, str(request.url), headers=dict(request.headers), content=request.content)
        return httpx.Response(response.status_code, headers=response.headers, content=response.content)
    binding = features.devices.register(user, {"name": "HTTP fixture"})
    workspace = tmp_path / "device-workspace"
    workspace.mkdir()
    client = DeviceClient("http://localhost", binding["device"]["id"], binding["token"], workspace,
        transport=httpx.MockTransport(route))
    assert client.once() == []
    identifier = binding["device"]["id"]
    lease = features.devices.acquire_lease(user, identifier, {"version": features.devices.list(user)[0]["version"], "holder": "human"})
    command = features.devices.enqueue(user, identifier, {"session_id": session["id"], "lease_id": lease["id"],
        "action": "diagnostics.echo", "arguments": {"text": "HTTP actual execution"}})
    result = client.once()[0]
    assert result["id"] == command["id"] and result["result"] == {"text": "HTTP actual execution"}
    assert client.once() == []
    assert client.ledger_path.is_file()
    client.close()
