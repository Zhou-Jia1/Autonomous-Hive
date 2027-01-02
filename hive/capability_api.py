"""Catalogue, portable candidate packages and explicit OpenAPI import previews."""

from fastapi import Depends
from pydantic import Field

from hive.capability_catalog import catalogue_response
from hive.models import CapabilityCreate, Contract
from hive.openapi import export_candidate, preview
from hive.store import ConflictError


class OpenAPIPreview(Contract):
    document: dict
    prefix: str = "service"
    base_url: str | None = None
    credential_id: str | None = None
    scope: str = "private"


class CapabilityPackage(Contract):
    version: int = 1
    capabilities: list[CapabilityCreate] = Field(min_length=1, max_length=300)


def check_name(store, principal, name, builtins, excluding=None, task=None):
    if name.startswith("mcp.") or any(item["name"] == name for item in builtins):
        raise ValueError("Capability name is reserved")
    from hive.enterprise.tool_capabilities import capability_visible

    existing = [item for item in store.query("capabilities", principal, filters={"name": name}, limit=5000)
                if capability_visible(store, principal, task, item)]
    if any(item["id"] != excluding for item in existing):
        raise ConflictError(f"A visible capability already uses the name {name}")


def register_candidate(store, principal, body, builtins, task=None):
    from hive.enterprise.tool_capabilities import protected_capability_task

    protected = protected_capability_task(store, principal, task)
    check_name(store, principal, body.name, builtins, task=task)
    if body.configuration.get("credential_id"):
        store.get("credentials", body.configuration["credential_id"], principal)
    result, created = store.create_once(
        "capabilities",
        {
            **body.model_dump(exclude={"scope", "kind"}),
            "executor_kind": body.kind,
            "status": "candidate",
            "evaluations": [],
        },
        principal,
        f"capability-name:{protected['_bridge_root_id'] + ':' if protected else ''}{body.name}",
        scope="private" if protected else body.scope,
        task_id=protected["id"] if protected else None,
        guard={"task_id": protected["id"], "lease_epoch": protected.get("lease_epoch", 0),
               "status": protected["status"]} if protected else None,
    )
    if not created:
        raise ConflictError("This capability name has already been registered")
    return result


def install_capability_routes(app, store, runtime, principal, builtins):
    @app.get("/api/capabilities/catalog")
    def catalogue(user=Depends(principal)):
        return catalogue_response(runtime.tools, user)

    @app.post("/api/capabilities/openapi/preview")
    def openapi_preview(body: OpenAPIPreview, user=Depends(principal)):
        if body.credential_id:
            store.get("credentials", body.credential_id, user)
        return preview(body.document, body.prefix, body.base_url, body.credential_id, body.scope)

    @app.post("/api/capabilities/import")
    def import_candidates(body: CapabilityPackage, user=Depends(principal)):
        if body.version != 1 or len(body.model_dump_json().encode()) > 5_000_000:
            raise ValueError("Supported package version is 1; maximum size is 5 MB")
        names = [item.name for item in body.capabilities]
        if len(names) != len(set(names)):
            raise ValueError("Package contains duplicate capability names")
        for item in body.capabilities:
            check_name(store, user, item.name, builtins)
            credential_id = item.configuration.get("credential_id")
            if credential_id:
                store.get("credentials", credential_id, user)
        return {"items": [register_candidate(store, user, item, builtins) for item in body.capabilities]}

    @app.get("/api/capabilities/{capability_id}/export")
    def export(capability_id: str, user=Depends(principal)):
        return {
            "version": 1,
            "capabilities": [export_candidate(store.get("capabilities", capability_id, user))],
        }

    @app.get("/api/capabilities/{capability_id}/usage")
    def usage(capability_id: str, user=Depends(principal)):
        capability = store.get("capabilities", capability_id, user)
        return store.query(
            "operations",
            user,
            filters={"name": capability["name"]},
            limit=20,
            order_by=[("created_at", "desc")],
        )

    @app.patch("/api/capabilities/{capability_id}")
    def edit(capability_id: str, body: CapabilityCreate, user=Depends(principal)):
        current = store.get("capabilities", capability_id, user)
        if current["name"] != body.name:
            raise ValueError("Keep the capability identifier stable; import a new name for a distinct tool")
        check_name(store, user, body.name, builtins, excluding=capability_id)
        credential_id = body.configuration.get("credential_id")
        if credential_id:
            store.get("credentials", credential_id, user)
        return store.update(
            "capabilities",
            capability_id,
            user,
            {
                **body.model_dump(exclude={"kind"}),
                "executor_kind": body.kind,
                "status": "candidate",
                "evaluations": [],
                "validation_receipt": None,
            },
            expected_version=current["version"],
        )
