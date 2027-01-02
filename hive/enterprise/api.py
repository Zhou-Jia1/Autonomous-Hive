"""Enterprise workbench routes; additive to existing task and report APIs."""

from collections import Counter

from fastapi import Depends, Query, Response
from fastapi.responses import RedirectResponse

from hive.enterprise.apps import APP_BY_KEY, APPS
from hive.enterprise.records import (
    INSTALLATIONS,
    RecordCreate,
    RecordEdit,
    RecordMigration,
    RecordService,
    SchemaCreate,
    SchemaEdit,
)
from hive.store import NotFoundError


def install_enterprise_routes(app, store, runtime, principal):
    from hive.enterprise.proposal_api import install_proposal_routes
    from hive.enterprise.proposal_handover_acceptance import install_handover_acceptance_routes
    from hive.enterprise.proposal_prepare_options import install_proposal_prepare_options_routes
    from hive.enterprise.proposal_tasks import install_proposal_task_routes
    from hive.enterprise.tool_api import install_tool_bridge_routes

    app.state.enterprise_tool_bridge = install_tool_bridge_routes(app, store, principal, runtime)
    app.state.enterprise_proposal_mappings = install_proposal_routes(app, store, principal)
    # Static options/list routes must precede the dynamic prepared-task reader.
    app.state.enterprise_proposal_prepare_options = install_proposal_prepare_options_routes(app, store, principal)
    app.state.enterprise_proposal_tasks = install_proposal_task_routes(app, store, principal)
    app.state.enterprise_proposal_handover_acceptances = install_handover_acceptance_routes(app, store, principal)
    from hive.enterprise.fulfillment import install_fulfillment_routes
    from hive.enterprise.lifecycle import install_lifecycle_routes
    from hive.enterprise.materials import install_record_material_routes
    from hive.enterprise.organisation import install_organisation_routes
    from hive.enterprise.permissions import install_permission_routes
    from hive.enterprise.processes import install_process_routes
    from hive.enterprise.procurement import install_procurement_routes
    from hive.enterprise.procurement_batch_receipts import install_procurement_batch_receipt_routes
    from hive.enterprise.procurement_economic_transitions import (
        install_procurement_economic_transition_routes,
    )
    from hive.enterprise.procurement_finance_profiles import install_procurement_finance_profile_routes
    from hive.enterprise.procurement_invoices import install_procurement_invoice_routes
    from hive.enterprise.procurement_lot_orders import install_procurement_lot_routes
    from hive.enterprise.procurement_operations import install_procurement_operations_routes
    from hive.enterprise.procurement_payables import install_procurement_payable_routes
    from hive.enterprise.procurement_planning import install_procurement_planning_routes
    from hive.enterprise.procurement_purpose_corrections import install_procurement_purpose_routes
    from hive.enterprise.procurement_settlement import install_procurement_settlement_routes
    from hive.enterprise.procurement_sourcing import install_procurement_sourcing_routes
    from hive.enterprise.project_cost import install_project_cost_routes
    from hive.enterprise.project_execution import install_project_execution_routes
    from hive.enterprise.project_governance import install_project_governance_routes
    from hive.enterprise.project_review import install_project_review_routes
    from hive.enterprise.reconciliation import install_reconciliation_routes
    from hive.enterprise.revenue import install_revenue_routes
    from hive.enterprise.supplier_governance import install_supplier_governance_routes

    service = RecordService(store)
    app.state.enterprise_materials = install_record_material_routes(app, store, principal)
    app.state.enterprise_revenue = install_revenue_routes(app, store, principal, app.state.enterprise_materials)
    app.state.enterprise_fulfillment = install_fulfillment_routes(app, store, runtime, principal)
    runtime.enterprise_fulfillment = app.state.enterprise_fulfillment
    app.state.enterprise_project_cost = install_project_cost_routes(app, store, principal, app.state.enterprise_materials)
    app.state.enterprise_project_execution = install_project_execution_routes(app, store, principal, app.state.enterprise_materials)
    app.state.enterprise_project_governance = install_project_governance_routes(app, store, principal, app.state.enterprise_project_execution, app.state.enterprise_materials)
    app.state.enterprise_project_review = install_project_review_routes(app, store, principal,
        app.state.enterprise_project_execution, app.state.enterprise_project_governance, app.state.enterprise_materials)
    app.state.enterprise_reconciliation = install_reconciliation_routes(app, store, runtime, principal)
    runtime.enterprise_reconciliation = app.state.enterprise_reconciliation
    app.state.enterprise_permissions = install_permission_routes(app, store, principal)
    app.state.enterprise_lifecycle = install_lifecycle_routes(app, store, principal)
    install_organisation_routes(app, store, principal)
    app.state.enterprise_procurement = install_procurement_routes(app, store, principal)
    app.state.enterprise_procurement_operations = install_procurement_operations_routes(app, store, principal, app.state.enterprise_materials)
    app.state.enterprise_procurement_sourcing = install_procurement_sourcing_routes(app, store, principal, app.state.enterprise_materials)
    app.state.enterprise_procurement_planning = install_procurement_planning_routes(app, store, principal, app.state.enterprise_materials)
    app.state.enterprise_procurement_lots = install_procurement_lot_routes(app, store, principal, app.state.enterprise_materials)
    app.state.enterprise_procurement_receipt_batches = install_procurement_batch_receipt_routes(app, store, principal, app.state.enterprise_materials)
    app.state.enterprise_procurement_finance_profiles = install_procurement_finance_profile_routes(app, store, principal, app.state.enterprise_materials)
    app.state.enterprise_procurement_invoices = install_procurement_invoice_routes(app, store, principal, app.state.enterprise_materials)
    app.state.enterprise_procurement_payables = install_procurement_payable_routes(app, store, principal, app.state.enterprise_materials)
    app.state.enterprise_procurement_settlement = install_procurement_settlement_routes(app, store, principal, app.state.enterprise_materials)
    app.state.enterprise_procurement_purpose = install_procurement_purpose_routes(app, store, principal, app.state.enterprise_materials)
    app.state.enterprise_procurement_economic_transitions = install_procurement_economic_transition_routes(app, store, principal, app.state.enterprise_materials)
    app.state.enterprise_supplier_governance = install_supplier_governance_routes(
        app, store, principal, app.state.enterprise_materials
    )
    processes = install_process_routes(app, store, runtime, principal)
    runtime.enterprise_processes = processes
    app.state.enterprise_records = service
    app.state.enterprise_processes = processes
    from hive.enterprise.work_item_api import install_work_item_routes

    app.state.enterprise_work_items = install_work_item_routes(app, store, runtime, principal)
    runtime.enterprise_work_items = app.state.enterprise_work_items
    from hive.enterprise.work_view_api import install_work_view_routes

    app.state.enterprise_work_views = install_work_view_routes(app, store, runtime, principal)
    from hive.enterprise.workforce_api import install_workforce_routes

    app.state.enterprise_workforce_privacy = install_workforce_routes(app, store, runtime, principal)

    @app.get("/enterprise")
    def enterprise_home():
        return RedirectResponse("/legacy/enterprise.html")

    @app.get("/api/enterprise/catalog")
    def catalogue(user=Depends(principal)):
        installed = {item["key"] for item in store.list(INSTALLATIONS, user)}
        return {
            "apps": [
                {
                    **{key: value for key, value in item.items() if key != "schemas"},
                    "installed": item["key"] in installed,
                }
                for item in APPS
            ],
            "schemas": service.schemas(user),
            "delivery_note": "当前提供可安装业务对象、表单、版本记录与流程；未连接的专业系统不执行外部操作。",
        }

    @app.post("/api/enterprise/apps/{key}/install")
    def install(key: str, user=Depends(principal)):
        if key not in APP_BY_KEY:
            raise NotFoundError("业务应用不存在。")
        return service.install(user, APP_BY_KEY[key])

    @app.get("/api/enterprise/schemas")
    def schemas(user=Depends(principal)):
        return service.schemas(user)

    @app.post("/api/enterprise/schemas")
    def publish_schema(body: SchemaCreate, user=Depends(principal)):
        return service.publish_schema(user, body)

    @app.patch("/api/enterprise/schemas/{key}")
    def revise_schema(key: str, body: SchemaEdit, user=Depends(principal)):
        return service.revise_schema(user, key, body)

    @app.get("/api/enterprise/schemas/{key}/history")
    def schema_history(key: str, user=Depends(principal)):
        return service.schema_history(user, key)

    @app.get("/api/enterprise/records")
    def records(
        response: Response,
        object_key: str | None = None,
        search: str = "",
        status: str | None = None,
        offset: int = Query(default=0, ge=0),
        limit: int = Query(default=200, ge=1, le=1000),
        user=Depends(principal),
    ):
        rows, total = service.records(user, object_key, search, status, offset, limit)
        response.headers["X-Total-Count"] = str(total)
        response.headers["X-Page-Offset"] = str(offset)
        return rows

    @app.post("/api/enterprise/records")
    def create_record(body: RecordCreate, user=Depends(principal)):
        return service.create(user, body)

    @app.get("/api/enterprise/record-export")
    def export_records(object_key: str, user=Depends(principal)):
        return Response(service.export_csv(user, object_key), media_type="text/csv; charset=utf-8",
                        headers={"Content-Disposition": 'attachment; filename="business-records.csv"'})

    @app.get("/api/enterprise/record-create-status")
    def record_create_status(idempotency_key: str = Query(min_length=1, max_length=160), user=Depends(principal)):
        return service.create_status(user, idempotency_key)

    @app.get("/api/enterprise/records/{record_id}")
    def record(record_id: str, user=Depends(principal)):
        return service.get(user, record_id)

    @app.patch("/api/enterprise/records/{record_id}")
    def edit_record(record_id: str, body: RecordEdit, user=Depends(principal)):
        return service.edit(user, record_id, body)

    @app.delete("/api/enterprise/records/{record_id}")
    def archive_record(record_id: str, version: int = Query(ge=1), user=Depends(principal)):
        return service.archive(user, record_id, version)

    @app.get("/api/enterprise/records/{record_id}/history")
    def history(record_id: str, user=Depends(principal)):
        return service.history(user, record_id)

    @app.post("/api/enterprise/records/{record_id}/migrate")
    def migrate_record(record_id: str, body: RecordMigration, user=Depends(principal)):
        return service.migrate(user, record_id, body)

    @app.get("/api/enterprise/overview")
    def overview(user=Depends(principal)):
        records, _ = service.records(user, limit=2**63 - 1)
        installations = store.list(INSTALLATIONS, user)
        return {
            "installed_apps": len(installations),
            "business_records": len(records),
            "record_statuses": dict(Counter(record["status"] for record in records)),
            "object_counts": dict(Counter(record["object_key"] for record in records)),
            "scope": "当前用户可见的业务记录",
        }

    return service
