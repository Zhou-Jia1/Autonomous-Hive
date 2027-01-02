"""Persist deployment observations as private, append-only project assessments."""

import os
import platform
from uuid import uuid4, uuid5

from hive.store import AccessError, utc_now

from .deployment_readiness import deployment_catalogue, evaluate_deployment
from .policy import current_grant

ASSESSMENTS = "security_deployment_assessments"
_BOOT_NAMESPACE = uuid4()


def _view(record):
    return {key: record[key] for key in ("id", "project_id", "created_at", "observations", "assessment")}


class DeploymentService:
    def __init__(self, workbench):
        self.workbench = workbench
        self.repo = workbench.repo
        self.store = workbench.store

    def _project(self, c, actor, project_id):
        project = self.workbench.project(actor, project_id, c=c)
        current_grant(self.store, c, actor, project["grant_id"])
        return project

    def observe(self, actor, project_id):
        with self.repo.read() as c:
            self._project(c, actor, project_id)
            # A per-project process marker stays stable across requests, including
            # when app construction precedes a worker fork. It reveals no host ID.
            instance = uuid5(_BOOT_NAMESPACE, f"{os.getpid()}/{actor.tenant_id}/{project_id}")
            system = platform.system().lower()
            return {
                "instance_id": str(instance),
                "server_os": system if system in {"windows", "linux"} else "other",
                "observed_at": utc_now(),
                "source": "hive_api_process",
                "project_access": "granted",
            }

    def history(self, actor, project_id, limit, offset):
        with self.repo.read() as c:
            self._project(c, actor, project_id)
            binding = self.store._json_text_field("project_id")
            entries = c.execute(
                "SELECT kind,id,tenant_id,owner_id,scope,task_id,data,version,created_at,updated_at "
                "FROM documents WHERE kind=? AND tenant_id=? AND owner_id=? AND scope='private' AND "
                + binding
                + "=? ORDER BY created_at DESC,id DESC LIMIT ? OFFSET ?",
                (ASSESSMENTS, actor.tenant_id, actor.user_id, project_id, limit + 1, offset),
            ).fetchall()
            return {
                "items": [_view(self.store._document(row)) for row in entries[:limit]],
                "next_offset": offset + limit if len(entries) > limit else None,
                "catalogue": deployment_catalogue(),
            }

    def record(self, actor, project_id, observations, key):
        with self.repo.transaction() as c:
            actor = self.repo.admit(c, actor)
            project = self._project(c, actor, project_id)
            if project["status"] != "active":
                raise AccessError("请在有效项目中登记部署验收。")
            # Validate keys and values before storing or fingerprinting any input.
            assessment = evaluate_deployment(observations)
            command, previous = self.repo.command(
                c, actor, "deployment.record", project_id, observations, key
            )
            if previous is not None:
                return _view(self.workbench._replayed(c, actor, previous))
            record = self.store._create(
                c,
                ASSESSMENTS,
                {"project_id": project_id, "observations": observations, "assessment": assessment},
                actor,
                "private",
                None,
            )
            self.repo.event(
                c,
                actor,
                project_id,
                "deployment.recorded",
                {"assessment_id": record["id"]},
            )
            return _view(self.workbench._done(c, actor, command, observations, record, project_id))
