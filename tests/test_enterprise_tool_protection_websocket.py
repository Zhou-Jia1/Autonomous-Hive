import asyncio
import json
import socket
import threading
import time
import uuid
from contextlib import suppress

import pytest
import uvicorn
import websockets
from fastapi import FastAPI
from test_enterprise_tool_delegations import bridge_case as bridge_fixture
from test_enterprise_tool_delegations import decimal_case as decimal_fixture
from test_enterprise_tool_delegations import decimal_pg_url as postgres_fixture

from hive.auth import Auth, SecretVault
from hive.enterprise.permissions import AccessPolicy
from hive.protocol import HiveSession, install_protocol_routes
from hive.runtime import Runtime

bridge_case = bridge_fixture
decimal_case = decimal_fixture
decimal_pg_url = postgres_fixture


def test_hidden_mission_agent_detail_cannot_borrow_another_visible_focus(bridge_case):
    c = bridge_case
    auth = Auth(c.store)
    other,_ = auth.register(uuid.uuid4().hex+"@agent-source.test","agent source password","其他私有任务所有者",
                            invite_token=auth.invite(c.user))
    hidden = c.store.create("tasks",{"title":"HIDDEN-private-root","goal":"HIDDEN-source","mode":"colony",
                                     "status":"running"},other)
    runtime = Runtime(c.store,SecretVault(c.store.data_dir),c.store.data_dir)
    runtime.colony_engine.colony.ensure(c.user.tenant_id,c.user.user_id)
    session = HiveSession(None,c.store,runtime,auth,time.time())
    session.principal = c.user
    session.snapshot()
    agent = runtime.colony_engine.colony.roster(c.user.tenant_id)[0]
    c.store.system_mutate("agents",agent["id"],c.user.tenant_id,lambda current:{
        "mission_id":hidden["id"],"focus_id":c.task["id"],"state":"acting","detail":"HIDDEN-private-command"})
    frames = session.refresh_agent(agent["id"],time.time())
    assert "HIDDEN" not in json.dumps(frames,ensure_ascii=False)
    assert all(frame["data"].get("taskId") is None for frame in frames)
    projected = session.project_agent(c.store.system_get("agents",agent["id"],c.user.tenant_id))
    assert projected.get("taskId") is None and projected["projection_restricted"] is True


