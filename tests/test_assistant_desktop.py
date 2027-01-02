"""Desktop authority tests plus opt-in real, nonbillable Linux acceptance."""
from __future__ import annotations

import base64
import json
import os
import socket
import threading
import time
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from test_assistant_service import assistant as _assistant

from hive.assistant.desktop import (
    ACTIONS,
    DESKTOPS,
    AssistantDesktop,
    DesktopUnavailable,
    DockerDesktopDriver,
)
from hive.assistant.desktop_api import BASE, install_desktop_routes
from hive.auth import Auth
from hive.store import AccessError, ConflictError, NotFoundError

assistant = _assistant


class FakeDriver:
    """Deterministic transport only; identities, grants and state use the real Store."""
    def __init__(self):
        self.containers, self.jobs, self.removed = {}, {}, []
        self.slow = False

    def available(self):
        return True, None

    def create(self, row, workspace, token, instance):
        self.containers[row["container_name"]] = {"Config": {"Labels": {
            "hive.assistant.desktop": row["id"], "hive.assistant.instance": instance,
            "hive.assistant.tenant": row["tenant_id"], "hive.assistant.owner": row["owner_id"]}},
            "State": {"Running": True}, "NetworkSettings": {"Ports": {str(p) + "/tcp": [{"HostPort": str(p)}] for p in (8765, 5900, 5901)}}}
        return self.inspect(row["container_name"])

    def inspect(self, name):
        return self.containers.get(name)

    def remove(self, name):
        self.removed.append(name)
        del self.containers[name]

    def request(self, row, token, path, body=None, **kwargs):
        if path == "/health":
            return {"ready": True, "uid": 10001, "capabilities": sorted(ACTIONS)}
        if path == "/policy":
            return {"applied": True}
        if path == "/execute":
            self.jobs[body["id"]] = {"id": body["id"], "status": "running" if self.slow else "succeeded", "result": {"exit_code": 0, "output": "container result"}}
            return {"id": body["id"]}
        if path.startswith("/jobs/"):
            return self.jobs[path.split("/")[-1]]
        if path.startswith("/cancel/"):
            self.jobs[path.split("/")[-1]]["status"] = "cancelled"
            return {"cancelled": True}
        raise AssertionError(path)


@pytest.fixture
def desktop(assistant):
    service, store, _, user, _, _, _, session, grant, _ = assistant
    store.update("grants", grant["id"], user, {"tools": ["assistant.desktop", "assistant.desktop.terminal"], "domains": ["example.com"]})
    manager = AssistantDesktop(service, driver=FakeDriver())
    try:
        row = manager.create(user, {"session_id": session["id"]}, "fixture-desktop")
        yield manager, row, assistant
    finally:
        manager.shutdown()


def test_docker_disconnect_is_not_reported_as_successful_container_cleanup(monkeypatch):
    driver = DockerDesktopDriver()
    def disconnected(*args, **kwargs):
        raise DesktopUnavailable("Cannot connect to Docker daemon")
    monkeypatch.setattr(driver, "cli", disconnected)
    with pytest.raises(DesktopUnavailable):
        driver.inspect("fixture")
    def absent(*args, **kwargs):
        raise DesktopUnavailable("Error: No such object: fixture")
    monkeypatch.setattr(driver, "cli", absent)
    assert driver.inspect("fixture") is None


