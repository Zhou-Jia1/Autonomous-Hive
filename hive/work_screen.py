"""Read-only operating view over current-authority Hive facts.

Counts are computed after authorization, across every keyset page. Bounded UI
previews never become task limits or estimates of unseen data.
"""

from __future__ import annotations

import json
import os
import time
from collections import Counter, defaultdict
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path
from typing import Literal

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import FileResponse, RedirectResponse
from pydantic import BaseModel, ConfigDict

from hive.platform_v1.api import PlatformRoute
from hive.security_workbench.evidence import redact
from hive.store import AccessError, NotFoundError

Engine = Literal["all", "hive", "assistant", "coding", "security"]
STAGES = ("queued", "running", "collaborating", "attention", "completed", "cancelled")
SHANGHAI = timezone(timedelta(hours=8))
PREVIEW = 24


class WorkMetrics(BaseModel):
    missions: int
    nodes: int
    active_nodes: int
    attention: int
    completed: int
    deliveries: int
    tokens_used: int


class WorkSnapshot(BaseModel):
    model_config = ConfigDict(extra="forbid")
    as_of: str
    viewer_key: str
    engine: Engine
    search: str
    scope: str
    metrics: WorkMetrics
    stages: dict[str, int]
    engines: dict[str, int]
    missions: list[dict]
    mission_total: int
    preview_limit: int
    blockers: list[dict]
    deliveries: list[dict]
    events: list[dict]
    trend: list[dict]
    complete_counts: bool


def _number(value):
    return max(0, value) if type(value) is int else 0


def _text(value, limit=300):
    return redact(str(value or ""))[:limit]


def _instant(value):
    try:
        parsed = datetime.fromisoformat(str(value))
        return (parsed if parsed.tzinfo is not None else parsed.replace(tzinfo=UTC)).timestamp()
    except (ValueError, TypeError, OverflowError):
        return 0


def _engine(task):
    kind = task.get("execution_engine") or task.get("engine") or ""
    if task.get("security_project_id") or kind == "security":
        return "security"
    if kind == "swarm" or task.get("coding_run_id"):
        return "coding"
    if kind.startswith("assistant") or task.get("assistant_session_id"):
        return "assistant"
    return "hive"


def _stage(task, now):
    state = task.get("status", "queued")
    if state == "completed":
        return "completed"
    if state in {"cancelled", "stopped"}:
        return "cancelled"
    if state in {"blocked", "failed", "paused", "interrupted", "waiting_approval", "waiting_proposal"}:
        return "attention"
    if state == "running":
        lease = task.get("lease_until") or 0
        return "attention" if 0 < lease <= now else "running"
    if state.startswith("waiting_") or state == "sleeping":
        return "collaborating"
    return "queued"


