"""Password-confirmed, snapshot-bound cleanup of one private security project.

This is a logical project cleanup, never a tenant reset or secure erasure. Audit
events, command receipts, durable plans and every filesystem byte are retained.
Only this module's trusted SQL can remove the precisely previewed document set.
"""

from __future__ import annotations

import hashlib
import hmac
import re
import secrets
import time
from collections import Counter

from hive.auth import Auth
from hive.identity import membership_guard
from hive.store import AccessError, ConflictError, NotFoundError

from .repository import COMMANDS, PROJECTS, RUNS, owned, stable

PLANS = "security_maintenance_plans"
CONFIRMATION = "确认清理此项目安全数据"
RETAINED_KINDS = {COMMANDS, PLANS}
DERIVED_KINDS = {
    "tasks",
    "artifacts",
    "messages",
    "memories",
    "decisions",
    "knowledge_sources",
    "coding_jobs",
    "assistant_media_jobs",
}
TERMINAL_RUNS = {"completed", "failed", "stopped", "blocked", "cancelled"}
TERMINAL_TASKS = {"completed", "failed", "cancelled"}
TERMINAL_JOBS = {"completed", "failed", "cancelled", "stopped"}
TERMINAL_OPERATIONS = {"completed", "failed", "cancelled", "stopped"}
HEX_DIGEST = re.compile(r"[a-f0-9]{64}\Z")
RESET_FIELDS = {"password", "confirmation", "project_version", "preview_nonce", "snapshot_digest"}
SECURITY_REFERENCES = {
    "run_id": "security_runs",
    "retest_of": "security_runs",
    "asset_id": "security_assets",
    "assets": "security_assets",
    "evidence_id": "security_evidence",
    "evidence_ids": "security_evidence",
    "finding_id": "security_findings",
    "finding_ids": "security_findings",
    "traffic_id": "security_traffic",
    "report_id": "security_reports",
    "goal_id": "security_goals",
    "goal_ids": "security_goals",
    "credential_id": "security_credentials",
    "proof_ids": "security_evidence",
    "baseline_id": "security_regression_snapshots",
}
PLURAL_REFERENCES = {"assets", "evidence_ids", "finding_ids", "goal_ids", "proof_ids"}


