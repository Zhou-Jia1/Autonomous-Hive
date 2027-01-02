"""Native, authenticated extensions for assurance and defensive commercial tooling."""

from __future__ import annotations

import platform
import shutil
from typing import Annotated, Literal

from fastapi import APIRouter, Body, HTTPException, Query, Request
from fastapi.responses import Response

from hive.assistant.feature_api import _call, _key
from hive.platform_v1.api import PlatformRoute

from .assurance import AssuranceService
from .credentials import CredentialService
from .deployment import DeploymentService
from .governance import GovernanceService
from .intelligence import IntelligenceService
from .knowledge import KnowledgeService
from .maintenance import SecurityMaintenance
from .report_export import CONTENT_TYPE, export_docx
from .report_package import export_review
from .verification import VerificationService

BodyObject = Annotated[dict, Body()]


def install_commercial_routes(app, service, principal):
    assurance, governance = AssuranceService(service), GovernanceService(service)
    verification, knowledge = VerificationService(service), KnowledgeService(service)
    credentials = CredentialService(service)
    maintenance = SecurityMaintenance(service)
    intelligence = IntelligenceService(service)
    deployment = DeploymentService(service)
    router = APIRouter(
        prefix="/api/platform/v1/security", route_class=PlatformRoute, tags=["安全模式·验证与治理"]
    )

    @router.get("/projects/{identifier}/deployment-observation")
    def deployment_observation(identifier: str, request: Request):
        return _call(deployment.observe, principal(request), identifier)

    @router.get("/projects/{identifier}/deployment-assessments")
    def deployment_history(identifier: str, request: Request, limit: int = Query(25, ge=1, le=100),
                           offset: int = Query(0, ge=0)):
        return _call(deployment.history, principal(request), identifier, limit, offset)

    @router.post("/projects/{identifier}/deployment-assessments", status_code=201)
    def record_deployment(identifier: str, request: Request, body: BodyObject):
        return _call(deployment.record, principal(request), identifier, body, _key(request))

    @router.get("/projects/{identifier}/assurance/graph")
    def graph(identifier: str, request: Request):
        return _call(assurance.graph, principal(request), identifier)

    @router.get("/projects/{identifier}/assurance/goals")
    def goals(identifier: str, request: Request):
        return {"items": _call(assurance.goals, principal(request), identifier)}

    @router.post("/projects/{identifier}/assurance/goals", status_code=201)
    def create_goal(identifier: str, request: Request, body: BodyObject):
        return _call(assurance.create_goal, principal(request), identifier, body, _key(request))

    @router.patch("/assurance/goals/{identifier}")
    def update_goal(identifier: str, request: Request, body: BodyObject):
        return _call(assurance.update_goal, principal(request), identifier, body, _key(request))

    @router.post("/assurance/goals/{identifier}/evaluate")
    def evaluate_goal(identifier: str, request: Request, body: BodyObject):
        return _call(assurance.evaluate_goal, principal(request), identifier, body, _key(request))

    @router.post("/projects/{identifier}/assurance/regressions", status_code=201)
    def regression(identifier: str, request: Request, body: BodyObject):
        return _call(assurance.create_regression, principal(request), identifier, body, _key(request))

    @router.get("/projects/{identifier}/assurance/regressions")
    def regressions(identifier: str, request: Request):
        from .repository import rows

        actor = principal(request)
        with service.repo.read() as c:
            _call(service.project, actor, identifier, c=c)
            return {"items": rows(service.store, c, actor, "security_regression_snapshots", identifier)}

    @router.post("/assurance/regressions/{identifier}/compare", status_code=201)
    def compare(identifier: str, request: Request, body: BodyObject):
        return _call(assurance.compare_regression, principal(request), identifier, body, _key(request))

    @router.get("/projects/{identifier}/governance")
    def policy(identifier: str, request: Request):
        return _call(governance.workspace, principal(request), identifier)

    @router.put("/projects/{identifier}/governance")
    def update_policy(identifier: str, request: Request, body: BodyObject):
        return _call(governance.update, principal(request), identifier, body, _key(request))

    @router.get("/projects/{identifier}/verification/catalogue")
    def verification_catalogue(identifier: str, request: Request):
        return _call(verification.catalogue, principal(request), identifier)

    @router.get("/projects/{identifier}/intelligence")
    def intelligence_workspace(identifier: str, request: Request):
        return _call(intelligence.workspace, principal(request), identifier)

    @router.get("/projects/{identifier}/intelligence/catalogue")
    def intelligence_catalogue(identifier: str, request: Request):
        return _call(intelligence.catalogue, principal(request), identifier)

    @router.post("/projects/{identifier}/intelligence/imports", status_code=201)
    def intelligence_import(identifier: str, request: Request, body: BodyObject):
        return _call(intelligence.import_metadata, principal(request), identifier, body, _key(request))

    @router.post("/projects/{identifier}/intelligence/matches", status_code=201)
    def intelligence_match(identifier: str, request: Request, body: BodyObject):
        return _call(intelligence.match_assets, principal(request), identifier, body, _key(request))

    @router.get("/projects/{identifier}/credentials")
    def list_credentials(identifier: str, request: Request):
        return {"items": _call(credentials.list_credentials, principal(request), identifier)}

    @router.post("/projects/{identifier}/credentials", status_code=201)
    def create_credential(identifier: str, request: Request, body: BodyObject):
        return _call(credentials.create, principal(request), identifier, body, _key(request))

    @router.post("/credentials/{identifier}/revoke")
    def revoke_credential(identifier: str, request: Request, body: BodyObject):
        return _call(credentials.revoke, principal(request), identifier, body, _key(request))

    @router.get("/projects/{identifier}/verification/results")
    def verification_results(identifier: str, request: Request):
        return {"items": _call(verification.list_results, principal(request), identifier)}

    @router.post("/projects/{identifier}/verification/results", status_code=201)
    def verify(identifier: str, request: Request, body: BodyObject):
        return _call(verification.verify, principal(request), identifier, body, _key(request))

    @router.get("/projects/{identifier}/knowledge")
    def knowledge_workspace(identifier: str, request: Request):
        return _call(knowledge.workspace, principal(request), identifier)

    @router.post("/projects/{identifier}/knowledge/proposals", status_code=201)
    def propose(identifier: str, request: Request, body: BodyObject):
        return _call(knowledge.propose, principal(request), identifier, body, _key(request))

    @router.post("/knowledge/proposals/{identifier}/review")
    def review(identifier: str, request: Request, body: BodyObject):
        return _call(knowledge.review, principal(request), identifier, body, _key(request))

    @router.get("/projects/{identifier}/knowledge/search")
    def search(identifier: str, request: Request, q: str = Query("", max_length=1000)):
        return _call(knowledge.search, principal(request), identifier, q)

    @router.post("/projects/{identifier}/knowledge/classify")
    def classify(identifier: str, request: Request, body: BodyObject):
        return _call(knowledge.classify, principal(request), identifier, body)

    @router.get("/knowledge/packs/{identifier}/export")
    def export_pack(identifier: str, request: Request):
        return _call(knowledge.export_pack, principal(request), identifier)

    @router.post("/projects/{identifier}/knowledge/import", status_code=201)
    def import_pack(identifier: str, request: Request, body: BodyObject):
        return _call(knowledge.import_pack, principal(request), identifier, body, _key(request))

    @router.get("/reports/{identifier}/export")
    def report_export(identifier: str, request: Request, finding_id: str | None = None,
                      format: Literal["docx", "md", "zip"] = "docx"):
        actor = principal(request)
        if format == "docx":
            content = _call(export_docx, service, actor, identifier, finding_id=finding_id)
            media_type = CONTENT_TYPE
        else:
            if finding_id is not None:
                raise HTTPException(422, "单问题导出请使用 Word 格式。")
            content = _call(export_review, service, actor, identifier, bundle=format == "zip")
            media_type = "text/markdown" if format == "md" else "application/zip"
        return Response(
            content,
            media_type=media_type,
            headers={
                "Cache-Control": "private, no-store",
                "X-Content-Type-Options": "nosniff",
                "Content-Disposition": f'attachment; filename="security-report.{format}"',
            },
        )

    @router.get("/projects/{identifier}/capability-health")
    def health(identifier: str, request: Request):
        actor = principal(request)
        _call(service.project, actor, identifier)
        return {
            "platform": platform.system(),
            "runtime": [
                {"id": tool, "installed": bool(shutil.which(tool))}
                for tool in ("docker", "git", "bwrap", "magick", "libreoffice")
            ],
            "execution": {
                "uploaded_artifact_execution": False,
                "arbitrary_commands": False,
                "fixed_docker_fixture": "使用既有能力页的 Docker 实测健康，不以命令存在代表容器可用",
            },
            "enabled": [
                "dual_graph",
                "goal_proofs",
                "offline_verification",
                "knowledge_review",
                "signed_data_packs",
                "durable_request_governance",
                "docx_snapshot_export",
                "deployment_assessments",
            ],
            "not_connected": ["external_scanners", "out_of_band_callbacks", "edge_nodes", "object_storage"],
            "not_provided": [
                "c2_execution",
                "persistence_execution",
                "lateral_movement_execution",
                "detection_evasion",
                "arbitrary_untrusted_script_execution",
            ],
            "notes": ["工具可执行文件存在不等于安装安全适配器。", "本接口不自动安装软件或修改系统配置。"],
        }

    @router.post("/projects/{identifier}/maintenance/preview")
    def cleanup_preview(identifier: str, request: Request):
        return _call(maintenance.preview, principal(request), identifier, key=_key(request))

    @router.post("/projects/{identifier}/maintenance/reset")
    def cleanup_reset(identifier: str, request: Request, body: BodyObject):
        return _call(maintenance.reset, principal(request), identifier, body, _key(request))

    app.include_router(router)