@pytest.mark.asyncio
@pytest.mark.parametrize("revocation",["field","delegation","identity"])
async def test_real_socket_queued_frame_rechecks_after_send_lock_and_replaces_client_cache(bridge_case,monkeypatch,revocation):
    """Actual TCP WebSocket and actual send method, no mocked socket transport."""
    c = bridge_case
    auth = Auth(c.store)
    _, token = auth.login("decimal@test.example","decimal test password")
    c.store.update("tasks",c.task["id"],c.user,{"title":"HIDDEN-queued-private-mission"})
    runtime = Runtime(c.store,SecretVault(c.store.data_dir),c.store.data_dir)
    roster = runtime.colony_engine.colony.ensure(c.user.tenant_id,c.user.user_id)
    private_agent = c.store.system_mutate("agents",roster[0]["id"],c.user.tenant_id,lambda current:{
        "mission_id":c.task["id"],"focus_id":None,"state":"acting","name":"HIDDEN-agent-name",
        "detail":"HIDDEN-agent-initial","model":"HIDDEN-private-model","gene":{"data":"HIDDEN-gene"}})
    state = {}
    ready = threading.Event()

    class ControlledSession(HiveSession):
        async def pump(self):
            # Pause only the producer, so every post-snapshot outbound frame in
            # this controlled test must traverse the real base send path below.
            self.test_stop = asyncio.Event()
            state.update(session=self,loop=asyncio.get_running_loop())
            ready.set()
            await self.test_stop.wait()

    import hive.protocol
    monkeypatch.setattr(hive.protocol,"HiveSession",ControlledSession)
    app = FastAPI()
    install_protocol_routes(app,c.store,runtime,auth)
    with socket.socket() as listener:
        listener.bind(("127.0.0.1",0))
        port = listener.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(app,host="127.0.0.1",port=port,log_level="warning",ws="websockets"))
    thread = threading.Thread(target=server.run,daemon=True)
    thread.start()
    deadline = time.monotonic()+10
    while not server.started and time.monotonic()<deadline:
        await asyncio.sleep(.01)
    assert server.started
    try:
        async with websockets.connect(f"ws://127.0.0.1:{port}/api/hive/ws") as client:
            await client.send(json.dumps({"v":1,"type":"hello","data":{"token":token}}))
            initial = json.loads(await asyncio.wait_for(client.recv(),10))
            assert initial["type"] == "cluster.snapshot"
            mirror = {task["id"]:task for task in initial["data"]["tasks"]}
            assert c.task["id"] in mirror and "HIDDEN" in json.dumps(initial,ensure_ascii=False)
            assert await asyncio.to_thread(ready.wait,10)
            session, loop = state["session"], state["loop"]
            await asyncio.wrap_future(asyncio.run_coroutine_threadsafe(session.send_lock.acquire(),loop))

            async def queued_send():
                c.store.system_mutate("agents",private_agent["id"],c.user.tenant_id,lambda current:{
                    "state":"thinking","detail":"HIDDEN-queued-agent-state"})
                agent_frames = session.refresh_agent(private_agent["id"],time.time())
                frame = session.event("log",{"level":"info","text":"HIDDEN-queued-business-bytes"})
                state["prepared"] = True
                await session.send([*agent_frames,frame,{"v":1,"type":"command.result","data":{
                    "requestId":"safe-control-ack","ok":True,"ref":c.task["id"]}}])

            pending = asyncio.run_coroutine_threadsafe(queued_send(),loop)
            for _ in range(100):
                if state.get("prepared"):break
                await asyncio.sleep(.01)
            assert state.get("prepared") and not pending.done()
            if revocation == "field":
                AccessPolicy(c.store).save(c.user,"supplier",{"version":0,"actions":{},"fields":{"qualification":{"read":[]}}})
            elif revocation == "delegation":
                c.service.revoke(c.user,c.delegation["id"],1,"真实排队期间撤销")
            else:
                second,_ = auth.register(uuid.uuid4().hex+"@ws-identity.test","websocket identity password","第二管理员",
                                         invite_token=auth.invite(c.user))
                with c.store._transaction() as connection:
                    connection.execute("UPDATE users SET role='admin' WHERE id=?",(second.user_id,))
                auth.set_member_status(c.store.principal(second.user_id),c.user.user_id,
                                       {"enabled":False,"version":0,"reason":"真实排队期间停用"})
            loop.call_soon_threadsafe(session.send_lock.release)
            late = json.loads(await asyncio.wait_for(client.recv(),10))
            assert late["type"] == "cluster.snapshot"
            assert "HIDDEN" not in json.dumps(late,ensure_ascii=False)
            mirror = {task["id"]:task for task in late["data"]["tasks"]}
            assert c.task["id"] not in mirror and c.task["id"] not in session.missions
            await asyncio.wait_for(asyncio.wrap_future(pending),10)
            if revocation == "identity":
                denial = json.loads(await asyncio.wait_for(client.recv(),10))
                assert denial["type"] == "error" and "HIDDEN" not in json.dumps(denial)
                with pytest.raises(websockets.ConnectionClosed):await client.recv()
            else:
                # poll also independently clears a cache with no visible task
                # revocation event; use the actual principal/current Store gate.
                assert c.task["id"] not in session.missions
                acknowledgement = json.loads(await asyncio.wait_for(client.recv(),10))
                assert acknowledgement["type"] == "command.result" and acknowledgement["data"]["ok"] is True
                assert "HIDDEN" not in json.dumps(acknowledgement)
    finally:
        if state.get("session") and hasattr(state["session"],"test_stop"):
            with suppress(RuntimeError):state["loop"].call_soon_threadsafe(state["session"].test_stop.set)
        server.should_exit = True
        await asyncio.to_thread(thread.join,10)
        assert not thread.is_alive()