class WorkScreen:
    def __init__(self, runtime):
        self.runtime, self.store = runtime, runtime.store

    def _scan(self, c, actor, kind, *, task_id=None, parent_id=None):
        cursor = ""
        while True:
            extra, values = "", []
            if task_id:
                extra += " AND task_id=?"
                values.append(task_id)
            if parent_id:
                extra += " AND " + self.store._json_text_field("parent_id") + "=?"
                values.append(parent_id)
            batch = list(
                c.execute(
                    "SELECT id FROM documents WHERE kind=? AND tenant_id=? AND (owner_id=? OR scope='team') "
                    "AND id>?" + extra + " ORDER BY id LIMIT 256",
                    (kind, actor.tenant_id, actor.user_id, cursor, *values),
                )
            )
            if not batch:
                return
            for row in batch:
                try:
                    # Exact same read path as a direct task/report request,
                    # including current org, source and ancestor protections.
                    yield self.store._get(c, kind, row["id"], actor)
                except (AccessError, NotFoundError):
                    continue
            cursor = batch[-1]["id"]

    @staticmethod
    def _task(row):
        fields = (
            "id",
            "parent_id",
            "root_id",
            "status",
            "created_at",
            "updated_at",
            "lease_until",
            "priority",
            "step",
            "goal_version",
            "parent_goal_version",
            "security_generation",
            "security_project_id",
            "security_run_id",
            "execution_engine",
            "engine",
            "assistant_session_id",
            "coding_run_id",
            "tokens_used",
            "is_verifier",
        )
        return {
            **{name: row.get(name) for name in fields},
            "title": _text(row.get("title"), 200),
            "goal": _text(row.get("goal"), 240),
            "summary": _text(row.get("last_summary"), 300),
            "error": _text(row.get("error"), 400),
            "blocked_reason": _text(row.get("blocked_reason"), 100),
        }

    @staticmethod
    def _root(identifier, tasks):
        current, seen = identifier, set()
        while current in tasks and current not in seen:
            seen.add(current)
            task = tasks[current]
            parent = task.get("root_id") if task.get("root_id") != current else None
            parent = parent or task.get("parent_id")
            if not parent or parent not in tasks:
                return current
            current = parent
        return identifier

    def current_tasks(self, actor):
        """All readable current task generations; no UI preview or write side effects.

        Console projections share the same Store read gate and generation rules
        as this operating view. A stale ancestor also makes its subtree stale.
        """
        with self.store._read_snapshot() as c:
            actor = self.store._read_actor(c, actor)
            return self._current_tasks(c, actor)

    def _current_tasks(self, c, actor):
        tasks = {row["id"]: row for row in self._scan(c, actor, "tasks")
                 if row.get("execution_engine") != "assistant_workspace" and row.get("chat_phase") != "dialog"}
        accepted, rejected = set(), set()
        for identifier in tasks:
            current, chain, seen = identifier, [], set()
            while current in tasks and current not in accepted:
                if current in rejected or current in seen:
                    rejected.update(chain)
                    break
                seen.add(current)
                chain.append(current)
                row = tasks[current]
                parent_id = row.get("parent_id")
                root = tasks.get(self._root(current, tasks))
                parent = tasks.get(parent_id)
                if (parent_id and parent is None) or (root and root.get("security_generation")
                        and row.get("security_generation") != root["security_generation"]) or (
                        parent and row.get("parent_goal_version")
                        and row["parent_goal_version"] != parent.get("goal_version")):
                    rejected.update(chain)
                    break
                if not parent_id:
                    accepted.update(chain)
                    break
                current = parent_id
            else:
                accepted.update(chain)
        return {identifier: row for identifier, row in tasks.items() if identifier in accepted}

    def snapshot(self, actor, engine="all", search=""):
        if engine not in {"all", "hive", "assistant", "coding", "security"} or len(search) > 100:
            raise ValueError("工作范围或检索内容不符合契约。")
        now = time.time()
        with self.store._read_snapshot() as c:
            actor = self.store._read_actor(c, actor)
            tasks = {identifier: self._task(row) for identifier, row in self._current_tasks(c, actor).items()}
            grouped = defaultdict(list)
            for task in tasks.values():
                root = tasks[self._root(task["id"], tasks)]
                grouped[root["id"]].append(task)
            roots = [tasks[identifier] for identifier in grouped]
            roots = [
                row
                for row in roots
                if not search.strip()
                or search.strip().casefold() in (row["title"] + " " + row["goal"]).casefold()
            ]
            engines = Counter(_engine(row) for row in roots)
            roots = [row for row in roots if engine == "all" or _engine(row) == engine]
            root_ids = {row["id"] for row in roots}
            selected = {row["id"]: row for identifier in root_ids for row in grouped[identifier]}
            stages = Counter(_stage(row, now) for row in roots)
            node_stages = Counter(_stage(row, now) for row in selected.values())
            missions = []
            for root in roots:
                nodes = grouped[root["id"]]
                workers = sorted(
                    nodes, key=lambda row: (row["id"] != root["id"], row["created_at"], row["id"])
                )
                missions.append(
                    {
                        **root,
                        "engine": _engine(root),
                        "stage": _stage(root, now),
                        "node_count": len(nodes),
                        "active_nodes": sum(
                            row["status"] == "running" and (row.get("lease_until") or 0) > now
                            for row in nodes
                        ),
                        "workers": [
                            {
                                "id": row["id"],
                                "title": row["title"],
                                "stage": _stage(row, now),
                                "parent_id": row["parent_id"],
                            }
                            for row in workers[:8]
                        ],
                    }
                )
            missions.sort(key=lambda row: (row["created_at"], row["id"]), reverse=True)
            deliveries, delivery_count = [], 0
            for kind in ("artifacts", "security_reports"):
                for row in self._scan(c, actor, kind):
                    task_id = row.get("task_id")
                    if kind == "security_reports" and row.get("run_id"):
                        try:
                            run = self.store._get(c, "security_runs", row["run_id"], actor)
                            task_id = run.get("task_id")
                        except (AccessError, NotFoundError):
                            continue
                    if kind == "security_reports" and not row.get("run_id"):
                        if engine not in {"all", "security"}:
                            continue
                        project = self.store._get(c, "security_projects", row["project_id"], actor)
                        if (
                            search.strip()
                            and search.strip().casefold()
                            not in (str(row.get("title", "")) + str(project.get("name", ""))).casefold()
                        ):
                            continue
                    elif task_id not in selected:
                        continue
                    if kind == "artifacts" and selected[task_id].get("is_verifier"):
                        continue
                    delivery_count += 1
                    deliveries.append(
                        {
                            "id": row["id"],
                            "kind": kind,
                            "task_id": task_id,
                            "title": _text(row.get("title") or row.get("summary") or "工作产物", 120),
                            "summary": _text(row.get("summary"), 200),
                            "status": row.get("status") or "archived",
                            "created_at": row["created_at"],
                            "engine": "security"
                            if kind == "security_reports"
                            else _engine(tasks[self._root(task_id, tasks)]),
                        }
                    )
                    deliveries.sort(key=lambda item: (item["created_at"], item["id"]), reverse=True)
                    del deliveries[12:]
            blockers = [
                {
                    "id": row["id"],
                    "title": row["title"],
                    "reason": row["error"] or row["blocked_reason"] or "等待恢复或处理",
                    "status": row["status"],
                    "updated_at": row["updated_at"],
                }
                for row in selected.values()
                if _stage(row, now) == "attention"
            ]
            blockers.sort(key=lambda row: (row["updated_at"], row["id"]), reverse=True)
            today = datetime.fromtimestamp(now, SHANGHAI).date()
            trend = [
                {"date": (today - timedelta(days=index)).isoformat(), "created": 0}
                for index in range(6, -1, -1)
            ]
            for row in roots:
                date = datetime.fromtimestamp(_instant(row["created_at"]), SHANGHAI).date().isoformat()
                for point in trend:
                    point["created"] += int(point["date"] == date)
            return {
                "as_of": datetime.fromtimestamp(now, UTC).isoformat(),
                "viewer_key": f"{actor.tenant_id}:{actor.user_id}",
                "engine": engine,
                "search": search,
                "scope": "当前账号可见任务",
                "complete_counts": True,
                "preview_limit": PREVIEW,
                "mission_total": len(missions),
                "metrics": {
                    "missions": len(roots),
                    "nodes": len(selected),
                    "active_nodes": sum(
                        row["status"] == "running" and (row.get("lease_until") or 0) > now
                        for row in selected.values()
                    ),
                    "attention": node_stages["attention"],
                    "completed": stages["completed"],
                    "deliveries": delivery_count,
                    "tokens_used": sum(_number(row.get("tokens_used")) for row in roots),
                },
                "stages": {name: stages[name] for name in STAGES},
                "engines": {name: engines[name] for name in ("hive", "assistant", "coding", "security")},
                "missions": missions[:PREVIEW],
                "blockers": blockers[:10],
                "deliveries": deliveries,
                "events": self._events(c, actor, selected),
                "trend": trend,
            }

    def _events(self, c, actor, tasks):
        results = []
        identifiers = sorted(tasks)
        for start in range(0, len(identifiers), 400):
            chunk = identifiers[start : start + 400]
            cursor, accepted = None, 0
            while accepted < 20:
                where = " AND id<?" if cursor is not None else ""
                values = [actor.tenant_id, *chunk, *([cursor] if cursor is not None else [])]
                batch = list(
                    c.execute(
                        "SELECT * FROM events WHERE tenant_id=? AND task_id IN ("
                        + ",".join("?" for _ in chunk)
                        + ")"
                        + where
                        + " ORDER BY id DESC LIMIT 100",
                        values,
                    )
                )
                if not batch:
                    break
                for row in batch:
                    if not self.store._event_readable(c, row, actor):
                        continue
                    accepted += 1
                    results.append(
                        {
                            "id": row["id"],
                            "task_id": row["task_id"],
                            "type": row["event_type"],
                            "title": tasks[row["task_id"]]["title"],
                            "created_at": row["created_at"],
                        }
                    )
                    if accepted == 20:
                        break
                cursor = batch[-1]["id"]
        return sorted(results, key=lambda item: item["id"], reverse=True)[:20]

    def task(self, actor, identifier):
        with self.store._read_snapshot() as c:
            actor = self.store._read_actor(c, actor)
            current = self.store._get(c, "tasks", identifier, actor)
            tasks = [
                self._task(row)
                for row in self._scan(c, actor, "tasks", parent_id=identifier)
                if row["id"] == identifier or row.get("parent_id") == identifier
            ]
            operations, decisions, artifacts = [], [], []
            for kind, destination in (
                ("operations", operations),
                ("decisions", decisions),
                ("artifacts", artifacts),
            ):
                for row in self._scan(c, actor, kind, task_id=identifier):
                    if row.get("task_id") != identifier:
                        continue
                    if kind == "decisions":
                        value = row.get("decision") or {}
                        item = {
                            "id": row["id"],
                            "summary": _text(value.get("summary"), 1000),
                            "action": value.get("action"),
                            "created_at": row["created_at"],
                        }
                    elif kind == "operations":
                        item = {
                            key: row.get(key)
                            for key in ("id", "name", "status", "created_at", "execution_outcome")
                        }
                    else:
                        item = {
                            "id": row["id"],
                            "kind": kind,
                            "title": _text(row.get("summary") or "工作产物", 200),
                            "status": row.get("status"),
                            "created_at": row["created_at"],
                        }
                    destination.append(item)
                    destination.sort(key=lambda item: (item["created_at"], item["id"]), reverse=True)
                    del destination[40:]
            return {
                "task": {
                    **self._task(current),
                    "goal": _text(current.get("goal"), 30000),
                    "summary": _text(current.get("last_summary"), 3000),
                },
                "children": [row for row in tasks if row["id"] != identifier],
                "operations": operations,
                "decisions": decisions,
                "artifacts": artifacts,
                "record_preview_limit": 40,
            }

    def artifact(self, actor, identifier, kind):
        if kind not in {"artifacts", "security_reports"}:
            raise ValueError("不支持的成果类型。")
        with self.store._read_snapshot() as c:
            actor = self.store._read_actor(c, actor)
            row = self.store._get(c, kind, identifier, actor)
            task_id = row.get("task_id")
            if kind == "security_reports":
                security = getattr(self.runtime, "security_workbench", None) or getattr(
                    self.store, "_security_service", None
                )
                if security is None:
                    raise AccessError("安全报告读取服务尚未加载。")
                content = security.report_content(actor, identifier).decode("utf-8")
                if row.get("run_id"):
                    task_id = self.store._get(c, "security_runs", row["run_id"], actor).get("task_id")
            else:
                content = row.get("output") or row.get("summary") or ""
                if isinstance(content, dict):
                    body = next(
                        (
                            content[key]
                            for key in ("content", "report", "markdown")
                            if isinstance(content.get(key), str)
                        ),
                        None,
                    )
                    content = body if body is not None else content
                if not isinstance(content, str):
                    content = json.dumps(content, ensure_ascii=False, indent=2)
            return {
                "id": identifier,
                "title": _text(row.get("title") or row.get("summary") or "工作成果", 200),
                "content": content[:100000],
                "truncated": len(content) > 100000,
                "task_id": task_id,
                "kind": kind,
            }


