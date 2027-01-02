"""Native security domain: current authority, real transactions and durable receipts."""

from __future__ import annotations

import hashlib
import json
import os
import time
import uuid
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

from hive.store import AccessError, ConflictError, NotFoundError
from hive.task_creation import initial_task_record

from . import contracts as commands
from .evidence import EvidenceArchive, projection, redact, redacted_url
from .policy import (
    bind_context,
    current_grant,
    normalize_targets,
    normalize_url,
    project_access,
    scope_digest,
    scope_matches,
    url_in_scope,
)
from .repository import (
    ASSETS,
    CHECKS,
    EVIDENCE,
    FINDINGS,
    PROJECTS,
    REPORTS,
    RUNS,
    TRAFFIC,
    Repository,
    owned,
    rows,
    stable,
)
from .review_summary import coverage_counts

CHECK_IDS = {
    "http.configuration",
    "http.response",
    "source.static_candidates",
    "traffic.review",
    "lab.http_fixture",
}
ACTIVE_RUNS = {"queued", "starting", "running"}


def validated(contract, body):
    return contract.model_validate(body.model_dump() if hasattr(body, "model_dump") else body).model_dump(
        mode="json"
    )


class SecurityService:
    def __init__(self, runtime):
        self.runtime, self.store, self.vault = runtime, runtime.store, runtime.vault
        self.data_dir = Path(
            getattr(runtime, "data_dir", None)
            or getattr(getattr(runtime, "tools", None), "data_dir", self.store.data_dir)
        ).resolve()
        self.repo = Repository(self.store)
        self.archive = EvidenceArchive(self.data_dir, self.vault)
        self.store._security_service = self
        platform = getattr(self.store, "_security_platform_repository", None) or getattr(
            self.store, "_assistant_platform_repository", None
        )
        if platform is None:
            from hive.platform_v1.persistence import PlatformRepository

            platform = PlatformRepository(self.store)
        self.store._security_platform_repository = platform

    def project(self, actor, identifier, c=None, execute=False):
        with self.repo.read(c) as conn:
            if getattr(conn, "transactional", False):
                self.repo.lock(conn, actor, "project:" + identifier)
            return project_access(self.store, conn, actor, identifier, execute=execute)

    def _resource(self, c, actor, kind, identifier, project_id=None):
        if getattr(c, "transactional", False):
            # PG's adapter locks SELECT * rows. Discover the immutable binding
            # without taking a resource row before its project advisory lock.
            pointer = c.execute(
                "SELECT data FROM documents WHERE kind=? AND id=? AND tenant_id=? AND owner_id=? AND scope='private'",
                (kind, identifier, actor.tenant_id, actor.user_id),
            ).fetchone()
            if pointer:
                binding = json.loads(pointer["data"]).get("project_id")
                if isinstance(binding, str):
                    self.project(actor, binding, c=c)
        item = owned(self.store, c, actor, kind, identifier)
        self.project(actor, item["project_id"], c=c)
        if project_id is not None and item["project_id"] != project_id:
            raise AccessError("关联对象必须属于同一个安全项目。")
        return item

    def _replayed(self, c, actor, result):
        if isinstance(result, dict) and set(result) == {"kind", "id"}:
            if result["kind"] == PROJECTS:
                return self.project(actor, result["id"], c=c)
            return self._resource(c, actor, result["kind"], result["id"])
        return result

    def _done(self, c, actor, command_id, body, result, project_id):
        self.repo.complete(
            c, actor, command_id, body, {"kind": result["kind"], "id": result["id"]}, project_id
        )
        return result

    def _project_fields(self, c, actor, data):
        grant = current_grant(self.store, c, actor, data["grant_id"])
        if not data["allowed_checks"] or set(data["allowed_checks"]) - CHECK_IDS:
            raise ValueError("项目须声明已注册的安全检查。")
        data = dict(data)
        data["allowed_checks"] = sorted(set(data["allowed_checks"]))
        if data["environment"] == "authorized_http":
            data["targets"] = normalize_targets(data["targets"], grant.get("domains", []))
            if data["source_ids"]:
                raise ValueError("HTTP项目不能隐式混入源码范围。")
        else:
            if data["targets"]:
                raise ValueError("隔离实验室和源码项目不得携带HTTP目标。")
            if data["environment"] == "source" and not data["source_ids"]:
                raise ValueError("源码项目必须绑定已有的私有源码上传。")
            if data["environment"] == "lab" and data["source_ids"]:
                raise ValueError("实验室项目只允许固定平台靶场。")
        if data.get("provider_id"):
            provider = self.store._get(c, "providers", data["provider_id"], actor)
            if not provider.get("enabled", True):
                raise AccessError("模型连接已停用。")
        data["context"] = bind_context(self.store, c, actor, data.get("assignment_id"))
        data["source_ids"] = sorted(set(data["source_ids"]))
        data["source_digests"] = {}
        for identifier in data["source_ids"]:
            source, directory = self._source(c, actor, identifier)
            from hive.coding.sources import digest_tree

            actual = digest_tree(directory)["sha256"]
            expected = source.get("tree_sha256") or source.get("sha256")
            if expected and expected != actual:
                raise ConflictError("源码内容已变化，请重新上传后创建项目。")
            data["source_digests"][identifier] = actual
        return data

    def create_project(self, actor, body, key):
        data = validated(commands.ProjectCreate, body)
        with self.repo.transaction() as c:
            actor = self.repo.admit(c, actor)
            command_id, replay = self.repo.command(c, actor, "project.create", "", data, key)
            if replay:
                return self._replayed(c, actor, replay)
            fields = self._project_fields(c, actor, data)
            item = self.store._create(c, PROJECTS, fields, actor, "private", None)
            self.repo.event(c, actor, item["id"], "project.created", {"project_id": item["id"]})
            return self._done(c, actor, command_id, data, item, item["id"])

    def list_projects(self, actor):
        with self.repo.read() as c:
            actor = self.store._read_actor(c, actor)
            result = []
            for doc in rows(self.store, c, actor, PROJECTS):
                try:
                    result.append(self.project(actor, doc["id"], c=c))
                except (AccessError, NotFoundError):
                    continue
            return result

    def update_project(self, actor, identifier, body, key):
        patch = validated(commands.ProjectPatch, body)
        requested = commands.ProjectPatch.model_validate(body)
        changes = requested.model_dump(mode="json", exclude_unset=True, exclude={"version"})
        if not changes or any(
            value is None for name, value in changes.items() if name not in {"provider_id", "assignment_id"}
        ):
            raise ValueError("请填写有效的项目变更。")
        with self.repo.transaction() as c:
            actor = self.repo.admit(c, actor)
            old = self.project(actor, identifier, c=c)
            self.repo.lock(c, actor, "project:" + identifier)
            command_id, replay = self.repo.command(c, actor, "project.update", identifier, patch, key)
            if replay:
                return self._replayed(c, actor, replay)
            old = self.project(actor, identifier, c=c)
            if old["version"] != patch["version"]:
                raise ConflictError("项目版本已变化，请刷新后再操作。")
            candidate = {name: old[name] for name in commands.ProjectCreate.model_fields}
            candidate.update(changes)
            if (
                "environment" in changes
                and "allowed_checks" not in changes
                and changes["environment"] != old["environment"]
            ):
                candidate["allowed_checks"] = {
                    "lab": ["lab.http_fixture"],
                    "source": ["source.static_candidates"],
                    "authorized_http": ["http.configuration"],
                }[changes["environment"]]
            fields = self._project_fields(c, actor, candidate)
            if fields["context"] != old.get("context"):
                raise AccessError("现有项目不能转移组织任职上下文，请在新的上下文创建项目。")
            item = self.store._update(c, old, actor, fields, patch["version"])
            self.repo.event(c, actor, identifier, "project.updated", {"version": item["version"]})
            return self._done(c, actor, command_id, patch, item, identifier)

    def _add_asset(self, c, actor, project, data, *, internal=False):
        grant = current_grant(self.store, c, actor, project["grant_id"])
        environment = project.get("environment", "authorized_http")
        asset_type = data.get("asset_type", "url")
        if asset_type == "url":
            url = normalize_url(data.get("url"))
            if environment != "authorized_http" or not url_in_scope(
                url, project["targets"], grant.get("domains", [])
            ):
                raise AccessError("资产URL超出项目与当前授权的交集。")
            # Query values may contain session secrets; an asset is a path, not captured traffic.
            if "?" in url:
                raise ValueError("资产URL不保存查询值，请以脱敏流量作为证据。")
            fields = {"url": url}
            identity = url
        elif asset_type == "source":
            identifier = data.get("source_id")
            if environment != "source" or identifier not in project.get("source_ids", []):
                raise AccessError("源码资产必须在项目明确绑定的源码范围内。")
            self._source(c, actor, identifier)
            fields, identity = {"source_id": identifier}, identifier
        elif asset_type == "lab":
            if environment != "lab" or not internal:
                raise AccessError("实验室资产由平台创建，不接受用户地址。")
            fields, identity = {"fixture_id": "http_fixture_v1", "platform_managed": True}, "http_fixture_v1"
        elif asset_type == "traffic":
            traffic = self._resource(c, actor, TRAFFIC, data.get("traffic_id"), project["id"])
            if environment != "authorized_http":
                raise AccessError("流量资产必须属于HTTP授权项目。")
            fields, identity = (
                {"traffic_id": traffic["id"], "evidence_id": traffic["evidence_id"]},
                traffic["id"],
            )
        else:
            raise ValueError("未知安全资产类型。")
        identifier = stable(actor.tenant_id, actor.user_id, project["id"], asset_type, identity)
        self.repo.lock(c, actor, identifier)
        old = c.execute("SELECT id FROM documents WHERE kind=? AND id=?", (ASSETS, identifier)).fetchone()
        if old:
            return self._resource(c, actor, ASSETS, identifier, project["id"])
        item = self.store._create(
            c,
            ASSETS,
            {
                "project_id": project["id"],
                "asset_type": asset_type,
                "label": data.get("label") or identity,
                "discovery_source": "platform" if internal else "user",
                **fields,
            },
            actor,
            "private",
            None,
            identifier,
        )
        self.repo.event(c, actor, project["id"], "asset.added", {"asset_id": item["id"]})
        return item

    def add_asset(self, actor, project_id, body, key):
        data = validated(commands.AssetCreate, body)
        with self.repo.transaction() as c:
            actor = self.repo.admit(c, actor)
            self.repo.lock(c, actor, "project:" + project_id)
            project = self.project(actor, project_id, c=c)
            command_id, replay = self.repo.command(c, actor, "asset.add", project_id, data, key)
            if replay:
                return self._replayed(c, actor, replay)
            item = self._add_asset(c, actor, project, data)
            return self._done(c, actor, command_id, data, item, project_id)

    def list_assets(self, actor, project_id):
        with self.repo.read() as c:
            self.project(actor, project_id, c=c)
            return rows(self.store, c, actor, ASSETS, project_id)

    def create_run(self, actor, project_id, body, key, c=None):
        data = validated(commands.RunCreate, body)
        with self.repo.transaction(c) as c:  # noqa: PLR1704 - transaction sharing is the public domain contract
            actor = self.repo.admit(c, actor)
            project = self.project(actor, project_id, c=c, execute=True)
            self.repo.lock(c, actor, "project:" + project_id)
            project = self.project(actor, project_id, c=c, execute=True)
            command_id, replay = self.repo.command(c, actor, "run.create", project_id, data, key)
            if replay:
                return self._replayed(c, actor, replay)
            grant = current_grant(self.store, c, actor, project["grant_id"], execute=True)
            assets = data["assets"] or [
                asset["id"] for asset in rows(self.store, c, actor, ASSETS, project_id)
            ]
            if not assets and project["environment"] == "lab":
                assets = [self._add_asset(c, actor, project, {"asset_type": "lab"}, internal=True)["id"]]
            if not assets and project["environment"] == "source":
                assets = [
                    self._add_asset(c, actor, project, {"asset_type": "source", "source_id": source_id})["id"]
                    for source_id in project["source_ids"]
                ]
            if not assets and project["environment"] == "authorized_http":
                for target in project["targets"]:
                    url = target["url"].rstrip("/") + target["path_prefix"]
                    assets.append(self._add_asset(c, actor, project, {"url": url})["id"])
            checks = sorted(set(data["checks"] or project["allowed_checks"]))
            if not checks or set(checks) - set(project["allowed_checks"]):
                raise AccessError("运行检查超出项目允许的检查。")
            for identifier in assets:
                self._resource(c, actor, ASSETS, identifier, project_id)
            if data["execution"] != "deterministic":
                if not project.get("provider_id"):
                    raise AccessError("蜂巢模式需要可用且已配置的模型连接。")
                provider = self.store._get(c, "providers", project["provider_id"], actor)
                if not provider.get("enabled", True):
                    raise AccessError("蜂巢模型连接已停用。")
            run_id, task_id = uuid.uuid4().hex, uuid.uuid4().hex
            digest = scope_digest(project, grant)
            directory = self.data_dir / "security" / "runs" / actor.tenant_id / run_id
            directory.mkdir(parents=True, exist_ok=True)
            _, record = initial_task_record(
                {
                    "title": project["name"],
                    "goal": data["goal"],
                    "mode": "hive",
                    "grant_id": project["grant_id"],
                    "provider_id": project.get("provider_id"),
                    "acceptance": [],
                    "output_schema": {"type": "object"},
                    "max_steps": 100,
                    "priority": 0,
                    "token_budget": None,
                },
                extra={
                    "engine": "security",
                    "execution_engine": "security",
                    "root_id": task_id,
                    "security_project_id": project_id,
                    "security_run_id": run_id,
                    "security_scope_digest": digest,
                    "scope_digest": digest,
                    "security_generation": 1,
                },
            )
            self.store._create(c, "tasks", record, actor, "private", None, task_id)
            item = self.store._create(
                c,
                RUNS,
                {
                    "project_id": project_id,
                    "root_task_id": task_id,
                    "status": "queued",
                    "generation": 1,
                    "scope_digest": digest,
                    "assets": sorted(set(assets)),
                    "checks": checks,
                    "goal": data["goal"],
                    "execution": data["execution"],
                    "workspace": str(directory.relative_to(self.data_dir)),
                    "lease_until": 0,
                    "worker_id": None,
                    "metrics": {},
                    "retest_of": None,
                },
                actor,
                "private",
                task_id,
                run_id,
            )
            self.repo.event(c, actor, project_id, "run.created", {"run_id": run_id, "generation": 1}, task_id)
            return self._done(c, actor, command_id, data, item, project_id)

    def get_run(self, actor, identifier, c=None):
        with self.repo.read(c) as conn:
            return self._resource(conn, actor, RUNS, identifier)

    def _admit_run(self, c, actor, run):
        current = self.get_run(actor, run["id"], c=c)
        project = self.project(actor, current["project_id"], c=c, execute=True)
        grant = current_grant(self.store, c, actor, project["grant_id"], execute=True)
        if current["generation"] != run.get("generation") or current["status"] not in ACTIVE_RUNS:
            raise ConflictError("安全运行已停止或执行代际已变化。")
        if (
            not scope_matches(current["scope_digest"], project, grant)
            or run.get("scope_digest") != current["scope_digest"]
        ):
            raise AccessError("项目或授权范围已变化，旧运行不能继续执行。")
        task = owned(self.store, c, actor, "tasks", current["task_id"])
        if any(
            task.get(field) != value
            for field, value in {
                "security_project_id": project["id"],
                "security_run_id": current["id"],
                "security_scope_digest": current["scope_digest"],
                "security_generation": current["generation"],
                "engine": "security",
            }.items()
        ):
            raise AccessError("安全根任务的项目、运行或范围绑定已经失效。")
        if task.get("status") in {"paused", "cancelled", "failed", "completed"}:
            raise ConflictError("安全根任务已停止。")
        if current.get("worker_id") and current.get("lease_until", 0) <= time.time():
            raise ConflictError("安全执行租约已经到期。")
        return project, grant, current

    def admit_execution(self, actor, run, asset, url=None, method="GET"):
        if method.upper() not in {"GET", "HEAD", "OPTIONS"}:
            raise AccessError("内置安全HTTP适配器只允许只读请求。")
        with self.repo.read() as c:
            project, grant, current = self._admit_run(c, actor, run)
            actual = self._resource(c, actor, ASSETS, asset["id"], project["id"])
            if actual["id"] not in current["assets"]:
                raise AccessError("资产不在本次运行的明确范围内。")
            if actual["asset_type"] == "url":
                if not url_in_scope(url or actual["url"], project["targets"], grant.get("domains", [])):
                    raise AccessError("HTTP动作超出项目与授权的范围交集。")
            elif actual["asset_type"] == "lab":
                if project["environment"] != "lab" or not actual.get("platform_managed") or url:
                    raise AccessError("隔离实验室只接受平台固定适配器。")
            elif actual["asset_type"] == "source" and (
                project["environment"] != "source"
                or actual.get("source_id") not in project["source_ids"]
                or url
            ):
                raise AccessError("源码资产不允许网络动作。")
            elif actual["asset_type"] == "traffic":
                traffic = self._resource(c, actor, TRAFFIC, actual["traffic_id"], project["id"])
                if traffic.get("run_id") not in {None, run["id"]} or url:
                    raise AccessError("流量资产不属于本次运行或不允许网络动作。")
            return {"project": project, "grant": grant, "run": current, "asset": actual}

    def admit_task(self, actor, task, tool=None, *, c=None):
        with self.repo.read(c) as c:  # noqa: PLR1704 - share the caller's transaction without a second snapshot
            current = owned(self.store, c, actor, "tasks", task["id"])
            current_task = current
            seen = set()
            while not current.get("security_run_id"):
                identifier = current.get("root_id") if current.get("root_id") != current["id"] else None
                identifier = identifier or current.get("parent_id")
                if not identifier:
                    return None
                if identifier in seen:
                    raise AccessError("任务祖先关联形成环路。")
                seen.add(identifier)
                current = owned(self.store, c, actor, "tasks", identifier)
            run = self.get_run(actor, current["security_run_id"], c=c)
            project, grant, current_run = self._admit_run(c, actor, run)
            expected = {
                "security_project_id": project["id"],
                "security_run_id": current_run["id"],
                "security_generation": current_run["generation"],
                "security_scope_digest": current_run["scope_digest"],
            }
            if any(
                snapshot.get(field) != value
                for snapshot in (task, current_task)
                for field, value in expected.items()
            ):
                raise ConflictError("安全工蜂属于旧执行代际或项目范围，不能继续执行。")
            if current_task.get("status") in {"paused", "cancelled", "failed", "completed"}:
                raise ConflictError("安全工蜂已经停止。")
            if task.get("lease_epoch") != owned(self.store, c, actor, "tasks", task["id"]).get("lease_epoch"):
                raise ConflictError("安全工蜂租约已被替代。")
            if tool:
                if not tool.startswith("security."):
                    raise AccessError("安全任务只允许明确限定的安全工具。")
                current_grant(self.store, c, actor, grant["id"], execute=True, tool=tool)
            return {"project": project, "grant": grant, "run": current_run}

    def _control_run(self, actor, identifier, body, key, action):
        data = validated(commands.RunControl, body)
        with self.repo.transaction() as c:
            actor = self.repo.admit(c, actor)
            run = self.get_run(actor, identifier, c=c)
            self.repo.lock(c, actor, "run:" + identifier)
            command_id, replay = self.repo.command(c, actor, "run." + action, identifier, data, key)
            if replay:
                return self._replayed(c, actor, replay)
            run = self.get_run(actor, identifier, c=c)
            if run["version"] != data["version"]:
                raise ConflictError("运行版本已变化。")
            if action == "resume":
                project = self.project(actor, run["project_id"], c=c, execute=True)
                grant = current_grant(self.store, c, actor, project["grant_id"], execute=True)
                if run["status"] not in {"stopped", "blocked", "failed"}:
                    raise ConflictError("只能恢复已停止、失败或阻塞的安全运行。")
                if not scope_matches(run["scope_digest"], project, grant):
                    raise ConflictError("范围已变化，请创建新运行。")
                from .recovery import require_resumable

                require_resumable(self, c, actor, run)
                status, task_status = "queued", "queued"
            else:
                if run["status"] not in ACTIVE_RUNS | {"blocked"}:
                    raise ConflictError("当前安全运行不可停止。")
                status, task_status = "stopped", "paused"
            generation = run["generation"] + 1
            item = self.store._update(
                c,
                run,
                actor,
                {"status": status, "generation": generation, "worker_id": None, "lease_until": 0},
                data["version"],
            )
            task = owned(self.store, c, actor, "tasks", run["task_id"])
            self.store._update(
                c,
                task,
                actor,
                {
                    "status": task_status,
                    "security_generation": generation,
                    "lease_epoch": task.get("lease_epoch", 0) + 1,
                    "lease_until": 0,
                    "next_run_at": time.time(),
                },
            )
            self.repo.event(
                c,
                actor,
                run["project_id"],
                "run." + action,
                {"run_id": identifier, "generation": generation},
                run["task_id"],
            )
            return self._done(c, actor, command_id, data, item, run["project_id"])

    def stop_run(self, actor, identifier, body, key):
        return self._control_run(actor, identifier, body, key, "stop")

    def resume_run(self, actor, identifier, body, key):
        return self._control_run(actor, identifier, body, key, "resume")

    def retest_run(self, actor, identifier, body, key):
        with self.repo.transaction() as c:
            actor = self.repo.admit(c, actor)
            original = self.get_run(actor, identifier, c=c)
            requested = dict(body)
            command_id, replay = self.repo.command(c, actor, "run.retest", identifier, requested, key)
            if replay:
                return self._replayed(c, actor, replay)
            if "version" in requested and requested.pop("version") != original["version"]:
                raise ConflictError("原运行版本已变化。")
            data = {
                "assets": original["assets"],
                "checks": original["checks"],
                "goal": original["goal"],
                "execution": original["execution"],
                **requested,
            }
            result = self.create_run(
                actor, original["project_id"], data, "retest:" + identifier + ":" + key, c=c
            )
            result = self.store._update(c, result, actor, {"retest_of": identifier})
            self.repo.event(
                c,
                actor,
                original["project_id"],
                "run.retest",
                {"run_id": result["id"], "retest_of": identifier},
            )
            return self._done(c, actor, command_id, dict(body), result, original["project_id"])

    def _references(self, c, actor, project_id, data):
        run = self._resource(c, actor, RUNS, data["run_id"], project_id) if data.get("run_id") else None
        asset = (
            self._resource(c, actor, ASSETS, data["asset_id"], project_id) if data.get("asset_id") else None
        )
        if run and asset and asset["id"] not in run["assets"]:
            raise AccessError("证据资产不属于关联运行。")
        if run and data.get("check_id") and data["check_id"] not in run["checks"]:
            raise AccessError("证据检查不属于关联运行。")
        for identifier in data.get("evidence_ids") or []:
            proof = self._resource(c, actor, EVIDENCE, identifier, project_id)
            if run and proof.get("run_id") != run["id"]:
                raise AccessError("问题证据必须属于同一次运行。")
            if asset and proof.get("asset_id") != asset["id"]:
                raise AccessError("问题证据必须属于同一资产。")
        return run, asset

    def record_evidence(self, actor, project_id, body, key, c=None):
        data = validated(commands.EvidenceCreate, body)
        with self.repo.transaction(c) as conn:
            actor = self.repo.admit(conn, actor)
            self.repo.lock(conn, actor, "project:" + project_id)
            self.project(actor, project_id, c=conn)
            command_id, replay = self.repo.command(conn, actor, "evidence.record", project_id, data, key)
            if replay:
                return self._replayed(conn, actor, replay)
            run, _ = self._references(conn, actor, project_id, data)
            digest, size = self.archive.save(actor, data["content"])
            fields = {name: value for name, value in data.items() if name not in {"content", "metadata"}}
            item = self.store._create(
                conn,
                EVIDENCE,
                {
                    **fields,
                    "project_id": project_id,
                    "sha256": digest,
                    "size_bytes": size,
                    "projection": projection(data["content"], data["media_type"]),
                    "metadata": redact(data["metadata"]),
                    "origin": "captured_or_imported",
                    "immutable": True,
                },
                actor,
                "private",
                run["task_id"] if run else None,
            )
            self.repo.event(
                conn,
                actor,
                project_id,
                "evidence.recorded",
                {"evidence_id": item["id"], "sha256": digest},
                run["task_id"] if run else None,
            )
            return self._done(conn, actor, command_id, data, item, project_id)

    def get_evidence(self, actor, identifier):
        with self.repo.read() as c:
            return self._resource(c, actor, EVIDENCE, identifier)

    def evidence_content(self, actor, identifier):
        with self.repo.read() as c:
            item = self._resource(c, actor, EVIDENCE, identifier)
            return self.archive.read(actor, item["sha256"])

    def create_finding(self, actor, project_id, body, key, *, task=None):
        data = validated(commands.FindingCreate, body)
        with self.repo.transaction() as c:
            actor = self.repo.admit(c, actor)
            self.repo.lock(c, actor, "project:" + project_id)
            self.project(actor, project_id, c=c)
            if task is not None:
                from .access import _admit_positive_creation

                context = _admit_positive_creation(self.store, c, actor, task)
                if context["project"]["id"] != project_id or context["run"]["id"] != data.get("run_id"):
                    raise AccessError("工蜂问题候选必须绑定当前项目和同一次安全运行。")
            command_id, replay = self.repo.command(c, actor, "finding.create", project_id, data, key)
            if replay:
                return self._replayed(c, actor, replay)
            run, _ = self._references(c, actor, project_id, data)
            if data["classification"] == "observation" and data["severity"] != "info":
                raise ValueError("配置观察只能使用info级别，未经独立验证不能升级漏洞。")
            item = self.store._create(
                c,
                FINDINGS,
                {
                    **data,
                    "project_id": project_id,
                    "status": "open",
                    "verification": None,
                    "origin": "hive_proposal" if task is not None else "user",
                    "source_task_id": task["id"] if task is not None else None,
                    "generation": task.get("security_generation") if task is not None else None,
                    "fingerprint": stable(
                        project_id, data.get("asset_id"), data["classification"], data["title"]
                    ),
                },
                actor,
                "private",
                run["task_id"] if run else None,
            )
            self.repo.event(
                c,
                actor,
                project_id,
                "finding.created",
                {"finding_id": item["id"], "classification": item["classification"]},
            )
            return self._done(c, actor, command_id, data, item, project_id)

    def get_finding(self, actor, identifier):
        with self.repo.read() as c:
            return self._resource(c, actor, FINDINGS, identifier)

    def update_finding(self, actor, identifier, body, key):
        data = validated(commands.FindingPatch, body)
        changes = commands.FindingPatch.model_validate(body).model_dump(
            mode="json", exclude_unset=True, exclude={"version", "reason"}
        )
        with self.repo.transaction() as c:
            actor = self.repo.admit(c, actor)
            old = self._resource(c, actor, FINDINGS, identifier)
            self.repo.lock(c, actor, "project:" + old["project_id"])
            self.repo.lock(c, actor, "finding:" + identifier)
            command_id, replay = self.repo.command(c, actor, "finding.update", identifier, data, key)
            if replay:
                return self._replayed(c, actor, replay)
            old = self._resource(c, actor, FINDINGS, identifier)
            if not changes or any(value is None for value in changes.values()):
                raise ValueError("请提供有效的问题变更。")
            candidate = {**old, **changes}
            self._references(c, actor, old["project_id"], candidate)
            if old["classification"] == "observation" and candidate["severity"] != "info":
                raise ValueError("配置观察不能由文字或人工级别调整升级为漏洞。")
            if changes.get("status") in {"risk_accepted", "fixed", "false_positive"} and not data.get(
                "reason"
            ):
                raise ValueError("风险接受、修复和误报必须分别记录原因。")
            if data.get("reason"):
                changes["state_reason"] = data["reason"]
            item = self.store._update(c, old, actor, changes, data["version"])
            self.repo.event(
                c,
                actor,
                old["project_id"],
                "finding.updated",
                {"finding_id": identifier, "status": item["status"], "version": item["version"]},
            )
            return self._done(c, actor, command_id, data, item, old["project_id"])

    def record_check_result(self, actor, run_id, asset_id, check_id, result, key, *, generation=None):
        if result.get("status") not in {"passed", "observed", "failed", "skipped", "blocked"}:
            raise ValueError("检查回执状态无效。")
        data = {"asset_id": asset_id, "check_id": check_id, "result": result, "generation": generation}
        with self.repo.transaction() as c:
            actor = self.repo.admit(c, actor)
            run = self.get_run(actor, run_id, c=c)
            self.repo.lock(c, actor, "project:" + run["project_id"])
            self.repo.lock(c, actor, "run:" + run_id)
            command_id, replay = self.repo.command(c, actor, "check.result", run_id, data, key)
            if replay:
                return self._replayed(c, actor, replay)
            project, _, run = self._admit_run(c, actor, run)
            if generation is not None and run["generation"] != generation:
                raise ConflictError("迟到的检查结果属于旧执行代际。")
            if asset_id not in run["assets"] or check_id not in run["checks"]:
                raise AccessError("检查结果不属于运行允许的资产与检查。")
            self._resource(c, actor, ASSETS, asset_id, project["id"])
            evidence_ids, finding_ids = [], []
            for index, proof in enumerate(result.get("evidence", [])):
                fields = {**proof, "run_id": run_id, "asset_id": asset_id, "check_id": check_id}
                archived = self.record_evidence(actor, project["id"], fields, f"{key}:evidence:{index}", c=c)
                evidence_ids.append(archived["id"])
            for index, observation in enumerate(result.get("observations", [])):
                classification = observation.get("classification", "observation")
                if classification not in {"observation", "candidate"}:
                    raise ValueError("检查观察不能自行声明为已确认漏洞。")
                severity = observation.get("severity", "info")
                if severity != "info" and classification == "observation":
                    raise ValueError("配置观察不能自动升级严重漏洞。")
                fields = validated(
                    commands.FindingCreate,
                    {
                        "title": observation["title"],
                        "description": observation.get("description", ""),
                        "classification": classification,
                        "severity": severity,
                        "run_id": run_id,
                        "asset_id": asset_id,
                        "evidence_ids": evidence_ids,
                    },
                )
                location = {
                    name: observation[name]
                    for name in ("path", "line", "rule_id", "cookie_index", "entry_index")
                    if name in observation
                }
                for name, value in location.items():
                    if name in {"line", "cookie_index", "entry_index"}:
                        if type(value) is not int or value < 0:
                            raise ValueError("候选位置必须为有效非负整数。")
                    elif not isinstance(value, str) or len(value) > 500:
                        raise ValueError("候选位置必须为有限字符串。")
                fingerprint = stable(
                    project["id"], run_id, asset_id, check_id, classification, fields["title"], location
                )
                finding_id = stable("check-finding", fingerprint)
                existing = c.execute(
                    "SELECT id FROM documents WHERE kind=? AND id=?", (FINDINGS, finding_id)
                ).fetchone()
                if existing:
                    finding = self._resource(c, actor, FINDINGS, finding_id, project["id"])
                else:
                    finding = self.store._create(
                        c,
                        FINDINGS,
                        {
                            **fields,
                            "project_id": project["id"],
                            "check_id": check_id,
                            "status": "open",
                            "verification": None,
                            "origin": "check_receipt",
                            "fingerprint": fingerprint,
                            "location": location,
                        },
                        actor,
                        "private",
                        run["task_id"],
                        finding_id,
                    )
                finding_ids.append(finding["id"])
            receipt = self.store._create(
                c,
                CHECKS,
                {
                    "project_id": project["id"],
                    "run_id": run_id,
                    "asset_id": asset_id,
                    "check_id": check_id,
                    "generation": run["generation"],
                    "status": result["status"],
                    "receipt_key": key,
                    "evidence_ids": evidence_ids,
                    "finding_ids": finding_ids,
                    "metrics": redact(result.get("metrics", {})),
                    "error": redact(result.get("error")),
                    "reason": redact(result.get("reason")),
                },
                actor,
                "private",
                run["task_id"],
            )
            self.repo.event(
                c,
                actor,
                project["id"],
                "check.recorded",
                {
                    "run_id": run_id,
                    "receipt_id": receipt["id"],
                    "asset_id": asset_id,
                    "check_id": check_id,
                    "status": receipt["status"],
                    "evidence_ids": evidence_ids,
                    "finding_ids": finding_ids,
                },
                run["task_id"],
            )
            # The worker owns claim/completion state, not a partial result writer.
            return self._done(c, actor, command_id, data, receipt, project["id"])

    def import_traffic(self, actor, project_id, body, key):
        data = validated(commands.TrafficImport, body)
        entries = data["har"].get("log", {}).get("entries")
        if not isinstance(entries, list) or not entries or len(entries) > 1000:
            raise ValueError("HAR必须含1至1000条真实流量记录。")
        with self.repo.transaction() as c:
            actor = self.repo.admit(c, actor)
            self.repo.lock(c, actor, "project:" + project_id)
            project = self.project(actor, project_id, c=c)
            command_id, replay = self.repo.command(c, actor, "traffic.import", project_id, data, key)
            if replay:
                return {
                    "traffic": [
                        self._resource(c, actor, TRAFFIC, identifier, project_id)
                        for identifier in replay["traffic_ids"]
                    ]
                }
            grant = current_grant(self.store, c, actor, project["grant_id"])
            run = self._resource(c, actor, RUNS, data["run_id"], project_id) if data.get("run_id") else None
            for entry in entries:
                url = entry.get("request", {}).get("url") if isinstance(entry, dict) else None
                if project["environment"] != "authorized_http" or not url_in_scope(
                    url, project["targets"], grant.get("domains", [])
                ):
                    raise AccessError("HAR包含未获当前项目授权的目标。")
            traffic = []
            for index, entry in enumerate(entries):
                proof = self.record_evidence(
                    actor,
                    project_id,
                    {
                        "run_id": data.get("run_id"),
                        "evidence_type": "har_entry",
                        "content": json.dumps(entry, ensure_ascii=False),
                        "media_type": "application/json",
                    },
                    f"{key}:entry:{index}",
                    c=c,
                )
                item = self.store._create(
                    c,
                    TRAFFIC,
                    {
                        "project_id": project_id,
                        "run_id": data.get("run_id"),
                        "evidence_id": proof["id"],
                        "url": redacted_url(entry["request"]["url"]),
                        "method": entry["request"].get("method", "GET"),
                        "status_code": entry.get("response", {}).get("status"),
                        "projection": proof["projection"],
                    },
                    actor,
                    "private",
                    run["task_id"] if run else None,
                )
                traffic.append(item)
                self._add_asset(c, actor, project, {"asset_type": "traffic", "traffic_id": item["id"]})
            self.repo.complete(
                c, actor, command_id, data, {"traffic_ids": [item["id"] for item in traffic]}, project_id
            )
            self.repo.event(c, actor, project_id, "traffic.imported", {"count": len(traffic)})
            return {"traffic": traffic}

    def read_traffic_for_check(self, actor, run, asset):
        context = self.admit_execution(actor, run, asset)
        actual = context["asset"]
        run = context["run"]
        if actual["asset_type"] not in {"url", "traffic"}:
            raise AccessError("只有URL或流量资产可以读取捕获流量。")

        def identity(value):
            parsed = urlsplit(value)
            return normalize_url(urlunsplit((parsed.scheme, parsed.netloc, parsed.path, "", "")))

        with self.repo.read() as c:
            entries = rows(self.store, c, actor, TRAFFIC, context["project"]["id"])
            return {
                "entries": [
                    entry["projection"]
                    for entry in entries
                    if entry.get("run_id") in {None, run["id"]}
                    and (
                        (actual["asset_type"] == "traffic" and entry["id"] == actual["traffic_id"])
                        or (actual["asset_type"] == "url" and identity(entry["url"]) == actual["url"])
                    )
                ][:1000]
            }

    def _source(self, c, actor, identifier):
        coding = getattr(getattr(self.runtime, "tools", None), "coding", None)
        if coding is None:
            raise AccessError("受控源码读取适配器未配置。")
        source = coding._owned(actor, "coding_sources", identifier, c=c)
        if source.get("grant_id"):
            coding._grant(actor, source["grant_id"], "coding.run", c=c)
        boundary = coding.source_directory(source)
        expected = (coding.root / "sources" / actor.tenant_id / identifier).resolve()
        directory = boundary / source.get("source_subdirectory", ".")
        if (
            boundary.resolve() != expected
            or not directory.resolve().is_relative_to(expected)
            or not directory.is_dir()
        ):
            raise AccessError("私有源码归档路径无效或不存在。")
        for parent in (directory, *directory.parents):
            if parent.is_symlink() or getattr(parent, "is_junction", lambda: False)():
                raise AccessError("私有源码归档路径不能包含符号链接或目录联接。")
            if parent == boundary:
                break
        if source.get("status") != "ready":
            raise AccessError("源码归档尚未就绪。")
        return source, directory.resolve()

    def read_source_for_check(self, actor, run, asset, *, deadline=None, cancel=None):
        deadline = deadline if deadline is not None else time.monotonic() + 60

        def checkpoint():
            if time.monotonic() >= deadline:
                raise TimeoutError("源码检查的共享截止时间已到。")
            if cancel is not None:
                cancel()
            else:
                self.admit_execution(actor, run, asset)

        checkpoint()
        context = self.admit_execution(actor, run, asset)
        if context["asset"]["asset_type"] != "source":
            raise AccessError("此资产不是源码。")
        with self.repo.read() as c:
            identifier = context["asset"]["source_id"]
            source, directory = self._source(c, actor, identifier)
            actual = self._bounded_source_digest(directory, checkpoint)
            if actual != context["project"].get("source_digests", {}).get(identifier):
                raise ConflictError("源码内容与本次项目范围快照不一致。")
            return {"source": source, "directory": directory, "sha256": actual}

    @staticmethod
    def _bounded_source_digest(root, checkpoint):
        """Match the importer digest without an uninterruptible recursive prehash."""
        paths = []
        nodes = 0
        for directory, folders, names in os.walk(root, followlinks=False):
            checkpoint()
            for name in [*folders, *names]:
                checkpoint()
                path = Path(directory) / name
                nodes += 1
                if nodes > 20000 or path.is_symlink() or getattr(path, "is_junction", lambda: False)():
                    raise AccessError("源码归档存在链接或超出遍历限制。")
                if not path.resolve().is_relative_to(root):
                    raise AccessError("源码文件越出当前私有归档。")
                if path.is_file():
                    paths.append(path)
        if not paths or len(paths) > 10000:
            raise ValueError("源码归档为空或超出文件数量限制。")
        total = 0
        digest = hashlib.sha256()
        for path in sorted(paths):
            checkpoint()
            digest.update(path.relative_to(root).as_posix().encode())
            digest.update(b"\0")
            file_digest = hashlib.sha256()
            with path.open("rb") as stream:
                while True:
                    checkpoint()
                    chunk = stream.read(65536)
                    if not chunk:
                        break
                    total += len(chunk)
                    if total > 250 * 1024 * 1024:
                        raise ValueError("源码归档超过展开体积限制。")
                    file_digest.update(chunk)
            digest.update(file_digest.digest())
        checkpoint()
        return digest.hexdigest()

    def _coverage(self, c, actor, project, run_id=None):
        assets = rows(self.store, c, actor, ASSETS, project["id"])
        receipts = rows(self.store, c, actor, CHECKS, project["id"])
        checks = project["allowed_checks"]
        if run_id:
            run = self._resource(c, actor, RUNS, run_id, project["id"])
            assets = [asset for asset in assets if asset["id"] in run["assets"]]
            receipts = [receipt for receipt in receipts if receipt["run_id"] == run_id]
            checks = run["checks"]
        latest = {(row["asset_id"], row["check_id"]): row for row in receipts}
        edges = []
        summary = coverage_counts((asset["id"] for asset in assets), checks, latest)
        for asset in assets:
            for check_id in checks:
                receipt = latest.get((asset["id"], check_id))
                state = receipt["status"] if receipt else "unreviewed"
                edges.append(
                    {
                        "asset_id": asset["id"],
                        "check_id": check_id,
                        "status": state,
                        "receipt_id": receipt["id"] if receipt else None,
                        "evidence_ids": receipt["evidence_ids"] if receipt else [],
                        "finding_ids": receipt["finding_ids"] if receipt else [],
                    }
                )
        return {"nodes": assets, "edges": edges, "summary": summary}

    def coverage(self, actor, project_id):
        with self.repo.read() as c:
            return self._coverage(c, actor, self.project(actor, project_id, c=c))

    def _events(self, c, actor, project_id, after):
        result = []
        for row in c.execute(
            "SELECT * FROM events WHERE tenant_id=? AND owner_id=? AND scope='private' "
            "AND source_kind=? AND source_id=? AND id>? ORDER BY id LIMIT 1000",
            (actor.tenant_id, actor.user_id, PROJECTS, project_id, after),
        ):
            result.append(
                {
                    "id": row["id"],
                    "seq": row["id"],
                    "type": row["event_type"],
                    "payload": json.loads(row["payload"]),
                    "created_at": row["created_at"],
                }
            )
        return result

    def events(self, actor, project_id, after=0):
        if type(after) is not int or after < 0:
            raise ValueError("事件游标须为非负整数。")
        with self.repo.read() as c:
            self.project(actor, project_id, c=c)
            return self._events(c, actor, project_id, after)

    def workspace(self, actor, project_id):
        with self.repo.read() as c:
            project = self.project(actor, project_id, c=c)
            result = {
                name: rows(self.store, c, actor, kind, project_id)
                for name, kind in [
                    ("assets", ASSETS),
                    ("runs", RUNS),
                    ("findings", FINDINGS),
                    ("evidence", EVIDENCE),
                    ("traffic", TRAFFIC),
                    ("reports", REPORTS),
                    ("checks", CHECKS),
                ]
            }
            return {
                "project": project,
                **result,
                "coverage": self._coverage(c, actor, project),
                "events": self._events(c, actor, project_id, 0),
            }

    def create_report(self, actor, project_id, body, key):
        data = validated(commands.ReportCreate, body)
        with self.repo.transaction() as c:
            actor = self.repo.admit(c, actor)
            self.repo.lock(c, actor, "project:" + project_id)
            project = self.project(actor, project_id, c=c)
            command_id, replay = self.repo.command(c, actor, "report.create", project_id, data, key)
            if replay:
                return self._replayed(c, actor, replay)
            if data.get("run_id"):
                self._resource(c, actor, RUNS, data["run_id"], project_id)
            selected = lambda kind: [
                row
                for row in rows(self.store, c, actor, kind, project_id)
                if not data.get("run_id") or row.get("run_id") == data["run_id"]
            ]
            snapshot = {
                "title": data["title"],
                "project": {
                    name: project[name]
                    for name in ("id", "name", "description", "environment", "targets", "allowed_checks")
                },
                "run_id": data["run_id"],
                "findings": selected(FINDINGS),
                "checks": selected(CHECKS),
                "coverage": self._coverage(c, actor, project, data["run_id"]),
                "evidence": [
                    {name: proof[name] for name in ("id", "sha256", "evidence_type", "size_bytes")}
                    for proof in selected(EVIDENCE)
                ],
                "limitations": [
                    "未测、失败、跳过、不可达与范围外项不代表安全。",
                    "配置观察和源码候选不构成已确认漏洞。",
                ],
            }
            verification_rows = selected("security_verification_results")
            snapshot["offline_verifications"] = [
                {
                    name: row[name]
                    for name in (
                        "id",
                        "check_id",
                        "status",
                        "checks",
                        "evidence_ids",
                        "evidence_sha256",
                        "mode",
                        "network_requests",
                        "source_format",
                        "proof_scope",
                        "limitations",
                        "run_id",
                        "asset_id",
                        "task_id",
                        "generation",
                    )
                    if name in row
                }
                for row in verification_rows
            ]
            evidence_index = {row["id"]: row for row in snapshot["evidence"]}
            for receipt in verification_rows:
                for identifier in receipt.get("evidence_ids", []):
                    proof = self._resource(c, actor, EVIDENCE, identifier, project_id)
                    evidence_index[identifier] = {
                        name: proof[name] for name in ("id", "sha256", "evidence_type", "size_bytes")
                    }
            snapshot["evidence"] = list(evidence_index.values())
            selected_assets = (
                set(self._resource(c, actor, RUNS, data["run_id"], project_id)["assets"])
                if data.get("run_id")
                else None
            )
            matching, import_ids = [], set()
            for match in rows(self.store, c, actor, "security_intelligence_matches", project_id):
                results = [
                    item
                    for item in match.get("results", [])
                    if selected_assets is None or item.get("asset_id") in selected_assets
                ]
                if results:
                    matching.append(
                        {
                            "id": match["id"],
                            "matcher_version": match.get("matcher_version"),
                            "results": results,
                        }
                    )
                    for item in results:
                        import_ids.update(source["import_id"] for source in item.get("source_documents", []))
            imports = rows(self.store, c, actor, "security_intelligence_imports", project_id)
            snapshot["intelligence"] = {
                "source_verified": False,
                "confirmed_vulnerable": False,
                "matches": matching,
                "imports": [
                    {
                        name: row[name]
                        for name in ("id", "source", "source_version", "content_sha256")
                        if name in row
                    }
                    for row in imports
                    if selected_assets is None or row["id"] in import_ids
                ],
                "limitations": ["用户提供的情报快照未经联网核验；组件元数据关联不是漏洞确认。"],
            }
            snapshot["limitations"].append("离线核验只证明所给样本；历史回执与当前目标验收状态分别列示。")
            from .assurance import AssuranceService

            assurance = AssuranceService(self)
            snapshot["assurance"] = (
                assurance.evaluate_run(c, actor, {"id": data["run_id"], "project_id": project_id})
                if data.get("run_id")
                else assurance.evaluate_project(c, actor, project_id)
            )
            content = json.dumps(snapshot, ensure_ascii=False, indent=2)
            digest, size = self.archive.save(actor, content)
            item = self.store._create(
                c,
                REPORTS,
                {
                    "project_id": project_id,
                    "run_id": data["run_id"],
                    "title": data["title"],
                    "sha256": digest,
                    "size_bytes": size,
                    "media_type": "application/json",
                    "coverage_summary": snapshot["coverage"]["summary"],
                    "immutable": True,
                },
                actor,
                "private",
                None,
            )
            self.repo.event(
                c, actor, project_id, "report.created", {"report_id": item["id"], "sha256": digest}
            )
            return self._done(c, actor, command_id, data, item, project_id)

    def report_content(self, actor, identifier):
        with self.repo.read() as c:
            report = self._resource(c, actor, REPORTS, identifier)
            return self.archive.read(actor, report["sha256"])