class SecurityMaintenance:
    PLAN_TTL = 10 * 60

    def __init__(self, service):
        self.service, self.store, self.repo = service, service.store, service.repo

    def _admit(self, c, actor):
        # Some legacy source_task_ids-only memory writes take membership but no
        # project lock. This exclusive admission prevents new references during
        # the snapshot/delete transaction, without deleting any other project.
        # Take it before authority and resource locks; never upgrade a held lock.
        membership_guard(self.store, c, actor.tenant_id, exclusive=True)
        return self.repo.admit(c, actor)

    @staticmethod
    def _identifier(project_id):
        if not isinstance(project_id, str) or not project_id or len(project_id) > 200:
            raise ValueError("请选择一个明确的私有安全项目。")

    @staticmethod
    def _request(body):
        # Do not let validation exceptions echo password input to HTTP logs.
        if hasattr(body, "model_dump"):
            body = body.model_dump(mode="json")
        if not isinstance(body, dict) or set(body) != RESET_FIELDS:
            raise ValueError("项目安全数据清理须提供密码、明确确认文字和完整预览快照。")
        if not isinstance(body["password"], str) or not 1 <= len(body["password"]) <= 1024:
            raise AccessError("当前账户密码验证失败。")
        if body["confirmation"] != CONFIRMATION:
            raise ValueError("请输入完整的项目安全数据清理确认文字。")
        if type(body["project_version"]) is not int or body["project_version"] < 1:
            raise ValueError("项目预览版本无效。")
        if any(
            not isinstance(body[field], str) or not HEX_DIGEST.fullmatch(body[field])
            for field in ("preview_nonce", "snapshot_digest")
        ):
            raise ValueError("项目清理预览凭据无效。")
        return dict(body)

    def _reauthenticate(self, c, actor, password):
        user = c.execute(
            "SELECT salt,password_hash FROM users WHERE tenant_id=? AND id=?",
            (actor.tenant_id, actor.user_id),
        ).fetchone()
        candidate = Auth._password(password, user["salt"] if user else "0" * 32)
        if user is None or not hmac.compare_digest(candidate, user["password_hash"]):
            raise AccessError("当前账户密码验证失败。")

    def _fingerprint(self, data):
        # A fast public password digest would bypass the account's scrypt cost
        # for a database-only attacker. Bind exact replay with the private vault
        # key, which is stored separately from documents, instead.
        digest = hmac.new(
            self.service.vault.key_path.read_bytes(),
            b"security-maintenance-command-v1\0" + stable(data).encode("ascii"),
            hashlib.sha256,
        ).hexdigest()
        return {"request_digest": digest}

    @staticmethod
    def _task_sources(document):
        # Tasks belong through their actual server-maintained ancestry/binding,
        # never through arbitrary source metadata in their free-form payload.
        if document["kind"] == "tasks":
            return set()
        values = [document.get("task_id")]
        if document["kind"] == "memories":
            values.append(document.get("source_task_id"))
            many = document.get("source_task_ids") or []
            if isinstance(many, list):
                values.extend(many)
        return {value for value in values if isinstance(value, str) and value}

    @staticmethod
    def _security_references(document):
        references, valid = [], True
        for field, kind in SECURITY_REFERENCES.items():
            value = document.get(field)
            if value is None:
                continue
            if field in PLURAL_REFERENCES:
                values = value if isinstance(value, list) else []
                valid = valid and isinstance(value, list)
            else:
                values = [value]
            valid = valid and all(isinstance(identifier, str) and identifier for identifier in values)
            references.extend(
                (kind, identifier) for identifier in values if isinstance(identifier, str) and identifier
            )
        if document["kind"] == "security_goals" and "criteria" in document:
            criteria = document["criteria"]
            valid = valid and isinstance(criteria, list)
            for criterion in criteria if isinstance(criteria, list) else []:
                if not isinstance(criterion, dict):
                    valid = False
                    continue
                identifier = criterion.get("asset_id")
                if identifier is not None:
                    if not isinstance(identifier, str) or not identifier:
                        valid = False
                    else:
                        references.append(("security_assets", identifier))
        return references, valid

    def _archive_inventory(self, actor, documents):
        """Stat only the service-owned encrypted namespace; never caller paths."""
        digests = sorted(
            {
                doc["sha256"]
                for doc in documents
                if doc["kind"] in {"security_evidence", "security_reports"}
                and isinstance(doc.get("sha256"), str)
                and HEX_DIGEST.fullmatch(doc["sha256"])
            }
        )
        namespace = hashlib.sha256(f"{actor.tenant_id}:{actor.user_id}".encode()).hexdigest()
        root = self.service.archive.root
        directory = root / namespace
        files, unavailable = [], 0
        # Existing namespace components must not redirect stat outside data_dir.
        safe = all(not path.is_symlink() for path in (root.parent, root, directory))
        for digest in digests:
            path = directory / (digest + ".sealed")
            try:
                if not safe or path.is_symlink() or not path.is_file():
                    raise OSError("archive unavailable")
                info = path.stat()
                files.append({"sha256": digest, "bytes": info.st_size, "mtime_ns": info.st_mtime_ns})
            except OSError:
                unavailable += 1
        return {
            "encrypted_originals": len(digests),
            "encrypted_original_bytes": sum(f["bytes"] for f in files),
            "unavailable_originals": unavailable,
            "all_files_retained": True,
            "secure_erasure": False,
        }, files

    def _snapshot(self, c, actor, project):
        # Read the full tenant to detect a foreign/shared descendant instead of
        # silently truncating the deletion set to the current owner's records.
        documents = [
            self.store._document(row)
            for row in c.execute(
                "SELECT kind,id,tenant_id,owner_id,scope,task_id,data,version,created_at,updated_at "
                "FROM documents WHERE tenant_id=? ORDER BY kind,id",
                (actor.tenant_id,),
            )
        ]
        runs = [doc for doc in documents if doc["kind"] == RUNS and doc.get("project_id") == project["id"]]
        security_index = {
            (doc["kind"], doc["id"]): doc for doc in documents if doc["kind"].startswith("security_")
        }
        project_keys = {key for key, doc in security_index.items() if doc.get("project_id") == project["id"]}
        run_ids = {doc["id"] for doc in runs}
        task_ids = {doc["task_id"] for doc in runs if doc.get("task_id")}
        task_ids.update(doc["root_task_id"] for doc in runs if doc.get("root_task_id"))
        tasks = [doc for doc in documents if doc["kind"] == "tasks"]
        task_ids.update(
            doc["id"]
            for doc in tasks
            if doc.get("security_project_id") == project["id"] or doc.get("security_run_id") in run_ids
        )
        while True:
            descendants = {
                doc["id"]
                for doc in tasks
                if doc.get("parent_id") in task_ids or doc.get("root_id") in task_ids
            }
            if descendants <= task_ids:
                break
            task_ids.update(descendants)

        selected, observed, blockers = [], [], Counter()
        if task_ids - {doc["id"] for doc in tasks}:
            blockers["missing_task_binding"] += len(task_ids - {doc["id"] for doc in tasks})
        run_by_id = {doc["id"]: doc for doc in runs}
        for doc in documents:
            kind = doc["kind"]
            if kind in RETAINED_KINDS:
                continue
            if kind == "tasks" and doc["id"] not in task_ids:
                metadata = [doc.get("source_task_id")]
                if isinstance(doc.get("source_task_ids"), list):
                    metadata.extend(doc["source_task_ids"])
                if any(isinstance(value, str) and value in task_ids for value in metadata):
                    blockers["ambiguous_task_source_metadata"] += 1
                continue
            sources = self._task_sources(doc)
            references, valid_references = (
                self._security_references(doc) if kind.startswith("security_") else ([], True)
            )
            direct = (kind == PROJECTS and doc["id"] == project["id"]) or (
                kind.startswith("security_") and doc.get("project_id") == project["id"]
            )
            bound = bool(sources & task_ids) or (kind == "tasks" and doc["id"] in task_ids)
            if not (direct or bound):
                if any(reference in project_keys for reference in references):
                    blockers["external_project_reference"] += 1
                continue
            # A project name/id in arbitrary ordinary data is not authority to
            # delete it. Only trusted task bindings or security-domain records
            # establish membership in this cleanup set.
            if doc["owner_id"] != actor.user_id or doc["scope"] != "private":
                blockers["shared_or_foreign_binding"] += 1
                continue
            many = (doc.get("source_task_ids") or []) if kind == "memories" else []
            if (
                sources - task_ids
                or not isinstance(many, list)
                or any(not isinstance(value, str) or not value for value in many)
                or doc.get("security_project_id") not in (None, project["id"])
                or (doc.get("security_run_id") is not None and doc["security_run_id"] not in run_ids)
                or (
                    kind == "tasks"
                    and any(
                        doc.get(field) and doc[field] not in task_ids for field in ("parent_id", "root_id")
                    )
                )
                or (kind == PROJECTS and doc["id"] != project["id"])
                or (
                    kind.startswith("security_")
                    and kind != PROJECTS
                    and doc.get("project_id") not in (None, project["id"])
                )
            ):
                blockers["mixed_project_binding"] += 1
                continue
            if not valid_references or any(
                reference not in security_index
                or security_index[reference].get("project_id") != project["id"]
                or security_index[reference]["owner_id"] != actor.user_id
                or security_index[reference]["scope"] != "private"
                for reference in references
            ):
                blockers["invalid_security_reference"] += 1
                continue
            observed.append(doc)
            if kind != "operations" and not kind.startswith("security_") and kind not in DERIVED_KINDS:
                blockers["unsupported_or_control_plane_binding"] += 1
                continue
            if kind != "operations":
                selected.append(doc)
            status = doc.get("status")
            if kind == RUNS and (status not in TERMINAL_RUNS or doc.get("lease_until", 0) > time.time()):
                blockers["active_runs"] += 1
            if kind == "tasks":
                run = run_by_id.get(doc.get("security_run_id"))
                stopped_pause = status == "paused" and run and run.get("status") in TERMINAL_RUNS
                if (status not in TERMINAL_TASKS and not stopped_pause) or doc.get(
                    "lease_until", 0
                ) > time.time():
                    blockers["active_tasks"] += 1
            # Native jobs are documents. The binding establishes relevance;
            # the kind name only identifies whether a relevant row is a job.
            if (kind == "jobs" or kind.endswith("_jobs")) and status not in TERMINAL_JOBS:
                blockers["active_jobs"] += 1
            if kind == "operations" and status not in TERMINAL_OPERATIONS:
                blockers["unsettled_operations"] += 1

        inventory, archive_files = self._archive_inventory(actor, selected)
        inventory["audit_documents"] = sum(doc["kind"] == "operations" for doc in observed)
        if inventory["unavailable_originals"]:
            blockers["archive_inventory_unavailable"] += inventory["unavailable_originals"]
        manifest = [
            {"kind": doc["kind"], "id": doc["id"], "version": doc["version"], "digest": stable(doc)}
            for doc in selected
        ]
        dependencies = [
            {"kind": doc["kind"], "id": doc["id"], "version": doc["version"], "digest": stable(doc)}
            for doc in observed
            if doc["kind"] == "operations"
        ]
        counts = dict(sorted(Counter(doc["kind"] for doc in selected).items()))
        state = {
            "manifest": manifest,
            "audit_dependencies": dependencies,
            "archive_files": archive_files,
            "blockers": dict(sorted(blockers.items())),
        }
        return {
            "snapshot_digest": stable(state),
            "counts": counts,
            "total_documents": len(selected),
            "blocked": bool(blockers),
            "blockers": state["blockers"],
            "retained": inventory,
            "run_statuses": dict(sorted(Counter(doc.get("status", "unknown") for doc in runs).items())),
        }, manifest

    def preview(self, actor, project_id, key=None):
        self._identifier(project_id)
        with self.repo.transaction() as c:
            actor = self._admit(c, actor)
            self.repo.lock(c, actor, "project:" + project_id)
            project = self.service.project(actor, project_id, c=c)
            command_id = None
            if key is not None:
                command_id, replay = self.repo.command(c, actor, "maintenance.preview", project_id, {}, key)
                if replay is not None:
                    return replay
            snapshot, manifest = self._snapshot(c, actor, project)
            nonce, now = secrets.token_hex(32), time.time()
            result = {
                "feature": "项目安全数据清理",
                "project_id": project_id,
                "project_version": project["version"],
                "preview_nonce": nonce,
                "expires_at": now + self.PLAN_TTL,
                "confirmation": CONFIRMATION,
                "status": "blocked" if snapshot["blocked"] else "ready",
                "secure_erasure": False,
                "retention_notice": "审计、清理回执和全部文件保留；加密原始证据不执行安全擦除。",
                **snapshot,
            }
            self.store._create(
                c,
                PLANS,
                {
                    "project_id": project_id,
                    "project_version": project["version"],
                    "snapshot_digest": snapshot["snapshot_digest"],
                    "manifest": manifest,
                    "expires_at": result["expires_at"],
                    "used": False,
                },
                actor,
                "private",
                None,
                stable(actor.tenant_id, actor.user_id, nonce),
            )
            if command_id is not None:
                self.repo.complete(c, actor, command_id, {}, result, project_id)
            return result

    def reset(self, actor, project_id, body, key):
        self._identifier(project_id)
        data = self._request(body)
        # No password or public password-derived verifier enters command data.
        fingerprint = self._fingerprint(data)
        with self.repo.transaction() as c:
            actor = self._admit(c, actor)
            self.repo.lock(c, actor, "project:" + project_id)
            self._reauthenticate(c, actor, data["password"])
            command_id, replay = self.repo.command(
                c, actor, "maintenance.reset", project_id, fingerprint, key
            )
            # Replays remain recoverable after the project has been removed.
            if replay is not None:
                return replay
            project = self.service.project(actor, project_id, c=c)
            try:
                plan = owned(
                    self.store, c, actor, PLANS, stable(actor.tenant_id, actor.user_id, data["preview_nonce"])
                )
            except NotFoundError as error:
                raise ConflictError("项目清理预览不存在，请重新预览。") from error
            if plan.get("project_id") != project_id or plan.get("used") or plan["expires_at"] <= time.time():
                raise ConflictError("项目清理预览已失效，请重新预览。")
            if (
                data["project_version"] != plan["project_version"]
                or project["version"] != plan["project_version"]
            ):
                raise ConflictError("项目版本已变化，请重新预览。")
            current, manifest = self._snapshot(c, actor, project)
            if (
                data["snapshot_digest"] != plan["snapshot_digest"]
                or current["snapshot_digest"] != plan["snapshot_digest"]
                or manifest != plan["manifest"]
            ):
                raise ConflictError("项目数据已变化，请重新预览。")
            if current["blocked"]:
                raise ConflictError("项目仍有活动任务、未确定操作或非私有绑定，请先处理后重新预览。")
            for doc in manifest:
                # Tombstones keep historical event audience metadata private.
                c.execute(
                    "INSERT INTO document_tombstones(kind,id,tenant_id,owner_id,scope,task_id) "
                    "SELECT kind,id,tenant_id,owner_id,scope,task_id FROM documents "
                    "WHERE kind=? AND id=? AND tenant_id=? AND owner_id=? AND scope='private' "
                    "ON CONFLICT(kind,id) DO NOTHING",
                    (doc["kind"], doc["id"], actor.tenant_id, actor.user_id),
                )
                if doc["kind"] == "memories":
                    c.execute(
                        "DELETE FROM memory_terms WHERE tenant_id=? AND document_id=?",
                        (actor.tenant_id, doc["id"]),
                    )
                # Content indices are derived from the selected document only.
                if doc["kind"] == "knowledge_sources":
                    c.execute(
                        "DELETE FROM knowledge_chunks WHERE tenant_id=? AND source_id=?",
                        (actor.tenant_id, doc["id"]),
                    )
                deleted = c.execute(
                    "DELETE FROM documents WHERE kind=? AND id=? AND tenant_id=? "
                    "AND owner_id=? AND scope='private' AND version=? RETURNING id",
                    (doc["kind"], doc["id"], actor.tenant_id, actor.user_id, doc["version"]),
                )
                if deleted.fetchone() is None:
                    raise ConflictError("项目数据出现并发变更，清理已回滚，请重新预览。")
            receipt = {
                "feature": "项目安全数据清理",
                "status": "completed",
                "project_id": project_id,
                "project_version": project["version"],
                "snapshot_digest": current["snapshot_digest"],
                "deleted_counts": current["counts"],
                "deleted_documents": current["total_documents"],
                "retained": current["retained"],
                "secure_erasure": False,
                "completed_at": time.time(),
            }
            self.store._update(c, plan, actor, {"used": True, "receipt_id": command_id}, plan["version"])
            self.repo.complete(c, actor, command_id, fingerprint, receipt, project_id)
            self.store._event(c, actor, None, "security.maintenance.completed", receipt, scope="private")
            return receipt