def test_current_owner_session_grant_and_actual_capabilities(desktop):
    manager, row, env = desktop
    _, store, _, user, other, peer, _, session, grant, _ = env
    assert row["status"] == "running" and "terminal.exec" in row["capabilities"]
    assert manager.create(user, {"session_id": session["id"]}, "fixture-desktop")["id"] == row["id"]
    for stranger in (other, peer):
        assert manager.list(stranger)["items"] == []
        with pytest.raises((AccessError, NotFoundError)):
            manager.get(stranger, row["id"])
        with pytest.raises((AccessError, NotFoundError)):
            manager.command(stranger, row["id"], {"action": "terminal.exec", "arguments": {"command": "id"}}, "steal")
    receipt = manager.command(user, row["id"], {"action": "terminal.exec", "arguments": {"command": "id"}}, "cmd")
    assert receipt["status"] == "succeeded" and receipt["result"]["output"] == "container result"
    assert manager.command(user, row["id"], {"action": "terminal.exec", "arguments": {"command": "id"}}, "cmd") == receipt
    with pytest.raises(ConflictError):
        manager.command(user, row["id"], {"action": "terminal.exec", "arguments": {"command": "false"}}, "cmd")
    store.update("grants", grant["id"], user, {"revoked": True})
    with pytest.raises(AccessError):
        manager.command(user, row["id"], {"action": "screen.capture"}, "revoked")
    deadline = time.monotonic() + 4
    while store.system_get(DESKTOPS, row["id"], user.tenant_id)["status"] != "revoked" and time.monotonic() < deadline:
        time.sleep(.05)
    assert not manager.driver.containers
    assert store.system_get(DESKTOPS, row["id"], user.tenant_id)["status"] == "revoked"


def test_explicit_terminal_authority_and_gui_input_are_not_inferred(assistant):
    service, store, _, user, _, _, _, session, grant, _ = assistant
    store.update("grants", grant["id"], user, {"tools": ["assistant.desktop"]})
    manager = AssistantDesktop(service, driver=FakeDriver())
    try:
        row = manager.create(user, {"session_id": session["id"]}, "limited")
        assert "browser.navigate" in row["capabilities"]
        assert "terminal.exec" not in row["capabilities"] and "desktop.type" not in row["capabilities"]
        for action, arguments in (("terminal.exec", {"command": "id"}), ("desktop.key", {"key": "Return"})):
            with pytest.raises(AccessError):
                manager.command(user, row["id"], {"action": action, "arguments": arguments}, action)
        with pytest.raises(AccessError):
            manager.takeover(user, row["id"], {}, "takeover")
    finally:
        manager.shutdown()


def test_human_takeover_cancels_input_and_release_revokes_stream_capability(desktop):
    manager, row, env = desktop
    user = env[3]
    manager.driver.slow = True
    receipts = []
    worker = threading.Thread(target=lambda: receipts.append(manager.command(user, row["id"],
        {"action": "terminal.exec", "arguments": {"command": "sleep 30"}}, "slow")))
    worker.start()
    deadline = time.monotonic() + 3
    while not manager.driver.jobs and time.monotonic() < deadline:
        time.sleep(.01)
    lease = manager.takeover(user, row["id"], {}, "human")
    worker.join(timeout=3)
    assert not worker.is_alive() and receipts[0]["status"] == "cancelled"
    assert next(iter(manager.driver.jobs.values()))["status"] == "cancelled"
    with pytest.raises(ConflictError):
        manager.command(user, row["id"], {"action": "desktop.type", "arguments": {"text": "automated"}}, "denied")
    view = manager.view(user, row["id"])
    token = parse_qs(urlsplit(view["url"]).query)["token"][0]
    assert manager.channel(user, row["id"], token)[1]["lease_id"] == lease["id"]
    manager.release(user, row["id"], lease["id"])
    with pytest.raises(ConflictError):
        manager.channel(user, row["id"], token)


def test_close_is_owner_only_and_never_removes_unrelated_container(desktop):
    manager, row, env = desktop
    _, store, _, user, _, peer, _, _, grant, _ = env
    saved = store.get(DESKTOPS, row["id"], user)
    manager.driver.containers["unrelated"] = {"preserved": True}
    with pytest.raises((AccessError, NotFoundError)):
        manager.close(peer, row["id"])
    # Ownership labels are checked before deletion, including background cleanup.
    manager.driver.containers[saved["container_name"]]["Config"]["Labels"]["hive.assistant.owner"] = "someone-else"
    result = manager.close(user, row["id"])
    assert result["status"] == "revoked" and manager.driver.removed == []
    assert "unrelated" in manager.driver.containers
    manager.driver.containers[saved["container_name"]]["Config"]["Labels"]["hive.assistant.owner"] = user.user_id
    store.update("grants", grant["id"], user, {"revoked": True})
    assert manager.close(user, row["id"])["status"] == "closed"
    assert list(manager.driver.containers) == ["unrelated"]