def install_work_screen(app, runtime, principal):
    service = app.state.work_screen = WorkScreen(runtime)
    router = APIRouter(prefix="/api/platform/v1/work-screen", tags=["工作大屏"], route_class=PlatformRoute)

    def invoke(method, *args, **kwargs):
        try:
            return method(*args, **kwargs)
        except AccessError as error:
            raise HTTPException(403, "当前任务或来源已不可读取。") from error
        except NotFoundError as error:
            raise HTTPException(404, "任务或成果不存在。") from error

    @router.get("", response_model=WorkSnapshot)
    def snapshot(request: Request, engine: Engine = "all", search: str = Query("", max_length=100)):
        return invoke(service.snapshot, principal(request), engine=engine, search=search)

    @router.get("/tasks/{identifier}")
    def detail(identifier: str, request: Request):
        return invoke(service.task, principal(request), identifier)

    @router.get("/artifacts/{identifier}")
    def artifact(
        identifier: str, request: Request, kind: Literal["artifacts", "security_reports"] = "artifacts"
    ):
        return invoke(service.artifact, principal(request), identifier, kind)

    app.include_router(router)

    @app.get("/work-screen", include_in_schema=False)
    def redirect():
        return RedirectResponse("/work-screen/")

    @app.get("/work-screen/", include_in_schema=False)
    def page():
        root = Path(os.environ.get("HIVE_WEB_DIR", Path(__file__).resolve().parent.parent / "web/dist"))
        entry = root / "work-screen.html"
        if not entry.is_file():
            raise HTTPException(503, "工作大屏尚未构建。")
        return FileResponse(entry, headers={"Cache-Control": "no-store"})

    return service
