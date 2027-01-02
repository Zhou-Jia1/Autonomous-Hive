"""Leased security universes over the existing Hive, tools and blackboard.

This runner owns lifetimes, never plans model work. Native workers retain their
dynamic genes, recursive spawning, independent verification and memory pipeline.
"""

from __future__ import annotations

import asyncio
import logging
import time
import uuid

import psutil

from hive.models import TaskCreate
from hive.store import AccessError, ConflictError, NotFoundError

from .repository import CHECKS, RUNS, owned, rows

LOG = logging.getLogger(__name__)


class SecurityRunner:
    def __init__(self, service):
        self.service, self.store, self.runtime = service, service.store, service.runtime
        self.worker_id = uuid.uuid4().hex
        self.running, self.native = {}, {}
        self.stopping, self.offset = False, 0
        self.capacity, self.last_maintenance = 1, 0

    async def close(self):
        self.stopping = True
        pending = [*self.running.values(), *self.native.values()]
        for task in pending:
            task.cancel()
        await asyncio.gather(*pending, return_exceptions=True)

    async def run_loop(self):
        while not self.stopping:
            try:
                await self.tick()
            except asyncio.CancelledError:
                raise
            except Exception:
                LOG.exception("Security queue maintenance deferred")
            await asyncio.sleep(0.4)

    def _capacity(self):
        memory, cpu = psutil.virtual_memory(), psutil.cpu_percent()
        provider_pressure = any(until > time.time() for until in self.runtime.provider_backoffs.values())
        if memory.percent > 88 or cpu > 85 or provider_pressure:
            self.capacity = max(1, self.capacity // 2)
        elif memory.percent < 75 and cpu < 65:
            self.capacity = min(self.capacity + 1, max(1, memory.available // (64 * 1024 * 1024)))
        # Native provider faults reduce the existing Hive capacity and record
        # provider backoff; neither is reset by this runner.
        return self.capacity

    async def tick(self):
        self.running = {key: task for key, task in self.running.items() if not task.done()}
        self.native = {key: task for key, task in self.native.items() if not task.done()}
        capacity = self._capacity()
        if time.monotonic() - self.last_maintenance > 5:
            await asyncio.to_thread(self.recover)
            self.last_maintenance = time.monotonic()
        for identifier, activity in self.running.items():
            found = await asyncio.to_thread(self.store.query, RUNS, filters={"id": identifier}, limit=1)
            if not found or found[0]["status"] != "running" or found[0].get("worker_id") != self.worker_id:
                activity.cancel()
        queued = await asyncio.to_thread(
            self.store.query,
            RUNS,
            filters={"status": "queued"},
            limit=100,
            offset=self.offset,
            order_by=[("created_at", "asc"), ("id", "asc")],
        )
        self.offset = self.offset + len(queued) if len(queued) == 100 else 0
        for item in queued:
            if len(self.running) >= capacity:
                break
            try:
                actor = self.store.principal(item["owner_id"])
                run, task = await asyncio.to_thread(self.claim, actor, item["id"])
                self.running[run["id"]] = asyncio.create_task(self.execute(actor, run, task))
            except ConflictError:
                continue
            except (AccessError, NotFoundError) as error:
                self.retire(item, str(error))

    def claim(self, actor, identifier):
        with self.service.repo.transaction() as c:
            actor = self.service.repo.admit(c, actor)
            run = self.service.get_run(actor, identifier, c=c)
            self.service.repo.lock(c, actor, "project:" + run["project_id"])
            self.service.repo.lock(c, actor, "run:" + identifier)
            run = self.service.get_run(actor, identifier, c=c)
            if run["status"] != "queued" or run.get("lease_until", 0) > time.time():
                raise ConflictError("安全运行已被其他执行器领取。")
            self.service._admit_run(c, actor, run)
            task = owned(self.store, c, actor, "tasks", run["task_id"])
            task = self.store._update(
                c,
                task,
                actor,
                {
                    "status": "running",
                    "lease_owner": self.worker_id,
                    "lease_until": time.time() + 180,
                    "lease_epoch": task.get("lease_epoch", 0) + 1,
                },
            )
            run = self.store._update(
                c,
                run,
                actor,
                {
                    "status": "running",
                    "worker_id": self.worker_id,
                    "lease_until": time.time() + 180,
                    "error": None,
                },
            )
            self.service.repo.event(
                c,
                actor,
                run["project_id"],
                "run.claimed",
                {"run_id": identifier, "generation": run["generation"]},
                task["id"],
            )
            return run, task

    def heartbeat_once(self, actor, snapshot):
        with self.service.repo.transaction() as c:
            actor = self.service.repo.admit(c, actor)
            self.service.repo.lock(c, actor, "project:" + snapshot["project_id"])
            self.service.repo.lock(c, actor, "run:" + snapshot["id"])
            _, _, run = self.service._admit_run(c, actor, snapshot)
            if run.get("worker_id") != self.worker_id:
                raise ConflictError("安全运行的执行器已被替代。")
            task = owned(self.store, c, actor, "tasks", run["task_id"])
            self.store._update(c, task, actor, {"lease_until": time.time() + 180})
            self.store._update(c, run, actor, {"lease_until": time.time() + 180})

    async def heartbeat(self, actor, run):
        while True:
            await asyncio.sleep(15)
            await asyncio.to_thread(self.heartbeat_once, actor, run)

    def finish(self, actor, snapshot, status, metrics=None, error=None, report_id=None):
        with self.service.repo.transaction() as c:
            actor = self.service.repo.admit(c, actor)
            self.service.repo.lock(c, actor, "project:" + snapshot["project_id"])
            self.service.repo.lock(c, actor, "run:" + snapshot["id"])
            _, _, run = self.service._admit_run(c, actor, snapshot)
            if run.get("worker_id") != self.worker_id:
                raise ConflictError("安全运行的执行器已被替代。")
            from .assurance import AssuranceService

            assurance = AssuranceService(self.service).evaluate_run(c, actor, run)
            if status == "completed" and assurance["status"] != "proved":
                status = "blocked"
                error = "检查回执已保存，但目标证明尚未达标；请查看验证与治理中心。"
            task = owned(self.store, c, actor, "tasks", run["task_id"])
            self.store._update(
                c,
                task,
                actor,
                {
                    "status": "completed" if status == "completed" else "blocked",
                    "lease_until": 0,
                    "last_summary": "安全检查与证据报告已保存。" if not error else error,
                    "error": error,
                    "report_id": report_id,
                    "assurance": assurance,
                },
            )
            result = self.store._update(
                c,
                run,
                actor,
                {
                    "status": status,
                    "lease_until": 0,
                    "worker_id": None,
                    "metrics": metrics or {},
                    "error": error,
                    "report_id": report_id,
                    "assurance": assurance,
                },
            )
            self.service.repo.event(
                c,
                actor,
                run["project_id"],
                "run.finished",
                {"run_id": run["id"], "status": status, "metrics": metrics or {}, "report_id": report_id},
                task["id"],
            )
            return result

    def retire(self, snapshot, reason):
        """Metadata-only retirement still works after identity/grant revocation."""
        with self.service.repo.trusted():

            def close_run(current):
                if (
                    current["generation"] != snapshot["generation"]
                    or current["status"] not in {"queued", "running"}
                    or current.get("worker_id") != snapshot.get("worker_id")
                    or (
                        current.get("worker_id") not in {None, self.worker_id}
                        and current.get("lease_until", 0) > time.time()
                    )
                ):
                    return {}
                return {"status": "failed", "error": reason[:2000], "lease_until": 0, "worker_id": None}

            result = self.store.system_mutate(RUNS, snapshot["id"], snapshot["tenant_id"], close_run)
            if result["status"] != "failed" or result["generation"] != snapshot["generation"]:
                return

            def close_task(current):
                if current.get("security_generation") != snapshot["generation"]:
                    return {}
                return {
                    "status": "blocked",
                    "error": reason[:2000],
                    "lease_until": 0,
                    "lease_epoch": current.get("lease_epoch", 0) + 1,
                }

            self.store.system_mutate("tasks", result["task_id"], result["tenant_id"], close_task)
            self.retire_children(result, reason)

    def retire_children(self, snapshot, reason):
        """Release old workers without converting them to the next generation."""
        with self.service.repo.read() as c:
            tasks = [
                self.store._document(row)
                for row in c.execute(
                    "SELECT * FROM documents WHERE kind='tasks' AND tenant_id=? AND owner_id=? AND "
                    + self.store._json_text_field("security_run_id")
                    + "=? AND "
                    + "CAST("
                    + self.store._json_text_field("security_generation")
                    + " AS INTEGER)=?",
                    (snapshot["tenant_id"], snapshot["owner_id"], snapshot["id"], snapshot["generation"]),
                )
            ]
        for task in tasks:
            if task["id"] == snapshot["task_id"]:
                continue
            activity = self.native.get(task["id"])
            if activity is not None and not activity.done():
                try:
                    activity.get_loop().call_soon_threadsafe(activity.cancel)
                except RuntimeError:
                    # A closed event loop has no live executor. Lease retirement
                    # must still complete in this watchdog thread.
                    LOG.warning("Security worker loop already closed for %s", task["id"])

            def close_child(current):
                if current.get("security_generation") != snapshot["generation"] or current["status"] in {
                    "completed",
                    "failed",
                    "cancelled",
                }:
                    return {}
                return {
                    "status": "cancelled" if snapshot["status"] == "stopped" else "blocked",
                    "lease_epoch": current.get("lease_epoch", 0) + 1,
                    "lease_until": 0,
                    "error": reason[:2000],
                }

            with self.service.repo.trusted():
                self.store.system_mutate("tasks", task["id"], task["tenant_id"], close_child)

    def recover(self):
        expired = self.store.query(
            RUNS, filters={"status": "running", "lease_until": ("lt", time.time())}, limit=100
        )
        for run in expired:
            if run["id"] not in self.running:
                self.retire(run, "执行服务中断；已有现场已保存。请核对未知操作后恢复，系统不会重放外部动作。")
        # Recover only this engine's reservations; other universes remain asleep.
        with self.store._read_snapshot() as c:
            entries = list(
                c.execute(
                    "SELECT * FROM documents WHERE kind='reservations' AND "
                    + self.store._json_text_field("status")
                    + "=? AND CAST("
                    + self.store._json_text_field("lease_until")
                    + " AS DOUBLE PRECISION)<? AND "
                    + self.store._json_text_field("root_id")
                    + " IN (SELECT id FROM documents WHERE kind='tasks' AND "
                    + self.store._json_text_field("execution_engine")
                    + "=?) ORDER BY created_at,id LIMIT 100",
                    ("reserved", time.time(), "security"),
                )
            )
        with self.service.repo.trusted():
            for item in entries:
                item = self.store._document(item)
                actor = self.store._system_principal(item["tenant_id"], item["owner_id"])
                self.store.settle_budget(actor, item["id"], item["amount"])

    async def execute(self, actor, run, task):
        beat = asyncio.create_task(self.heartbeat(actor, run))
        try:
            with self.service.repo.trusted():
                if run["execution"] in {"deterministic", "hybrid"}:
                    existing = self.service.workspace(actor, run["project_id"])["checks"]
                    for asset in run["assets"]:
                        for check in run["checks"]:
                            if any(
                                row["run_id"] == run["id"]
                                and row["asset_id"] == asset
                                and row["check_id"] == check
                                and row["status"] in {"passed", "observed"}
                                for row in existing
                            ):
                                continue
                            self.service.admit_task(actor, task, tool="security.check.execute")
                            await self.runtime.tools.execute(
                                actor,
                                task,
                                "security.check.execute",
                                {"asset_id": asset, "check_id": check},
                                f"security:{run['id']}:{run['generation']}:{asset}:{check}",
                            )
                if run["execution"] in {"hive", "hybrid"}:
                    await self.hive(actor, run, task)
                with self.service.repo.read() as c:
                    receipts = [
                        row
                        for row in rows(self.store, c, actor, CHECKS, run["project_id"])
                        if row["run_id"] == run["id"]
                    ]
                latest = {(row["asset_id"], row["check_id"]): row for row in receipts}
                receipts = list(latest.values())
                missing = sum(
                    (asset, check) not in latest for asset in run["assets"] for check in run["checks"]
                )
                metrics = {
                    "checks": len(receipts),
                    "unreviewed": missing,
                    "evidence": sum(len(row["evidence_ids"]) for row in receipts),
                    "findings": sum(len(row["finding_ids"]) for row in receipts),
                    "incomplete": missing
                    + sum(row["status"] not in {"passed", "observed", "candidate"} for row in receipts),
                }
                incomplete = metrics["incomplete"] > 0 or not receipts
                report = await asyncio.to_thread(
                    self.service.create_report,
                    actor,
                    run["project_id"],
                    {"run_id": run["id"], "title": "安全检查报告"},
                    f"automatic:{run['id']}:{run['generation']}",
                )
                self.finish(
                    actor,
                    run,
                    "completed_with_errors" if incomplete else "completed",
                    metrics,
                    "部分检查失败、跳过或未执行，请查看覆盖与证据。" if incomplete else None,
                    report["id"],
                )
        except asyncio.CancelledError:
            self.retire(run, "执行服务中断，已保留操作与证据；需核对后恢复。")
            raise
        except Exception as error:  # noqa: BLE001 - preserve one universe's failed checkpoint without stalling others
            LOG.warning("Security run %s stopped: %s", run["id"], type(error).__name__)
            self.retire(run, str(error))
        finally:
            beat.cancel()
            await asyncio.gather(beat, return_exceptions=True)
            current = self.store.system_get(RUNS, run["id"], run["tenant_id"])
            if current["status"] == "stopped" or current["generation"] != run["generation"]:
                # Stop already advanced the run generation. Retire only this
                # execution's old children, never a resumed generation's work.
                self.retire_children({**run, "status": "stopped"}, "所属安全运行已由用户停止。")

    async def hive(self, actor, run, task):
        self.service.admit_task(actor, task)
        child = self.runtime.create_task(
            actor,
            TaskCreate(
                title="安全分析",
                goal=(
                    run["goal"] + "\n依据security_blackboard自主分解、验证和归纳。"
                    "所有行动只用当前security工具并保留证据。配置观察和源码候选不能写成已确认漏洞。"
                    "未测项须保留；交付结构化报告与可复用的方法经验。"
                ),
                mode="hive",
                scope="private",
                grant_id=task["grant_id"],
                provider_id=task["provider_id"],
                token_budget=None,
                max_steps=task["max_steps"],
                output_schema={"type": "object"},
            ),
            parent_id=task["id"],
            root_id=task["id"],
            spawn_key=f"security-analysis:{run['id']}:{run['generation']}",
        )
        while True:
            self.service.admit_task(actor, task)
            # Scope maintenance to exactly one real Hive root. Runtime still owns
            # dependency wake-up, verifier publication and asynchronous distillation.
            await asyncio.to_thread(self.runtime.maintenance, root_ids={task["id"]})
            current = self.store.get("tasks", child["id"], actor)
            if current["status"] == "completed":
                return
            if current["status"] in {"blocked", "failed", "cancelled", "paused"}:
                raise ConflictError(current.get("error") or "安全分析工蜂已停止；现场已保存。")
            candidates = self.store.query(
                "tasks",
                actor,
                filters={
                    "root_id": task["id"],
                    "security_generation": run["generation"],
                    "status": "queued",
                    "next_run_at": ("lte", time.time()),
                    "lease_until": ("lte", time.time()),
                },
                limit=1000,
                order_by=[("priority", "desc"), ("created_at", "asc"), ("id", "asc")],
            )
            for row in candidates:
                self.native = {key: value for key, value in self.native.items() if not value.done()}
                provider_id = row.get("provider_id")
                if (
                    len(self.native) >= self.capacity
                    or self.runtime.provider_backoffs.get(provider_id, 0) > time.time()
                ):
                    continue
                if (
                    row["id"] == task["id"]
                    or row["id"] in self.native
                    or row.get("lease_until", 0) > time.time()
                    or row.get("next_run_at", 0) > time.time()
                ):
                    continue
                self.service.admit_task(actor, row)
                claimed = self.runtime.claim(actor, row["id"])
                self.native[row["id"]] = asyncio.create_task(self.native_turn(actor, claimed))
            await asyncio.sleep(0.3)

    async def native_turn(self, actor, task):
        with self.service.repo.trusted():
            try:
                for page in self.runtime._pending_operation_pages(actor, task["id"]):
                    for operation in page:
                        if operation["name"] in {"security.check.execute", "security.verification.execute"}:
                            # Existing proof is reusable; an absent proof is left
                            # for the native unknown-write barrier, never retried.
                            from .tools import operation_result

                            proof = operation_result(
                                self.service, actor, task, operation["operation_key"], operation["arguments"],
                                name=operation["name"]
                            )
                            if proof is not None:
                                await self.runtime.tools.execute(
                                    actor,
                                    task,
                                    operation["name"],
                                    operation["arguments"],
                                    operation["operation_key"],
                                )
                await self.runtime.execute_turn(actor, task)
            except (AccessError, ConflictError, NotFoundError):
                # A stop/generation change has already invalidated this worker.
                return