def test_bound_task_stop_and_profile_disable_reject_new_channels(desktop):
    manager, row, env = desktop
    service, store, _, user, _, _, profile, session, _, _ = env
    turn = service.submit_turn(user, session["id"], {"content": "nonbillable fixture"}, "task")
    manager.close(user, row["id"])
    row = manager.create(user, {"session_id": session["id"], "task_id": turn["task_id"]}, "bound-task")
    view = manager.view(user, row["id"])
    token = parse_qs(urlsplit(view["url"]).query)["token"][0]
    store.update("tasks", turn["task_id"], user, {"status": "cancelled"})
    with pytest.raises(AccessError):
        manager.channel(user, row["id"], token)
    manager.close(user, row["id"])
    service.update_assistant(user, profile["id"], {"version": profile["version"], "enabled": False})
    with pytest.raises(AccessError):
        manager.view(user, row["id"])


def test_browser_reuses_domain_and_public_dns_authority(desktop):
    manager, row, env = desktop
    service, _, _, user, *_ = env
    calls = []
    async def checked(host, port, allow_private=False):
        calls.append((host, port, allow_private))
        return "93.184.216.34"
    service.runtime.tools.checked_ip = checked
    denied = manager.command(user, row["id"], {"action": "browser.navigate", "arguments": {"url": "http://127.0.0.1"}}, "private")
    assert denied["status"] == "cancelled" and calls == []
    good = manager.command(user, row["id"], {"action": "browser.navigate", "arguments": {"url": "https://example.com"}}, "public")
    assert good["status"] == "succeeded" and calls == [("example.com", 443, False)]
    for url in ("file:///etc/passwd", "https://user:pass@example.com", "https://example.com:9222"):
        receipt = manager.command(user, row["id"], {"action": "browser.navigate", "arguments": {"url": url}}, url)
        assert receipt["status"] == "failed"


def test_member_disable_denies_existing_view_and_stops_owned_container(desktop):
    manager, row, env = desktop
    _, store, _, user, _, peer, *_ = env
    view = manager.view(user, row["id"])
    token = parse_qs(urlsplit(view["url"]).query)["token"][0]
    with store._transaction() as c:
        c.execute("UPDATE users SET role='admin' WHERE id=?", (peer.user_id,))
    administrator = store.principal(peer.user_id)
    Auth(store).set_member_status(administrator, user.user_id, {"enabled": False, "version": 0, "reason": "desktop fixture"})
    with pytest.raises(AccessError):
        manager.channel(user, row["id"], token)
    deadline = time.monotonic() + 4
    while store.system_get(DESKTOPS, row["id"], user.tenant_id)["status"] != "revoked" and time.monotonic() < deadline:
        time.sleep(.05)
    assert not manager.driver.containers


def test_profile_terminal_removal_revokes_active_control_capability(desktop):
    manager, row, env = desktop
    service, _, _, user, _, _, profile, *_ = env
    manager.takeover(user, row["id"], {}, "profile-human")
    view = manager.view(user, row["id"])
    token = parse_qs(urlsplit(view["url"]).query)["token"][0]
    service.update_assistant(user, profile["id"], {"version": profile["version"], "tools": ["assistant.desktop"]})
    assert "terminal.exec" not in manager.get(user, row["id"])["capabilities"]
    with pytest.raises(AccessError):
        manager.channel(user, row["id"], token)


