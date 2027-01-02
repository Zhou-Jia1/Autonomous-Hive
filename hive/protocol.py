"""Hive Protocol v1 over WebSocket: the live colony, projected for the Alveary console.

Contract: docs/PROTOCOL.md in the console repository (frames validated by its zod schema).

Projection
* objectives  = root tasks (colony missions and task-tree roots) the viewer can read
* subtasks    = comb cells of colony missions (question / finding / candidate / critique) and
                descendant tasks of task-tree roots, flattened under their root
* agents      = existing colony agents and read-only identities for native tasks
* messages / consensus = the colony's own semantic events (colony.message, colony.consensus.*)
* metrics     = derived from observed colony activity (turn latency, contributions, tokens)

Every read goes through the store's access checks with the viewer's principal, so a viewer
never learns about missions they cannot open. Agent records are team-wide; an agent's
current task is only revealed when the viewer can see it.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import time
from collections import deque
from datetime import datetime
from urllib.parse import urlsplit

from fastapi import WebSocket, WebSocketDisconnect

from hive import native_console
from hive.colony import vote_weight
from hive.comb import CANDIDATE, CRITIQUE, FINDING, QUESTION, quorum_for, tally
from hive.models import TaskCreate
from hive.store import AccessError, ConflictError, NotFoundError

log = logging.getLogger(__name__)

VERSION = 1
POLL_SECONDS = 0.3
AUTH_SECONDS = 1.0
TASK_WINDOW = 5000
AGENT_WINDOW = 2000
TERMINAL = {"completed", "cancelled", "failed"}
CELL_CASTE = {QUESTION: "scout", FINDING: "forager", CANDIDATE: "builder", CRITIQUE: "guard"}
CELL_PHASE = {QUESTION: 0, FINDING: 1, CANDIDATE: 2, CRITIQUE: 3}
TREE_PHASE = {"scout": 0, "forager": 1, "builder": 2, "guard": 3, "keeper": 4, "orchestrator": 0}
TASK_LOGS = {
    "worker.fault": {"level": "warn", "text": "工作节点报告执行故障，请在工作空间查看摘要。"},
    "task.help_requested": {"level": "warn", "text": "工作节点请求协助，请在工作空间查看待处理事项。"},
    "task.control": {"level": "info", "text": "操作员已更新任务控制状态。"},
}


class _ScopedFrame(dict):
    """In-process provenance, never added to the wire JSON schema."""
    def __init__(self, value, roots=(), tasks=()):
        super().__init__(value)
        self.authority_roots = tuple(roots)
        self.authority_tasks = tuple(tasks)


class _ScopedFrames(list):
    def __init__(self, frames, roots=(), tasks=()):
        super().__init__(frames)
        self.authority_roots = tuple(roots)
        self.authority_tasks = tuple(tasks)


def ms(value) -> int:
    if value is None:
        return 0
    if isinstance(value, (int, float)):
        return int(value * 1000) if value < 10_000_000_000 else int(value)
    try:
        return int(datetime.fromisoformat(str(value)).timestamp() * 1000)
    except ValueError:
        return 0


def clip(text, size=240) -> str:
    text = " ".join(str(text or "").split())
    return text if len(text) <= size else text[: size - 1] + "…"


def priority_label(value) -> str:
    value = value or 0
    return "high" if value >= 3 else "low" if value <= -3 else "normal"


def origin_allowed(websocket: WebSocket) -> bool:
    """Defend cookie-authenticated sockets against cross-site WebSocket hijacking."""
    origin = websocket.headers.get("origin")
    if not origin:
        return True  # non-browser clients send no Origin; they still need a session
    configured = [item.strip().rstrip("/") for item in os.environ.get("HIVE_ALLOWED_ORIGINS", "").split(",") if item.strip()]
    if configured:
        return origin.rstrip("/") in configured
    host = (urlsplit(origin).hostname or "").lower()
    own = (websocket.headers.get("host") or "").split(":")[0].lower()
    return host in {"localhost", "127.0.0.1", "::1", own}


class HiveSession:
    def __init__(self, websocket: WebSocket, store, runtime, auth, started_at: float):
        self.ws, self.store, self.runtime, self.auth = websocket, store, runtime, auth
        self.engine = getattr(runtime, "colony_engine", None)
        self.colony = getattr(self.engine, "colony", None)
        self.started_at = started_at
        self.principal = None
        self.token = None
        self.seq = 0
        self.cursor = 0
        self.send_lock = asyncio.Lock()
        self.resync = False
        self.closed = False
        self._reset()

    def _reset(self):
        self.missions: dict[str, dict] = {}  # root id -> task doc
        self.tasks: dict[str, dict] = {}  # protocol id -> protocol task
        self.cells: dict[str, dict[str, dict]] = {}  # mission id -> cell id -> cell
        self.agents: dict[str, dict] = {}  # agent doc id -> protocol agent
        self.handles: dict[str, str] = {}  # agent doc id -> handle
        self.turn_started: dict[str, float] = {}
        self.latencies: deque = deque(maxlen=60)
        self.contributions: deque = deque(maxlen=2000)
        self.faults: deque = deque(maxlen=500)
        self.token_samples: deque = deque(maxlen=12)
        self.pending_cells: dict[str, tuple[str | None, int | None]] = {}
        self.pending_tasks: dict[str, int | None] = {}
        self.cell_creations: set[str] = set()
        self.native_tasks: dict[str, dict] = {}
        self._poll_documents = None
        self.source_roots = {}

    # ------------------------------------------------------------------
    # framing
    # ------------------------------------------------------------------

    def event(self, type_, data, *, task_ids=()) -> dict:
        self.seq += 1
        return _ScopedFrame({"v": VERSION, "seq": self.seq, "ts": int(time.time() * 1000),
                             "type": type_, "data": data}, self.missions, (*self.native_tasks, *task_ids))

    async def send(self, frames):
        if not frames:
            return
        roots = set(getattr(frames,"authority_roots",()))
        tasks = set(getattr(frames,"authority_tasks",()))
        for frame in frames:
            roots.update(getattr(frame,"authority_roots",()))
            tasks.update(getattr(frame,"authority_tasks",()))
        async with self.send_lock:
            # A queued frame can outlive its grant while waiting for this lock.
            # Fresh authorization belongs here, immediately before socket send.
            current, authenticated = await asyncio.to_thread(self._reproject_queued, frames, roots, tasks)
            for frame in current:
                await self.ws.send_text(json.dumps(frame, ensure_ascii=False, separators=(",", ":")))
            if not authenticated:
                self.closed = True
                await self.ws.close(4401)

    def _empty_snapshot(self):
        self._reset()
        return self.event("cluster.snapshot", {"cluster":{"id":"unavailable","name":"访问已结束","mode":"live",
            "startedAt":int(self.started_at*1000)}, "agents":[],"tasks":[],"metrics":self.metrics(time.time())})

    def _reproject_queued(self, frames, roots, tasks=()):
        if self.principal is None:
            # Initial protocol errors contain no authenticated business state.
            return [frame for frame in frames if frame.get("type") in {"error","pong"}], True
        try:
            if self.token:
                self.principal = self.auth.authenticate(self.token)
            else:
                from hive.identity import active_principal
                with self.store._connect() as connection:
                    self.principal = active_principal(self.store,connection,self.principal)
            current_tasks = native_console.current_tasks(self.store, self.principal) if tasks else None
            for identifier in {*roots, *tasks}:
                try:
                    self.store.get("tasks",identifier,self.principal)
                    if current_tasks is not None and identifier in tasks and identifier not in current_tasks:
                        raise AccessError("Task generation changed")
                except (AccessError,NotFoundError):
                    acknowledgements = []
                    for frame in frames:
                        if frame.get("type") == "command.result":
                            data = frame.get("data") or {}
                            clean = {key:data[key] for key in ("requestId","ok","ref") if key in data}
                            if "error" in data:
                                clean["error"] = "业务访问状态已变化，请刷新后查看控制结果。"
                            acknowledgements.append({"v":VERSION,"type":"command.result","data":clean})
                        elif frame.get("type") == "pong":
                            acknowledgements.append(frame)
                    return [self.snapshot(),*acknowledgements], True
            return frames, True
        except AccessError:
            return [self._empty_snapshot(), {"v":VERSION,"type":"error",
                    "data":{"code":"unauthorized","message":"访问授权已结束，请重新登录。"}}], False

    async def error(self, code, message):
        await self.send([{"v": VERSION, "type": "error", "data": {"code": code, "message": clip(message)}}])

    async def unauthorized(self, message="Your session ended; sign in again"):
        if self.closed:
            return
        self.closed = True
        with contextlib.suppress(WebSocketDisconnect, RuntimeError):
            await self.error("unauthorized", message)
            await self.ws.close(4401)

    # ------------------------------------------------------------------
    # lifecycle
    # ------------------------------------------------------------------

    async def run(self):
        try:
            raw = await asyncio.wait_for(self.ws.receive_text(), timeout=15)
            hello = json.loads(raw)
            if not isinstance(hello, dict) or hello.get("type") != "hello" or hello.get("v") != VERSION:
                await self.error("bad_hello", f"Expected a protocol v{VERSION} hello frame")
                await self.ws.close(4400)
                return
            self.token = (hello.get("data") or {}).get("token") or self.ws.cookies.get("hive_session")
            try:
                self.principal = await asyncio.to_thread(self.auth.authenticate, self.token or "")
            except AccessError:
                await self.unauthorized("Sign in to the hive to view this colony")
                return
            await self.send([await asyncio.to_thread(self.snapshot)])
            receiver = asyncio.create_task(self.receive())
            try:
                await self.pump()
            finally:
                receiver.cancel()
                with contextlib.suppress(asyncio.CancelledError, Exception):
                    await receiver
        except AccessError:
            await self.unauthorized()
        except (TimeoutError, WebSocketDisconnect, json.JSONDecodeError):
            return
        except RuntimeError:  # socket closed while sending
            return

    async def pump(self):
        last_metrics = last_heartbeat = last_auth = 0.0
        while not self.closed:
            now = time.time()
            if now - last_auth > AUTH_SECONDS:
                try:
                    self.principal = await asyncio.to_thread(self.auth.authenticate, self.token or "")
                except AccessError:
                    await self.unauthorized()
                    return
                last_auth = now
            if self.resync:
                self.resync = False
                await self.send([await asyncio.to_thread(self.snapshot)])
            frames = await asyncio.to_thread(self.poll)
            if now - last_metrics >= 1:
                frames.append(self.event("metrics.sample", self.metrics(now)))
                last_metrics = now
            if now - last_heartbeat >= 6:
                beat = await asyncio.to_thread(self.heartbeat)
                if beat:
                    frames.append(beat)
                last_heartbeat = now
            await self.send(frames)
            await asyncio.sleep(POLL_SECONDS)

    async def receive(self):
        while True:
            raw = await self.ws.receive_text()
            try:
                frame = json.loads(raw)
            except json.JSONDecodeError:
                await self.error("bad_json", "Malformed JSON")
                continue
            if not isinstance(frame, dict) or frame.get("v") != VERSION:
                await self.error("bad_frame", "Unsupported frame")
                continue
            kind = frame.get("type")
            if kind == "ping":
                await self.send([{"v": VERSION, "type": "pong", "t": frame.get("t", 0)}])
            elif kind == "resync":
                self.resync = True
            elif kind == "command" and isinstance(frame.get("data"), dict) and isinstance(frame.get("id"), str):
                try:
                    result = await asyncio.to_thread(self.command, frame["data"])
                except AccessError:
                    await self.unauthorized()
                    return
                await self.send(
                    [{"v": VERSION, "type": "command.result", "data": {"requestId": frame["id"][:64], **result}}]
                )
            elif kind == "hello":
                self.resync = True

    # ------------------------------------------------------------------
    # snapshot
    # ------------------------------------------------------------------

    def snapshot(self) -> dict:
        with self.store.actor_scope(self.principal):
            return self._snapshot()

    def _snapshot(self) -> dict:
        self._reset()
        principal = self.principal
        self.cursor = self.store.event_cursor(principal)
        # Observing work must never bootstrap executable colony agents.
        roster = self.colony.roster(principal.tenant_id) if self.colony is not None else []
        roster_total = len(roster)
        documents = native_console.current_tasks(self.store, principal)
        self.source_roots = native_console.root_ids(documents)
        roots = sorted((row for row in documents.values() if not row.get("parent_id")),
                       key=lambda row: (row["created_at"], row["id"]), reverse=True)
        grouped = {root["id"]: [] for root in roots}
        for row in documents.values():
            if row.get("parent_id"):
                grouped.get(self.source_roots[row["id"]], []).append(row)
        selected, selected_ids = [], set()
        native_count = 0
        roster = roster[:AGENT_WINDOW]
        for root in roots:
            children = sorted(grouped[root["id"]], key=lambda row: (row["created_at"], row["id"]))
            for row in [root, *children]:
                native = row.get("mode") != "colony"
                if len(selected) >= TASK_WINDOW or (native and native_count + len(roster) >= AGENT_WINDOW):
                    continue
                if row is not root and root["id"] not in selected_ids:
                    continue
                selected.append(row)
                selected_ids.add(row["id"])
                native_count += int(native)
        roots = [row for row in selected if not row.get("parent_id")]
        for root in roots:
            self.missions[root["id"]] = root
        tasks = []
        for root in roots:
            projected = self.project_task(root)
            if projected:
                tasks.append(projected)
        colony_roots = [root["id"] for root in roots if root.get("mode") == "colony"]
        for task in selected:
            if task.get("parent_id"):
                projected = self.project_task(task)
                if projected:
                    tasks.append(projected)
        cell_total = 0
        all_colony_roots = {row["id"] for row in documents.values()
                            if not row.get("parent_id") and row.get("mode") == "colony"}
        if all_colony_roots:
            from types import SimpleNamespace

            from hive.work_screen import WorkScreen
            with self.store._read_snapshot() as connection:
                scanner = WorkScreen(SimpleNamespace(store=self.store))
                cells = [row for row in scanner._scan(connection, principal, "cells")
                         if row.get("task_id") in all_colony_roots and row.get("type") in CELL_CASTE
                         and (row.get("type") != QUESTION or row.get("parent_id"))]
            cell_total = len(cells)
            cells = [row for row in cells if row.get("task_id") in self.missions][:max(0, TASK_WINDOW - len(tasks))]
            for cell in cells:
                self.cells.setdefault(cell["task_id"], {})[cell["id"]] = cell
            for cell in cells:
                projected = self.project_cell(cell)
                if projected:
                    tasks.append(projected)
            for mission_id in colony_roots:
                self.tasks[mission_id]["progress"] = self.mission_progress(mission_id)
        agents = [self.project_agent(agent) for agent in roster]
        agents += [self.agents[native_console.agent_id(principal.tenant_id, identifier)]
                   for identifier in self.native_tasks]
        nodes = self.store.worker_snapshots()
        return _ScopedFrame({
            "v": VERSION,
            "seq": self.seq,
            "ts": int(time.time() * 1000),
            "type": "cluster.snapshot",
            "data": {
                "cluster": {
                    "id": principal.tenant_id,
                    "name": clip(self.store.tenant_name(principal.tenant_id), 64),
                    "mode": "live",
                    "startedAt": int(self.started_at * 1000),
                    "region": f"{len(nodes)} runtime node{'s' if len(nodes) != 1 else ''}",
                },
                "agents": agents,
                "tasks": [dict(task) for task in tasks],
                "metrics": self.metrics(time.time()),
                "view": {"taskTotal": len(documents) + cell_total, "taskShown": len(tasks),
                         "agentTotal": roster_total + sum(row.get("mode") != "colony" for row in documents.values()),
                         "agentShown": len(agents),
                         "complete": len(documents) + cell_total == len(tasks)
                         and roster_total + sum(row.get("mode") != "colony" for row in documents.values()) == len(agents)},
            },
        }, self.missions, self.native_tasks)

    # ------------------------------------------------------------------
    # projections
    # ------------------------------------------------------------------

    def project_agent(self, agent: dict) -> dict:
        from hive.enterprise.tool_read_access import safe_agent_projection
        with self.store._read_snapshot() as connection:
            agent = safe_agent_projection(self.store,connection,self.principal,agent)
        handle = agent["handle"]
        self.handles[agent["id"]] = handle
        focus = agent.get("focus_id")
        mission = agent.get("mission_id")
        visible_mission = mission in self.missions
        visible_focus = focus in self.tasks and (focus == mission or focus in self.cells.get(mission,{})
                                                 or self.tasks[focus].get("parentId") == mission)
        task_id = focus if visible_mission and visible_focus else mission if visible_mission and not focus else None
        stats = agent.get("stats") or {}
        view = {
            "id": handle,
            "name": clip(agent["name"], 48),
            "caste": agent["caste"],
            "state": agent.get("state", "idle") if not agent.get("retired") else "offline",
            "projection_restricted": agent.get("projection_restricted",False),
            "model": clip(agent.get("model") or "", 48) or None,
            "taskId": task_id,
            "load": max(0.0, min(1.0, float(agent.get("load", 0.0)))),
            "stats": {
                "done": int(stats.get("done", 0)),
                "failed": int(stats.get("failed", 0)),
                "tokens": int(stats.get("tokens", 0)),
            },
            "sourceKind": "colony",
        }
        if visible_mission:
            view.update(native_console.provenance(self.missions[mission], kind="colony"))
        if view["model"] is None:
            view.pop("model")
        self.agents[agent["id"]] = {**view, "_detail": agent.get("detail") if task_id else None}
        return {key: value for key, value in view.items()}

    def tree_status(self, task: dict) -> str:
        status = task["status"]
        if status == "completed":
            return "done"
        if status in {"failed", "cancelled"}:
            return status
        if status == "queued" and not task.get("step") and task.get("parent_id"):
            return "queued"
        return "running"

    def project_task(self, task: dict) -> dict | None:
        if task.get("execution_engine") == "assistant_workspace" or (
            task.get("execution_engine") == "assistant" and task.get("console_chat")
        ):
            return None
        is_root = not task.get("parent_id")
        root_id = task["id"] if is_root else (self.source_roots.get(task["id"]) or task.get("root_id") or task["parent_id"])
        if not is_root and root_id not in self.missions:
            return None
        if is_root:
            self.missions[task["id"]] = task
            caste = "orchestrator"
        elif task.get("is_verifier"):
            caste = "guard"
        elif task.get("is_diagnostic"):
            caste = "scout"
        else:
            caste = "builder"
        status = self.tree_status(task) if not is_root or task.get("mode") != "colony" else self.mission_status(task)
        if is_root and task.get("mode") == "colony":
            progress = self.mission_progress(task["id"])
        elif status == "done":
            progress = 1.0
        else:
            progress = min(0.92, 1 - 0.85 ** max(0, task.get("step", 0)))
        view = {
            "id": task["id"],
            "parentId": None if is_root else root_id,
            "title": (native_console.title(task) if task.get("mode") != "colony"
                      else clip(task.get("title") or task.get("goal"), 240)) or "Untitled",
            "caste": caste,
            "status": status,
            "assignee": None,
            "progress": round(max(0.0, min(1.0, progress)), 4),
            "priority": priority_label(task.get("priority")),
            "phase": 0 if is_root else TREE_PHASE[caste],
            "createdAt": ms(task["created_at"]),
            **native_console.provenance(task, kind="colony" if task.get("mode") == "colony" else "native_task",
                                        root_id=root_id),
        }
        if task.get("mode") != "colony":
            projected_agent = native_console.project_agent(task, self.principal.tenant_id, caste, root_id=root_id)
            view["assignee"] = projected_agent["id"]
            self.native_tasks[task["id"]] = task
            self.agents[projected_agent["id"]] = projected_agent
        if status in {"running", "done", "failed"} and (task.get("colony_started_at") or task.get("last_scheduled_at")):
            view["startedAt"] = ms(task.get("colony_started_at") or task.get("last_scheduled_at"))
        if task["status"] in TERMINAL or status == "failed":
            view["endedAt"] = ms(task["updated_at"])
        self.tasks[task["id"]] = view
        return view

    @staticmethod
    def mission_status(task: dict) -> str:
        status = task["status"]
        if status == "completed":
            return "done"
        if status in {"failed", "cancelled"}:
            return status
        if status == "blocked":
            # The protocol has no "blocked"; showing it as running would suggest the colony is still
            # working. It is reported as a retryable failure and re-opened if someone resumes it.
            return "failed"
        return "queued" if status == "queued" else "running"

    def mission_progress(self, mission_id: str) -> float:
        mission = self.missions.get(mission_id)
        if not mission:
            return 0.0
        if mission["status"] == "completed":
            return 1.0
        cells = list(self.cells.get(mission_id, {}).values())
        questions = [cell for cell in cells if cell["type"] == QUESTION and cell.get("parent_id")]
        answered = sum(1 for cell in questions if cell.get("status") == "answered")
        coverage = answered / len(questions) if questions else 0.0
        weights = {agent_id: 0.67 for agent_id in self.handles}
        quorum = quorum_for(mission)
        best = 0.0
        for cell in cells:
            if cell["type"] == CANDIDATE and cell.get("status") == "open":
                critiques = [item for item in cells if item["type"] == CRITIQUE and item.get("candidate_id") == cell["id"]]
                best = max(best, min(1.0, len(tally(cell, critiques, weights)["supporters"]) / quorum))
        if not questions and not best:
            return 0.0
        stage = 0.1 if questions else 0.03
        return round(min(0.97, stage + 0.4 * coverage + 0.5 * best), 4)

    def project_cell(self, cell: dict) -> dict | None:
        mission_id = cell.get("task_id")
        mission = self.missions.get(mission_id)
        if mission is None or cell.get("type") not in CELL_CASTE:
            return None
        self.cells.setdefault(mission_id, {})[cell["id"]] = cell
        kind = cell["type"]
        if kind == QUESTION and not cell.get("parent_id"):
            return None  # the root question is the mission itself
        status, progress = "done", 1.0
        ended = mission.get("status") in TERMINAL or mission.get("status") == "blocked"
        if kind == QUESTION:
            status, progress = ("done", 1.0) if cell.get("status") == "answered" else ("queued", 0.0)
            if status == "queued" and ended:
                status = "cancelled"  # the mission closed before anyone answered it
            elif status == "queued" and any(
                agent.get("taskId") == cell["id"] and agent.get("state") in {"thinking", "acting", "waiting"}
                for agent in self.agents.values()
            ):
                status, progress = "running", 0.3
            title = cell.get("text")
        elif kind == FINDING:
            title = cell.get("text")
        elif kind == CANDIDATE:
            mapping = {"committed": "done", "superseded": "cancelled", "refuted": "failed"}
            status = mapping.get(cell.get("status"), "cancelled" if ended else "running")
            critiques = [
                item for item in self.cells[mission_id].values()
                if item["type"] == CRITIQUE and item.get("candidate_id") == cell["id"]
            ]
            supporters = len(tally(cell, critiques, {})["supporters"])
            progress = 1.0 if status == "done" else min(0.95, supporters / max(1, quorum_for(mission)))
            title = f"v{cell.get('revision', 1)} · {cell.get('text', '')}"
        else:
            title = ("Supports" if cell.get("stance") == "support" else "Refutes") + f" · {cell.get('text', '')}"
        view = {
            "id": cell["id"],
            "parentId": mission_id,
            "title": clip(title, 240) or kind,
            "caste": CELL_CASTE[kind],
            "status": status,
            "assignee": cell.get("author_handle") if cell.get("author_id") else None,
            "progress": round(progress, 4),
            "priority": priority_label(mission.get("priority")),
            "phase": CELL_PHASE[kind],
            "createdAt": ms(cell["created_at"]),
            **native_console.provenance(mission, kind="colony"),
        }
        if status in {"done", "failed", "cancelled"}:
            view["endedAt"] = ms(max(cell["updated_at"], mission["updated_at"]) if ended and cell.get("status") == "open" else cell["updated_at"])
        self.tasks[cell["id"]] = view
        return view

    # ------------------------------------------------------------------
    # deltas
    # ------------------------------------------------------------------

    def diff_task(self, before: dict | None, after: dict | None) -> list[dict]:
        if after is None:
            return []
        if before is None:
            frames = [self.event("task.created", {"task": dict(after)})]
            if after.get("assignee"):
                frames.append(self.event("task.assigned", {"id": after["id"], "agentId": after["assignee"]}))
            if after["status"] == "done":
                frames.append(self.event("task.completed", {"id": after["id"], "durationMs": 0}))
            return frames
        if before["status"] in {"done", "failed", "cancelled"} and after["status"] in {"queued", "running"}:
            # Re-opened (e.g. a blocked mission resumed): announce the task again with its new state.
            return [self.event("task.created", {"task": dict(after)})]
        frames = []
        if after.get("assignee") and after.get("assignee") != before.get("assignee"):
            frames.append(self.event("task.assigned", {"id": after["id"], "agentId": after["assignee"]}))
        if after["status"] != before["status"]:
            if after["status"] == "done":
                started = after.get("startedAt") or after["createdAt"]
                duration = max(0, (after.get("endedAt") or int(time.time() * 1000)) - started)
                frames.append(self.event("task.completed", {"id": after["id"], "durationMs": duration}))
                return frames
            if after["status"] == "failed":
                error, retryable = "Refuted by the colony", False
                if after.get("sourceKind") == "native_task":
                    error = "工作节点执行失败，请在工作空间查看摘要。"
                    retryable = self.native_tasks.get(after["id"], {}).get("status") == "blocked"
                elif not after["parentId"]:
                    mission = self.missions.get(after["id"]) or {}
                    reason = mission.get("error") or mission.get("blocked_reason")
                    if mission.get("status") == "blocked":
                        error, retryable = f"Blocked: {reason or 'needs attention'}", True
                    else:
                        error = reason or "Failed"
                frames.append(self.event("task.failed", {"id": after["id"], "error": clip(error), "retryable": retryable}))
                return frames
            if after["status"] == "cancelled":
                frames.append(self.event("task.cancelled", {"id": after["id"]}))
                return frames
        if abs(after["progress"] - before["progress"]) >= 0.01 or (after["status"] == "running" and before["status"] == "queued"):
            frames.append(self.event("task.progress", {"id": after["id"], "progress": after["progress"]}))
        return frames

    def poll(self) -> list[dict]:
        principal = self.principal
        previous_roots = tuple(self.missions)
        previous_native = tuple(self.native_tasks)
        current = native_console.current_tasks(self.store, principal)
        self.source_roots = native_console.root_ids(current)
        if any(identifier not in current for identifier in previous_native):
            return _ScopedFrames([self.snapshot()], previous_roots, previous_native)
        self._poll_documents = current
        for identifier in previous_roots:
            try:
                self.store.get("tasks",identifier,principal)
            except (AccessError,NotFoundError):
                return _ScopedFrames([self.snapshot()],previous_roots)
        events = self.store.events(principal, after=self.cursor, limit=500)
        frames: list[dict] = []
        first_seq = self.seq
        now = time.time()
        # Causal order: a document is re-read at its *last* change in this batch, and only if the
        # stored version is not newer than that change (a later event will carry newer state).
        last = {}
        for index, event in enumerate(events):
            if event["type"] == "doc.changed":
                payload = event.get("payload") or {}
                last[(payload.get("kind"), payload.get("id"))] = index
        created = {
            (event["payload"].get("kind"), event["payload"].get("id"))
            for event in events
            if event["type"] == "doc.changed" and (event.get("payload") or {}).get("operation") == "created"
        }
        # Documents can have several updates in one batch. Register eligible
        # roots before their cells even when the root's last change came later.
        # Terminal mission markers follow child projections in this batch.
        roots = set()
        for (document_kind, identifier), index in last.items():
            if document_kind != 'tasks':
                continue
            try:
                document = self.store.get('tasks', identifier, principal)
            except (NotFoundError, AccessError):
                continue
            if document.get('parent_id'):
                continue
            roots.add(identifier)
            frames += self.refresh_task(identifier, events[index]['payload'].get('version'))
        for index, event in enumerate(events):
            self.cursor = max(self.cursor, int(event["id"]))
            kind, payload, task_id = event["type"], event.get("payload") or {}, event.get("task_id")
            if kind == "doc.changed":
                key = (payload.get("kind"), payload.get("id"))
                if last.get(key) != index:
                    continue
                version = payload.get("version")
                if payload.get("kind") == "tasks":
                    if payload['id'] not in roots:
                        frames += self.refresh_task(payload["id"], version)
                elif payload.get("kind") == "cells":
                    frames += self.refresh_cell(payload["id"], "created" if key in created else payload.get("operation"), now, version)
                elif payload.get("kind") == "agents":
                    frames += self.refresh_agent(payload["id"], now, version)
            elif kind == "colony.message":
                sender, to = payload.get("from"), payload.get("to")
                if sender in self.handles.values() and (to == "*" or to in self.handles.values()):
                    frames.append(
                        self.event(
                            "message.sent",
                            {
                                "id": f"m-{event['id']}",
                                "from": sender,
                                "to": to,
                                "kind": payload.get("kind", "report"),
                                **({"taskId": task_id} if task_id in self.tasks else {}),
                                "summary": clip(payload.get("summary")),
                            },
                        )
                    )
            elif kind == "colony.consensus.opened":
                frames.append(
                    self.event(
                        "consensus.opened",
                        {
                            "id": payload["id"][:64],
                            "topic": clip(payload.get("topic") or "Candidate review"),
                            **({"taskId": task_id} if task_id in self.tasks else {}),
                            "participants": [],
                            "quorum": max(1, int(payload.get("quorum", 1))),
                        },
                    )
                )
            elif kind == "colony.consensus.vote" and payload.get("agentId") in self.handles.values():
                frames.append(
                    self.event(
                        "consensus.vote",
                        {
                            "id": payload["id"][:64],
                            "agentId": payload["agentId"],
                            "vote": payload.get("vote", "abstain"),
                            **({"reason": clip(payload["reason"])} if payload.get("reason") else {}),
                        },
                    )
                )
            elif kind == "colony.consensus.closed":
                frames.append(self.event("consensus.closed", {"id": payload["id"][:64], "outcome": payload.get("outcome", "no-quorum")}))
            elif kind == "colony.agent.joined":
                frames += self.refresh_agent(payload.get("agent_id"), now)
            elif kind == "colony.agent.left":
                handle = payload.get("handle")
                if handle in self.handles.values():
                    for agent_id, known in list(self.handles.items()):
                        if known == handle:
                            self.handles.pop(agent_id)
                            self.agents.pop(agent_id, None)
                    frames.append(self.event("agent.left", {"id": handle, **({"reason": clip(payload["reason"])} if payload.get("reason") else {})}))
            elif kind in TASK_LOGS:
                # Historical readability is not current execution authority.
                # Generation/window changes cannot reintroduce arbitrary event
                # bodies through the feed. Details use their protected route.
                if task_id not in self.tasks or task_id not in current:
                    continue
                if kind == "worker.fault":
                    self.faults.append(now)
                frames.append(self.event("log", dict(TASK_LOGS[kind]), task_ids=(task_id,)))
        # A root or child may be ahead of this event batch. Retain only routing
        # identifiers/version bounds and retry after later events register it.
        for task_id, version in list(self.pending_tasks.items()):
            frames += self.refresh_task(task_id, version)
        for cell_id, (operation, version) in list(self.pending_cells.items()):
            frames += self.refresh_cell(cell_id, operation, now, version)
        # Lease expiry does not emit doc.changed. Refresh only already announced
        # native nodes, retaining the event-version boundary for new documents.
        for identifier in list(self.native_tasks):
            if identifier not in self.pending_tasks and identifier in current:
                frames += self.refresh_native_agent(self.native_tasks[identifier])
        self._poll_documents = None
        if len(self.tasks) > TASK_WINDOW or len(self.agents) > AGENT_WINDOW:
            return _ScopedFrames([self.snapshot()], previous_roots, previous_native)
        updates, endings = [], []
        for frame in frames:
            target = endings if (
                frame['type'] in {'task.completed', 'task.failed', 'task.cancelled'}
                and frame['data'].get('id') in self.missions
            ) else updates
            target.append(frame)
        frames = updates + endings
        # seq describes delivery order, including the deferred terminal markers.
        for index, frame in enumerate(frames, first_seq + 1):
            frame['seq'] = index
        self.seq = first_seq + len(frames)
        self.sample_tokens(now)
        return _ScopedFrames(frames,(*previous_roots,*self.missions), (*previous_native,*self.native_tasks))

    @staticmethod
    def _newer(document: dict, version) -> bool:
        return isinstance(version, int) and document.get("version", 0) > version

    def refresh_task(self, task_id: str, version=None) -> list[dict]:
        self.pending_tasks.pop(task_id, None)
        try:
            task = self.store.get("tasks", task_id, self.principal)
        except (NotFoundError, AccessError):
            return []
        if self._newer(task, version):
            self.pending_tasks[task_id] = version
            return []
        current = self._poll_documents if self._poll_documents is not None else native_console.current_tasks(self.store, self.principal)
        if task_id not in current:
            return []
        is_root = not task.get("parent_id")
        if not is_root and (self.source_roots.get(task_id) or task.get("root_id") or task["parent_id"]) not in self.missions:
            self.pending_tasks[task_id] = version
            return []
        before = self.tasks.get(task_id)
        before_agent = self.agents.get(native_console.agent_id(self.principal.tenant_id, task_id))
        previous_status = (self.missions.get(task_id) or {}).get("status") if is_root else None
        after = self.project_task(task)
        frames = self.diff_task(before, after)
        if task_id in self.native_tasks:
            agent = self.agents[native_console.agent_id(self.principal.tenant_id, task_id)]
            if agent != before_agent:
                frames.append(self.event("agent.joined", {"agent": dict(agent)}))
            if before is not None and before != after:
                frames.append(self.event("task.created", {"task": dict(after)}))
        if is_root and task.get("mode") == "colony" and previous_status != task["status"]:
            # Some distinct lifecycle states share a v1 task status (e.g. paused and running).
            # Refresh the authoritative root, including its source status and start timestamp.
            if before and not any(frame["type"] == "task.created" for frame in frames):
                frames.append(self.event("task.created", {"task": dict(after)}))
            # Closing a mission also closes its unanswered questions and open candidates.
            for cell in list(self.cells.get(task_id, {}).values()):
                frames += self.diff_task(self.tasks.get(cell["id"]), self.project_cell(cell))
        if is_root and task.get("mode") != "colony" and previous_status != task["status"] and task["status"] == "blocked":
            frames.append(self.event("log", {"level": "warn", "text": "工作节点需要处理，请在工作空间查看阻塞事项。"},
                                     task_ids=(task_id,)))
        return frames

    def refresh_native_agent(self, task):
        identifier = native_console.agent_id(self.principal.tenant_id, task["id"])
        before = self.agents.get(identifier)
        view = native_console.project_agent(task, self.principal.tenant_id, self.tasks[task["id"]]["caste"],
                                           root_id=self.tasks[task["id"]]["sourceRootTaskId"])
        if before == view:
            return []
        self.agents[identifier] = view
        return [self.event("agent.joined", {"agent": dict(view)})]

    def refresh_cell(self, cell_id: str, operation: str | None, now: float, version=None) -> list[dict]:
        pending = self.pending_cells.pop(cell_id, None)
        if pending and pending[0] == 'created':
            operation = 'created'
        try:
            cell = self.store.get("cells", cell_id, self.principal)
        except (NotFoundError, AccessError):
            return []
        if operation == 'created' and cell_id not in self.cell_creations:
            self.cell_creations.add(cell_id)
            self.contributions.append(now)
        if self._newer(cell, version) or cell.get('task_id') not in self.missions:
            self.pending_cells[cell_id] = (operation, version)
            return []
        frames = self.diff_task(self.tasks.get(cell_id), self.project_cell(cell))
        mission_id = cell["task_id"]
        if cell["type"] == CRITIQUE and cell.get("candidate_id") in self.cells.get(mission_id, {}):
            candidate = self.cells[mission_id][cell["candidate_id"]]
            frames += self.diff_task(self.tasks.get(candidate["id"]), self.project_cell(candidate))
        if cell["type"] == FINDING and cell.get("question_id") in self.cells.get(mission_id, {}):
            question = self.cells[mission_id][cell["question_id"]]
            if question.get("parent_id"):
                frames += self.diff_task(self.tasks.get(question["id"]), self.project_cell(question))
        if mission_id in self.tasks:
            before = dict(self.tasks[mission_id])
            self.tasks[mission_id]["progress"] = self.mission_progress(mission_id)
            frames += self.diff_task(before, self.tasks[mission_id])
        return frames

    def refresh_agent(self, agent_id: str | None, now: float, version=None) -> list[dict]:
        if not agent_id or self.colony is None:
            return []
        try:
            agent = self.colony.get(self.principal.tenant_id, agent_id)
        except NotFoundError:
            return []
        if self._newer(agent, version):
            return []
        before = self.agents.get(agent_id)
        if agent.get("retired"):
            if before:
                self.agents.pop(agent_id, None)
                self.handles.pop(agent_id, None)
                return [self.event("agent.left", {"id": agent["handle"]})]
            return []
        view = self.project_agent(agent)
        if before is None:
            return [self.event("agent.joined", {"agent": view})]
        frames = []
        if any(before.get(key) != view.get(key) for key in
               ("sourceKind", "sourceTaskId", "sourceRootTaskId", "sourceParentTaskId", "sourceEngine", "sourceStatus")):
            # Replacement also clears provenance when an agent moves to work
            # this viewer cannot read; an optional-field delta cannot clear it.
            frames.append(self.event("agent.joined", {"agent": dict(view)}))
        readable_detail = self.agents[agent_id].get("_detail") if view.get("taskId") else None
        state, previous = view["state"], before.get("state")
        if state == "thinking" and previous != "thinking":
            self.turn_started[agent_id] = now
        if previous in {"thinking", "acting"} and state not in {"thinking", "acting"} and agent_id in self.turn_started:
            self.latencies.append((now - self.turn_started.pop(agent_id)) * 1000)
        if (
            state != previous
            or view.get("taskId") != before.get("taskId")
            or abs(view["load"] - before.get("load", 0)) >= 0.02
            or readable_detail != before.get("_detail")
        ):
            frames.append(
                self.event(
                    "agent.state",
                    {
                        "id": view["id"],
                        "state": state,
                        "taskId": view.get("taskId"),
                        "load": view["load"],
                        **({"detail": clip(readable_detail)} if readable_detail else {}),
                    },
                )
            )
        if view["stats"] != {key: before.get("stats", {}).get(key) for key in ("done", "failed", "tokens")}:
            # stats ride on the next snapshot; the console accumulates them from task events
            pass
        return frames

    # ------------------------------------------------------------------
    # metrics & liveness
    # ------------------------------------------------------------------

    def sample_tokens(self, now: float):
        total = sum(agent.get("stats", {}).get("tokens", 0) for agent in self.agents.values()
                    if agent.get("sourceKind") != "native_task")
        total += sum(
            mission.get("tokens_used", 0) for mission in self.missions.values() if mission.get("mode") != "colony"
        )
        self.token_samples.append((now, total))

    def metrics(self, now: float) -> dict:
        window = 60.0
        recent = [stamp for stamp in self.contributions if now - stamp <= window]
        faults = [stamp for stamp in self.faults if now - stamp <= window]
        span = max(10.0, min(window, now - self.started_at))
        latencies = sorted(self.latencies)

        def quantile(q):
            return int(latencies[min(len(latencies) - 1, int(q * len(latencies)))]) if latencies else 0

        tokens_rate = 0.0
        if len(self.token_samples) >= 2:
            (t0, v0), (t1, v1) = self.token_samples[0], self.token_samples[-1]
            if t1 > t0:
                tokens_rate = max(0.0, (v1 - v0) / (t1 - t0))
        active = sum(1 for agent in self.agents.values() if agent["state"] in {"thinking", "acting", "waiting"})
        children = [task for task in self.tasks.values()
                    if task.get("parentId") and task.get("sourceKind") != "native_task"]
        native = [agent for agent in self.agents.values() if agent.get("sourceKind") == "native_task"]
        return {
            "activeAgents": active,
            "totalAgents": len(self.agents),
            "tasksInFlight": sum(1 for task in children if task["status"] == "running")
                             + sum(agent["state"] in {"thinking", "acting"} for agent in native),
            "queueDepth": sum(1 for task in self.tasks.values()
                              if task.get("sourceKind") != "native_task" and task["status"] == "queued")
                          + sum(agent.get("sourceStatus") == "queued" for agent in native),
            "throughputPerMin": round(len(recent) / span * 60, 1),
            "latencyP50Ms": quantile(0.5),
            "latencyP95Ms": quantile(0.95),
            "tokensPerSec": round(tokens_rate, 1),
            "errorRate": round(len(faults) / max(1, len(faults) + len(recent)), 3),
        }

    def heartbeat(self) -> dict | None:
        if not self.store.worker_snapshots():
            return None
        orchestrator = next(
            (view["id"] for view in self.agents.values() if view["caste"] == "orchestrator" and view["state"] != "offline"),
            None,
        )
        if orchestrator is None:
            return None
        return self.event(
            "message.sent",
            {"id": f"hb-{self.seq + 1}", "from": orchestrator, "to": "*", "kind": "heartbeat", "summary": "Runtime liveness"},
        )

    # ------------------------------------------------------------------
    # commands
    # ------------------------------------------------------------------

    def command(self, data: dict) -> dict:
        principal = self.auth.authenticate(self.token or "")
        self.principal = principal
        command_type = data.get("type")
        agent_command = isinstance(command_type, str) and command_type.startswith("agent.")
        if agent_command and principal.role != "admin":
            return {"ok": False, "error": "Only team administrators can change the colony"}
        with self.store.actor_scope(principal, admin=agent_command):
            return self._command(data, principal)

    def _command(self, data: dict, principal) -> dict:
        kind = data.get("type")
        try:
            if kind == "objective.submit":
                raw_text = data.get("text")
                text = " ".join(raw_text.split()) if isinstance(raw_text, str) else ""
                if not text:
                    return {"ok": False, "error": "请输入任务目标。"}
                providers = [item for item in self.store.query("providers", principal, limit=100) if item.get("enabled", True)]
                if not providers:
                    return {"ok": False, "error": "Connect a model first (Setup → Model)"}
                grants = [
                    item
                    for item in self.store.query("grants", principal, order_by=[("created_at", "desc")], limit=100)
                    if not item.get("revoked") and (item.get("expires_at") is None or item["expires_at"] > time.time())
                ]
                if not grants:
                    return {"ok": False, "error": "Create a tool authorization first (Setup → Authorization)"}
                priority = {"high": 5, "low": -5}.get(data.get("priority"), 0)
                task = self.runtime.create_task(
                    principal,
                    TaskCreate(
                        title=text[:120],
                        goal=text,
                        mode="colony",
                        priority=priority,
                        grant_id=grants[0]["id"],
                        max_steps=160,
                    ),
                )
                return {"ok": True, "ref": task["id"]}
            if kind == "task.cancel":
                task_id = str(data.get("taskId", ""))
                if task_id in self.native_tasks:
                    return {"ok": False, "error": "原生任务请在对应工作空间管理。"}
                if task_id not in self.missions:
                    return {"ok": False, "error": "Only whole objectives can be cancelled from the console"}
                self.runtime.control(principal, task_id, "cancel")
                return {"ok": True}
            if kind in {"agent.pause", "agent.resume", "agent.spawn", "agent.retire"}:
                if principal.role != "admin":
                    return {"ok": False, "error": "Only team administrators can change the colony"}
                tenant = principal.tenant_id
                if kind != "agent.spawn" and str(data.get("agentId", "")).startswith("native-"):
                    return {"ok": False, "error": "原生工作节点请在对应工作空间管理。"}
                if self.colony is None:
                    return {"ok": False, "error": "This team has no colony yet"}
                if kind == "agent.spawn":
                    agent = self.colony.spawn(tenant, str(data.get("caste")), reason="operator")
                    return {"ok": True, "ref": agent["handle"]}
                agent = self.colony.by_handle(tenant, str(data.get("agentId", "")))
                if kind == "agent.retire":
                    self.colony.retire(tenant, agent["id"], reason="operator")
                else:
                    self.colony.set_paused(tenant, agent["id"], kind == "agent.pause")
                return {"ok": True}
            return {"ok": False, "error": "Unknown command"}
        except (ConflictError, NotFoundError, AccessError, ValueError) as error:
            return {"ok": False, "error": clip(str(error))}


def install_protocol_routes(app, store, runtime, auth):
    started_at = time.time()

    @app.websocket("/api/hive/ws")
    async def hive_socket(websocket: WebSocket):
        if not origin_allowed(websocket):
            await websocket.close(code=4403)
            return
        await websocket.accept()
        session = HiveSession(websocket, store, runtime, auth, started_at)
        try:
            await session.run()
        finally:
            session.closed = True
            with contextlib.suppress(Exception):
                await websocket.close()


__all__ = ["HiveSession", "install_protocol_routes", "vote_weight"]
