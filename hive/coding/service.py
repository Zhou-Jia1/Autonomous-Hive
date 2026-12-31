"""Durable coding jobs, current authority, resumable containers and model accounting."""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import secrets
import shutil
import sqlite3
import threading
import time
import uuid
import zipfile
from pathlib import Path

import psutil

from hive.identity import active_principal, membership_guard
from hive.mcp_client import tool_allowed
from hive.models import TaskCreate
from hive.provider import ModelProvider, ProviderError
from hive.store import AccessError, ConflictError, NotFoundError, Principal
from hive.task_creation import initial_task_record

from .engine import DockerEngine
from .models import CodingRunCreate
from .sources import copy_workspace, digest_tree, unpack_source

RUNS = "coding_runs"
SOURCES = "coding_sources"
ACTIVE = {"queued", "starting", "running", "cancel_requested"}
FINISHED = {"passed", "planned", "partial", "failed", "cancelled", "interrupted"}
REVISION = "633eab4696cc977f7a489350544a006a4a725395"


def canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


class CodingService:
    def __init__(self, store, vault, data_dir, *, engine=None):
        self.store, self.vault = store, vault
        self.root = Path(data_dir).resolve() / "coding"
        self.engine = engine or DockerEngine()
        self.worker_id = uuid.uuid4().hex
        self._tick_lock = threading.Lock()
        self._cursor = {}
        self._health = None
        self._health_at = 0

    def health(self):
        if self._health is None or time.monotonic() - self._health_at > 10:
            self._health = self.engine.health()
            self._health_at = time.monotonic()
        return {**self._health, "engine": "swarm", "revision": REVISION,
                "model_credentials": "backend_relay", "default_token_budget": None}

    def directory(self, row):
        return self.root / "runs" / row["tenant_id"] / row["id"]

    def _scan(self, filters):
        offset = 0
        while True:
            rows = self.store.query(RUNS, filters=filters, limit=1000, offset=offset)
            yield from rows
            if len(rows) < 1000:
                return
            offset += len(rows)

    def source_directory(self, row):
        return self.root / "sources" / row["tenant_id"] / row["id"]

    def _grant(self, principal, grant_id, permission, *, c=None):
        grant = self.store._get(c, "grants", grant_id, principal) if c is not None else self.store.get("grants", grant_id, principal)
        if grant["owner_id"] != principal.user_id and grant["scope"] != "team":
            raise AccessError("Coding grant unavailable.")
        if grant.get("revoked") or grant.get("expires_at") is not None and grant["expires_at"] <= time.time():
            raise AccessError("Coding grant revoked or expired.")
        if not tool_allowed(permission, grant.get("tools", [])):
            raise AccessError("The current grant does not include " + permission)
        return grant

    def _owned(self, principal, kind, identifier, *, c=None):
        item = self.store._get(c, kind, identifier, principal) if c is not None else self.store.get(kind, identifier, principal)
        if item["owner_id"] != principal.user_id:
            raise NotFoundError("Coding resource not found.")
        return item

    def admit(self, principal, run, *, c=None):
        if run["tenant_id"] != principal.tenant_id or run["owner_id"] != principal.user_id:
            raise AccessError("This coding task belongs to another account.")
        getter = lambda kind, identifier: self.store._get(c, kind, identifier, principal) if c is not None else self.store.get(kind, identifier, principal)
        self._grant(principal, run["grant_id"], "coding.run", c=c)
        provider = getter("providers", run["provider_id"])
        if not provider.get("enabled", True):
            raise AccessError("The model connection for this coding task is disabled.")
        task = getter("tasks", run["task_id"])
        from hive.access import admit_record
        admit_record("tasks", task)
        if run.get("origin_task_id"):
            getter("tasks", run["origin_task_id"])
        if task.get("grant_id") != run["grant_id"] or task.get("goal_version", 1) != run["task_goal_version"] or task.get("policy_version", 1) != run["task_policy_version"]:
            raise AccessError("The coding task goal or authorization context changed.")
        if task["status"] in {"paused", "cancelled", "failed"} and run["status"] in ACTIVE:
            raise AccessError("The parent task is paused or stopped.")
        if run.get("managed_task") and task.get("execution_engine") != "swarm":
            raise AccessError("The coding task execution binding changed.")
        return provider, task

    def upload(self, principal, content, name, grant_id):
        self._grant(principal, grant_id, "coding.run")
        row = self.store.create(SOURCES, {"name": Path(name).name[:200], "status": "importing"}, principal)
        try:
            directory, facts = unpack_source(content, self.source_directory(row))
            relative = directory.relative_to(self.source_directory(row)).as_posix()
            return self.store.update(SOURCES, row["id"], principal, {**facts, "source_subdirectory": relative, "status": "ready"})
        except Exception:
            self.store.update(SOURCES, row["id"], principal, {"status": "failed"})
            raise

    def from_workspace(self, principal, task, relative, operation_key):
        key = "workspace:" + task["id"] + ":" + operation_key
        row, created = self.store.create_once(SOURCES, {"name": relative, "status": "importing", "source_task_id": task["id"]},
                                              principal, key, task_id=task["id"])
        if not created:
            if row["status"] != "ready":
                raise ConflictError("The source snapshot is incomplete. Check the original receipt.")
            return row
        workspace = self.root.parent / "workspaces" / task["tenant_id"] / task["id"]
        try:
            _directory, facts = copy_workspace(relative, workspace, self.source_directory(row))
            return self.store.update(SOURCES, row["id"], principal, {**facts, "source_subdirectory": ".", "status": "ready"})
        except Exception:
            self.store.update(SOURCES, row["id"], principal, {"status": "failed"})
            raise

    def create(self, principal, request, key, *, task=None):
        body = request if isinstance(request, CodingRunCreate) else CodingRunCreate.model_validate(request)
        if not isinstance(key, str) or not key.strip() or len(key) > 200:
            raise ValueError("Coding requests require a valid Idempotency-Key.")
        fingerprint_input = {"request": body.model_dump(), "task_id": task["id"] if task else None}
        fingerprint = hashlib.sha256(canonical(fingerprint_input).encode()).hexdigest()
        identifier = hashlib.sha256(canonical([principal.tenant_id, principal.user_id, "coding", key]).encode()).hexdigest()
        with self.store._transaction() as c:
            membership_guard(self.store, c, principal.tenant_id)
            principal = active_principal(self.store, c, principal)
            if hasattr(self.store, "pool"):
                c.execute("SELECT pg_advisory_xact_lock(hashtextextended(?,0))", ("coding:create:" + identifier,))
            self._grant(principal, body.grant_id, "coding.run", c=c)
            provider = self.store._get(c, "providers", body.provider_id, principal)
            if not provider.get("enabled", True):
                raise AccessError("Select an enabled model connection.")
            source = self._owned(principal, SOURCES, body.repository_id, c=c)
            if source["status"] != "ready":
                raise ConflictError("Source snapshot pending.")
            previous = c.execute("SELECT * FROM documents WHERE kind=? AND id=?", (RUNS, identifier)).fetchone()
            if previous:
                previous = self.store._get(c, RUNS, identifier, principal)
                if previous["fingerprint"] != fingerprint:
                    raise ConflictError("Another coding request already used this idempotency key.")
                self.admit(principal, previous, c=c)
                return self.public(previous)
            if task:
                current = self.store._get(c, "tasks", task["id"], principal, write=True)
                if current.get("grant_id") != body.grant_id or current.get("lease_epoch") != task.get("lease_epoch"):
                    raise AccessError("Worker execution context changed.")
                if current["status"] in {"paused", "cancelled", "failed", "completed"}:
                    raise AccessError("This worker is paused or stopped.")
            else:
                _, fields = initial_task_record(TaskCreate(title=body.goal[:200], goal=body.goal, grant_id=body.grant_id,
                    provider_id=body.provider_id, token_budget=body.token_budget),
                    extra={"status": "waiting_external", "execution_engine": "swarm", "max_steps": None})
                current = self.store._create(c, "tasks", fields, principal, "private", None)
            root = current
            visited = set()
            while root.get("parent_id"):
                if root["id"] in visited:
                    raise ConflictError("Circular task dependency.")
                visited.add(root["id"])
                root = self.store._get(c, "tasks", root["parent_id"], principal)
            capacity = max(1, min(os.cpu_count() or 1, psutil.virtual_memory().available // (512 * 1024 * 1024)))
            job_capacity = max(1, min(capacity, 4 * 1024**3 // (512 * 1024 * 1024)))
            concurrency = min(body.max_concurrency or job_capacity, job_capacity)
            token = secrets.token_urlsafe(48)
            row = self.store._create(c, RUNS, {"request": body.model_dump(), "fingerprint": fingerprint,
                "goal": body.goal, "phase": body.phase, "status": "queued", "generation": 1,
                "repository_id": source["id"], "source_sha256": source["sha256"], "provider_id": body.provider_id,
                "origin_task_id": source.get("source_task_id"),
                "grant_id": body.grant_id, "root_task_id": root["id"], "managed_task": task is None,
                "task_goal_version": current.get("goal_version", 1), "task_policy_version": current.get("policy_version", 1),
                "relay_token": self.vault.seal(token), "relay_hash": hashlib.sha256(token.encode()).hexdigest(),
                "max_concurrency": concurrency, "memory_bytes": max(512 * 1024 * 1024, min(4 * 1024**3, concurrency * 512 * 1024 * 1024)),
                "cpu_limit": max(1, min(concurrency, os.cpu_count() or 1)), "model_calls": 0, "tokens_used": 0,
                "lease_until": 0, "result": None, "reason": None, "task_finalized": False}, principal, "private", current["id"], identifier)
            self.store._event(c, principal, current["id"], "coding.queued", {"run_id": row["id"], "engine_revision": REVISION})
            return self.public(row)

    @staticmethod
    def public(row):
        keys = ("id", "task_id", "origin_task_id", "goal", "phase", "status", "generation", "repository_id", "provider_id", "grant_id",
                "max_concurrency", "model_calls", "tokens_used", "result", "reason", "created_at", "updated_at", "started_at", "ended_at")
        return {**{key: row.get(key) for key in keys}, "engine": "swarm", "engine_revision": REVISION}

    def get(self, principal, identifier):
        row = self._owned(principal, RUNS, identifier)
        self.admit(principal, row)
        return self.public(row)

    def operation_result(self, principal, task_id, operation_key):
        key = task_id + ":" + operation_key
        identifier = hashlib.sha256(canonical([principal.tenant_id, principal.user_id, "coding", key]).encode()).hexdigest()
        try:
            run = self._owned(principal, RUNS, identifier)
        except NotFoundError:
            return None
        if run["task_id"] != task_id and run.get("origin_task_id") != task_id:
            raise AccessError("Coding credentials do not match the current task.")
        self.admit(principal, run)
        return self.public(run)

    def list(self, principal, *, limit=50, offset=0):
        rows = self.store.query(RUNS, principal, limit=limit, offset=offset, order_by=[("created_at", "desc")])
        result = []
        for row in rows:
            if row["owner_id"] != principal.user_id:
                continue
            try:
                self.admit(principal, row)
                result.append(self.public(row))
            except (AccessError, NotFoundError):
                continue
        return {"items": result, "limit": limit, "offset": offset, "next_offset": offset + len(rows) if len(rows) == limit else None}

    def cancel(self, principal, identifier, reason):
        self._owned(principal, RUNS, identifier)
        def change(current):
            if current["status"] in FINISHED:
                return {}
            return {"status": "cancel_requested", "reason": reason[:1000], "lease_until": 0}
        row = self.store.mutate(RUNS, identifier, principal, change)
        return self.public(row)

    def resume(self, principal, identifier, reason):
        row = self._owned(principal, RUNS, identifier)
        if row["status"] not in {"failed", "partial", "cancelled", "interrupted"}:
            raise ConflictError("Only failed, partially completed or stopped coding tasks can resume.")
        self.admit(principal, row)
        self.engine.stop(row)
        self.engine.remove(row)
        token = secrets.token_urlsafe(48)
        result = row.get("result") or {}
        changes = {"status": "queued", "reason": reason, "result": None, "lease_until": 0, "task_finalized": False,
                   "generation": row["generation"] + 1, "relay_token": self.vault.seal(token),
                   "relay_hash": hashlib.sha256(token.encode()).hexdigest(), "resume_run_id": result.get("runId")}
        with self.store._transaction() as c:
            current = self._owned(principal, RUNS, identifier, c=c)
            if current["version"] != row["version"]:
                raise ConflictError("The coding task changed before it could resume.")
            self.admit(principal, current, c=c)
            saved = self.store._update(c, current, principal, changes, current["version"])
            if row.get("managed_task"):
                task = self.store._get(c, "tasks", row["task_id"], principal, write=True)
                if task["status"] in {"cancelled", "failed", "blocked"}:
                    self.store._update(c, task, principal, {"status": "waiting_external", "error": None})
            return self.public(saved)

    def _system_update(self, row, changes, *, expected=None):
        # Lifecycle maintenance must also stop work for a suspended owner.
        # It never grants that owner read access or publishes revoked results.
        with self.store._transaction() as c:
            raw = c.execute("SELECT * FROM documents WHERE kind=? AND id=? AND tenant_id=?", (RUNS, row["id"], row["tenant_id"])).fetchone()
            if not raw:
                raise NotFoundError("Coding task not found.")
            current = self.store._document(raw)
            if expected is not None and current["version"] != expected:
                raise ConflictError("Coding task state changed.")
            actor = Principal(row["owner_id"], row["tenant_id"], "Coding run maintenance", "")
            return self.store._update(c, current, actor, changes, current["version"])

    def _mark_running(self, run):
        def transition(current):
            if current["generation"] != run["generation"] or current["status"] != "starting":
                raise ConflictError("The coding task stopped or changed during container startup.")
            return {"status": "running", "started_at": time.time(), "lease_until": 0}
        # Relay accounting may update this row before `docker run` returns.
        # Only the lifecycle and generation fence this confirmed launch.
        return self.store.system_mutate(RUNS, run["id"], run["tenant_id"], transition)

    def _prepare(self, principal, run):
        directory = self.directory(run)
        directory.mkdir(parents=True, exist_ok=True)
        source = self._owned(principal, SOURCES, run["repository_id"])
        source_path = self.source_directory(source) / source["source_subdirectory"]
        if digest_tree(source_path)["sha256"] != run["source_sha256"]:
            raise ConflictError("Source snapshot digest changed.")
        repository = directory / "repository"
        if not repository.exists():
            shutil.copytree(source_path, repository)
        request = run["request"]
        base = os.environ.get("HIVE_CODING_RELAY_BASE_URL", "http://host.docker.internal:8001/api/coding/relay")
        model = {"provider": "openai", "baseURL": base.rstrip("/") + "/" + run["id"] + "/v1",
                 "model": "hive-authorized-model", "apiKeyEnv": "HIVE_SWARM_MODEL_KEY"}
        config = {"planner": model, "worker": model, "integration": {**model, "maxTokens": None, "maxTurns": request["max_turns"], "maxWallSec": request["timeout_seconds"], "verifyAfterFix": True},
                  "maxConcurrency": run["max_concurrency"], "maxLogicRetries": 2, "heartbeatSec": 10, "leaseSec": 60,
                  "task": {"maxTokens": None, "maxTurns": request["max_turns"], "maxWallSec": request["timeout_seconds"],
                           "maxFiles": 10000, "maxLines": 1000000, "maxContextChars": 60000},
                  "run": {"maxCostUsd": None, "baseline": True, "baselinePolicy": "strict"},
                  "modelCall": {"timeoutSec": 300, "maxRetries": 0}, "worktree": {"linkNodeModules": True},
                  "commandPolicy": {"allow": ["node", "npm", "python", "python3", "git"],
                                    "deny": ["push", "remote", "reset --hard", "clean -fd"], "timeoutMs": 120000, "outputLimitBytes": 20000}}
        input_ = {"goal": run["goal"], "phase": run["phase"], "plan": request.get("plan"), "config": config,
                  "setup_commands": request["setup_commands"], "resume_run_id": run.get("resume_run_id")}
        (directory / "input.json").write_text(canonical(input_), encoding="utf-8")
        output = directory / "output"
        output.mkdir(exist_ok=True)
        for name in ("result.json", "engine-result.json"):
            file = output / name
            if file.exists():
                file.unlink()
        return directory

    def tick(self):
        if not self._tick_lock.acquire(blocking=False):
            return
        try:
            for state in ("cancel_requested", "running", "starting", "queued"):
                offset = self._cursor.get(state, 0)
                rows = self.store.query(RUNS, filters={"status": state}, limit=100, offset=offset)
                self._cursor[state] = offset + len(rows) if len(rows) == 100 else 0
                for run in rows:
                    try:
                        self._tick_one(run)
                    except (RuntimeError, ConflictError, ValueError, OSError, TimeoutError) as error:
                        # A dependency outage preserves the run for the next
                        # owned inspection. No unobserved operation is replayed.
                        import logging
                        logging.getLogger(__name__).warning("Coding maintenance deferred for %s (%s)", run["id"], type(error).__name__)
            for state in FINISHED:
                for run in self.store.query(RUNS, filters={"status": state, "task_finalized": False}, limit=100):
                    self._finish_task(run, state)
        finally:
            self._tick_lock.release()

    def _tick_one(self, run):
        if run["status"] == "cancel_requested":
            self.engine.stop(run)
            self._system_update(run, {"status": "cancelled", "ended_at": time.time(), "lease_until": 0}, expected=run["version"])
            self._finish_task(run, "cancelled")
            return
        try:
            principal = self.store.principal(run["owner_id"])
            self.admit(principal, run)
        except (AccessError, NotFoundError):
            self.engine.stop(run)
            self._system_update(run, {"status": "cancelled", "reason": "Account, task or grant no longer valid", "ended_at": time.time(), "lease_until": 0}, expected=run["version"])
            return
        if run["status"] == "queued":
            reserved = sum(item.get("memory_bytes", 0) for state in ("running", "starting")
                           for item in self._scan({"status": state}))
            if not self.health()["ready"] or psutil.virtual_memory().available - reserved < run["memory_bytes"]:
                return
            run = self._system_update(run, {"status": "starting", "lease_until": time.time() + 90,
                                           "worker_id": self.worker_id}, expected=run["version"])
            try:
                directory = self._prepare(principal, run)
            except (ValueError, ConflictError, OSError):
                self._system_update(run, {"status": "failed", "reason": "Source preparation or integrity check failed", "ended_at": time.time()}, expected=run["version"])
                return
            # Starting is durable before container creation. Its deterministic
            # name recovers a successful create whose response was lost.
            current = self.engine.inspect(run)
            if current is None:
                self.admit(principal, run)
                self.engine.start(run, directory, self.vault.open(run["relay_token"]))
            self._mark_running(run)
            return
        if run["status"] == "starting" and run.get("lease_until", 0) > time.time():
            return
        current = self.engine.inspect(run)
        if current is None:
            self._system_update(run, {"status": "interrupted", "reason": "Coding container missing. Workspace preserved for recovery.", "ended_at": time.time()}, expected=run["version"])
            return
        if current["running"]:
            started = run.get("started_at") or run.get("lease_until", time.time()) - 90
            if time.time() - started > run["request"]["timeout_seconds"]:
                self.engine.stop(run)
                self._system_update(run, {"status": "interrupted", "reason": "The coding run exceeded its time limit.", "ended_at": time.time()}, expected=run["version"])
            elif run["status"] == "starting":
                self._system_update(run, {"status": "running", "started_at": time.time(), "lease_until": 0}, expected=run["version"])
            return
        result_path = self.result_file(run, "result.json", required=False)
        if not result_path or result_path.stat().st_size > 2_000_000:
            result = {"state": "failed", "reason": "The runner returned no valid result."}
        else:
            try:
                result = json.loads(result_path.read_text(encoding="utf-8"))
            except (ValueError, UnicodeError):
                result = {"state": "failed", "reason": "Invalid result file format"}
            if not isinstance(result, dict):
                result = {"state": "failed", "reason": "The result must be a structured object."}
        state = result.get("state")
        if state == "passed":
            candidate = self.result_file(run, "candidate.zip", required=False)
            patch = self.result_file(run, "changes.patch", required=False)
            if run["phase"] != "run" or not result.get("integrationBranch") or not candidate or not patch or not zipfile.is_zipfile(candidate):
                result = {"state": "failed", "reason": "The result lacks a complete downloadable source candidate or patch."}
                state = "failed"
        elif state == "planned" and (run["phase"] != "plan" or not isinstance(result.get("plan"), dict) or not result["plan"].get("globalAcceptance")):
            result = {"state": "failed", "reason": "The plan is missing valid acceptance criteria or has an unexpected phase."}
            state = "failed"
        if state == "passed" and current["exit_code"] == 0:
            status = "passed"
        elif state == "planned" and current["exit_code"] == 0:
            status = "planned"
        elif result.get("integrationBranch"):
            status = "partial"
        else:
            status = "cancelled" if state == "stopped" else "failed"
        self.admit(principal, run)
        fresh = self._owned(principal, RUNS, run["id"])
        if fresh["generation"] != run["generation"] or fresh["status"] not in {"running", "starting"}:
            return
        saved = self._system_update(fresh, {"status": status, "result": result, "reason": result.get("reason"), "ended_at": time.time()}, expected=fresh["version"])
        self._finish_task(saved, status)
        self.engine.remove(run)

    def _finish_task(self, run, status):
        try:
            principal = self.store.principal(run["owner_id"])
            with self.store._transaction() as c:
                membership_guard(self.store, c, principal.tenant_id)
                principal = active_principal(self.store, c, principal)
                current = self._owned(principal, RUNS, run["id"], c=c)
                if current["generation"] != run["generation"] or current["status"] != status or current.get("task_finalized"):
                    return
                if status in {"passed", "planned"}:
                    self.admit(principal, current, c=c)
                task = self.store._get(c, "tasks", current["task_id"], principal, write=True)
                result = current.get("result") or {}
                if current.get("managed_task") and task["status"] not in {"paused", "cancelled"}:
                    if status in {"passed", "planned"}:
                        artifact = self.store._create(c, "artifacts", {
                            "summary": "Coding plan ready" if status == "planned" else "Candidate code passed the planned acceptance command",
                            "status": "verified", "output": {"coding_run_id": current["id"], "delivery": result.get("delivery", "plan"),
                                "changed_files": result.get("changed_files", []), "plan": result.get("plan") if status == "planned" else None,
                                "download": "/api/coding/runs/" + current["id"] + "/files/candidate.zip" if status == "passed" else None},
                            "evidence": ["coding:" + current["id"]], "lessons": []}, principal, "private", task["id"])
                        self.store._update(c, task, principal, {"status": "completed", "verified_artifact": artifact["id"],
                                           "memory_pending": status == "passed", "error": None})
                    else:
                        self.store._update(c, task, principal, {"status": "cancelled" if status == "cancelled" else "blocked",
                            "error": current.get("reason") or "Coding run needs recovery"})
                self.store._event(c, principal, current["task_id"], "coding." + status, {"run_id": current["id"], "status": status})
                self.store._update(c, current, principal, {"task_finalized": True})
        except (AccessError, NotFoundError, ConflictError):
            return

    def result_file(self, run, name, *, required=True):
        if name not in {"result.json", "plan.json", "changes.patch", "candidate.zip", "events.sqlite"}:
            raise NotFoundError("Deliverable not found.")
        job_root = self.directory(run).resolve()
        output = job_root / "output"
        if output.is_symlink() or getattr(output, "is_junction", lambda: False)():
            raise AccessError("Invalid delivery directory.")
        boundary = output.resolve()
        if not boundary.is_relative_to(job_root):
            raise AccessError("The delivery directory is outside the task workspace.")
        file = boundary / name
        if file.is_symlink() or not file.resolve().is_relative_to(boundary):
            raise AccessError("Invalid deliverable path.")
        if not file.is_file():
            if required:
                raise NotFoundError("The deliverable is not ready.")
            return None
        return file

    def events(self, principal, identifier, *, after=0, limit=100):
        run = self._owned(principal, RUNS, identifier)
        self.admit(principal, run)
        file = self.result_file(run, "events.sqlite", required=False)
        if not file:
            return {"items": [], "next_cursor": after}
        try:
            with sqlite3.connect(file.as_uri() + "?mode=ro", uri=True, timeout=2) as c:
                c.row_factory = sqlite3.Row
                rows = c.execute("""SELECT id,ts,runId,taskId,attempt,type,length(payload) AS payload_characters,
                    CASE WHEN length(payload)<=65536 THEN payload ELSE '{}' END AS payload
                    FROM events WHERE id>? ORDER BY id LIMIT ?""", (after, limit)).fetchall()
        except sqlite3.OperationalError:
            return {"items": [], "next_cursor": after, "retryable": True}
        items = [{**dict(row), "payload": json.loads(row["payload"]), "payload_truncated": row["payload_characters"] > 65536} for row in rows]
        return {"items": items, "next_cursor": items[-1]["id"] if items else after}

    async def relay(self, identifier, token, payload):
        # This endpoint accepts a per-job capability. It never exposes a
        # provider key or permits the caller to choose an upstream URL/model.
        rows = self.store.query(RUNS, filters={"id": identifier}, limit=1)
        if not rows:
            raise AccessError("Invalid coding model session.")
        run = rows[0]
        if not hmac.compare_digest(hashlib.sha256(token.encode()).hexdigest(), run["relay_hash"]):
            raise AccessError("Invalid coding model session.")
        if run["status"] not in {"starting", "running"}:
            raise AccessError("Coding model session ended.")
        principal = self.store.principal(run["owner_id"])
        provider, _task = self.admit(principal, run)
        if not isinstance(payload, dict) or not isinstance(payload.get("messages"), list) or not payload["messages"] or len(canonical(payload).encode()) > 2_000_000:
            raise ValueError("Malformed coding model request.")
        allowed = {"messages", "tools", "tool_choice", "reasoning_effort", "temperature", "response_format"}
        forwarded = {key: payload[key] for key in allowed if key in payload}
        forwarded.update(model=provider["model"], stream=False)
        forwarded[provider.get("output_token_parameter", "max_tokens")] = provider.get("max_output_tokens", 4096)
        if len(canonical(forwarded).encode()) > 2_000_000:
            raise ValueError("The coding request and its managed context exceed the transfer limit.")
        estimate = max(1, len(canonical(forwarded).encode()) // 3 + provider.get("max_output_tokens", 4096))
        reservation_id = uuid.uuid4().hex
        self.store.reserve_budget(principal, run["root_task_id"], run["grant_id"], reservation_id,
                                  estimate, time.time() + provider.get("timeout_seconds", 120) + 120)
        charged = 0
        try:
            # Recheck immediately before sending a billable external request.
            current_provider, _ = self.admit(principal, self._owned(principal, RUNS, identifier))
            if current_provider["version"] != provider["version"]:
                raise ConflictError("The model connection changed before dispatch.")
            charged = estimate
            response, _ = await ModelProvider().request(provider, self.vault.open(provider.get("api_key", "")), "chat/completions", forwarded)
            result = response.json()
            usage = result.get("usage", {})
            values = [usage.get("prompt_tokens"), usage.get("completion_tokens")]
            if all(type(value) is int and value >= 0 for value in values):
                charged = sum(values)
            self.admit(principal, self._owned(principal, RUNS, identifier))
            return result
        except ProviderError as error:
            if error.billable_tokens is not None:
                charged = error.billable_tokens
            raise
        finally:
            self.store.settle_budget(principal, reservation_id, charged)
            def account(current):
                return {"model_calls": current.get("model_calls", 0) + 1, "tokens_used": current.get("tokens_used", 0) + charged}
            self.store.system_mutate(RUNS, identifier, run["tenant_id"], account)