def test_http_contract_login_required_and_capability_bound_to_owner(desktop):
    manager, row, env = desktop
    service, store, _, _user, _, _peer, _, _, _, _ = env
    service.desktops = manager
    auth = Auth(store)
    _, login = auth.login("assistant@test.example", "assistant test password")
    def principal(request):
        try:
            return auth.authenticate(request.cookies.get("hive_session", ""))
        except AccessError:
            raise HTTPException(401)
    app = FastAPI()
    install_desktop_routes(app, service, principal)
    with TestClient(app) as client:
        assert client.get(BASE).status_code == 401
        client.cookies.set("hive_session", login)
        assert client.get(BASE).status_code == 200
        headers = {"Origin": "http://testserver", "Idempotency-Key": "view"}
        response = client.post(BASE + "/" + row["id"] + "/view", headers=headers)
        assert response.status_code == 200
        url = response.json()["url"]
        viewer = client.get(url)
        assert viewer.status_code == 200 and "RFB" in viewer.text
        assert "frame-ancestors 'self'" in viewer.headers["content-security-policy"]
        auth.logout(login)
        assert client.get(url).status_code == 401


@pytest.mark.skipif(os.environ.get("HIVE_TEST_REAL_DESKTOP") != "1", reason="Opt-in real local Docker desktop fixture")
def test_real_docker_browser_terminal_screen_viewer_revoke_and_cleanup(assistant):
    service, store, _, user, _, peer, _, session, grant, _ = assistant
    store.update("grants", grant["id"], user, {"tools": ["assistant.desktop", "assistant.desktop.terminal"], "domains": ["example.com"]})
    driver = DockerDesktopDriver()
    before = set(driver.cli("ps", "--quiet", "--no-trunc").splitlines())
    manager = AssistantDesktop(service, driver=driver)
    saved = None
    try:
        desktop = manager.create(user, {"session_id": session["id"]}, "real-local-desktop")
        saved = store.get(DESKTOPS, desktop["id"], user)
        assert desktop["status"] == "running"
        info = driver.inspect(saved["container_name"])
        assert info["Config"]["User"] == "10001:10001"
        assert info["HostConfig"]["ReadonlyRootfs"] and info["HostConfig"]["CapDrop"] == ["ALL"]
        assert info["HostConfig"]["PidsLimit"] == 256 and info["HostConfig"]["Memory"] == 1536 * 1024 * 1024
        assert len([mount for mount in info["Mounts"] if mount["Type"] == "bind"]) == 1
        assert all(binding["HostIp"] == "127.0.0.1" for bindings in info["NetworkSettings"]["Ports"].values() for binding in bindings)
        command = {"action": "terminal.exec", "arguments": {"command": "id -u; printf 'actual-container-result' > /workspace/receipt.txt; cat /workspace/receipt.txt; test ! -S /var/run/docker.sock"}}
        receipt = manager.command(user, desktop["id"], command, "real-terminal")
        assert receipt["status"] == "succeeded", receipt
        assert "10001" in receipt["result"]["output"] and "actual-container-result" in receipt["result"]["output"]
        assert (manager._workspace(saved) / "receipt.txt").read_text() == "actual-container-result"
        browser = manager.command(user, desktop["id"], {"action": "browser.navigate", "arguments": {"url": "https://example.com"}}, "real-browser")
        assert browser["status"] == "succeeded", browser
        state = manager.command(user, desktop["id"], {"action": "browser.state"}, "real-state")
        assert "Example Domain" in state["result"]["title"], state
        stale = manager._request(saved, "/policy", {"domains": ["example.com"], "pins": {},
            "expires_at": time.time() + 5, "policy_version": saved["version"]})
        assert stale["applied"] is False
        screen = manager.command(user, desktop["id"], {"action": "screen.capture"}, "real-screen")
        assert screen["status"] == "succeeded", screen
        png = base64.b64decode(screen["result"]["data_base64"])
        assert png.startswith(b"\x89PNG\r\n\x1a\n") and len(png) > 10000
        (Path(service.data_dir) / "actual-desktop.png").write_bytes(png)
        view = manager.view(user, desktop["id"])
        token = parse_qs(urlsplit(view["url"]).query)["token"][0]
        assert manager.channel(user, desktop["id"], token)[1]["lease_id"] is None
        js, mime = manager.asset(user, desktop["id"], token, "core/rfb.js")
        assert b"class RFB" in js and "javascript" in mime
        # A real VNC protocol greeting, not a metadata stub.
        with socket.create_connection(("127.0.0.1", saved["view_port"]), timeout=5) as connection:
            assert connection.recv(12).startswith(b"RFB 003.")
        # Run the actual authenticated HTTP viewer and binary WebSocket bridge.
        # Logout is checked during an already-open live channel, not only on connect.
        service.desktops = manager
        auth = Auth(store)
        _, login = auth.login("assistant@test.example", "assistant test password")
        def principal(request):
            try:
                return auth.authenticate(request.cookies.get("hive_session", ""))
            except AccessError:
                raise HTTPException(401) from None
        app = FastAPI()
        install_desktop_routes(app, service, principal)
        with TestClient(app) as client:
            client.cookies.set("hive_session", login)
            page = client.get(view["url"])
            assert page.status_code == 200
            assert client.get(BASE + "/" + desktop["id"] + "/assets/core/rfb.js").status_code == 200
            with client.websocket_connect(BASE + "/" + desktop["id"] + "/stream", headers={"Origin": "http://testserver"}, subprotocols=["binary"]) as channel:
                assert channel.receive_bytes().startswith(b"RFB 003.")
                auth.logout(login)
                from starlette.websockets import WebSocketDisconnect
                with pytest.raises(WebSocketDisconnect):
                    channel.receive_bytes()
        running = []
        worker = threading.Thread(target=lambda: running.append(manager.command(user, desktop["id"], {
            "action": "terminal.exec", "arguments": {"command": "printf started > /workspace/long-start.txt; sleep 20; printf forbidden > /workspace/overlap.txt"}}, "real-long-command")))
        worker.start()
        deadline = time.monotonic() + 5
        while not (manager._workspace(saved) / "long-start.txt").exists() and time.monotonic() < deadline:
            time.sleep(.05)
        assert (manager._workspace(saved) / "long-start.txt").exists()
        lease = manager.takeover(user, desktop["id"], {}, "real-human")
        worker.join(timeout=5)
        assert not worker.is_alive() and running[0]["status"] == "cancelled", running
        assert lease["state"] == "active" and not (manager._workspace(saved) / "overlap.txt").exists()
        blocked = False
        try:
            manager.command(user, desktop["id"], {"action": "desktop.type", "arguments": {"text": "blocked"}}, "auto-blocked")
        except ConflictError:
            blocked = True
        assert blocked
        typed = manager.command(user, desktop["id"], {"action": "desktop.key", "arguments": {"key": "Escape"}, "lease_id": lease["id"]}, "human-key")
        assert typed["status"] == "succeeded"
        manager.release(user, desktop["id"], lease["id"])
        with pytest.raises((AccessError, NotFoundError)):
            manager.get(peer, desktop["id"])
        store.update("grants", grant["id"], user, {"revoked": True})
        with pytest.raises(AccessError):
            manager.channel(user, desktop["id"], token)
        deadline = time.monotonic() + 8
        while driver.inspect(saved["container_name"]) and time.monotonic() < deadline:
            time.sleep(.2)
        assert driver.inspect(saved["container_name"]) is None
        evidence = {"desktop_id": desktop["id"], "container_name": saved["container_name"],
            "image": driver.image, "image_id": info["Image"], "terminal_status": receipt["status"], "browser_title": state["result"]["title"],
            "screenshot_bytes": len(png), "actual_vnc": True, "authenticated_websocket_logout_closed": True,
            "human_takeover_cancelled_real_terminal": True, "revoked_cleanup": True}
        (Path(service.data_dir) / "desktop-acceptance.json").write_text(json.dumps(evidence, indent=2), encoding="utf-8")
    finally:
        manager.shutdown()
    assert before <= set(driver.cli("ps", "--quiet", "--no-trunc").splitlines())
    assert not saved or driver.inspect(saved["container_name"]) is None
