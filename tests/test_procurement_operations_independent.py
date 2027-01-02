"""Independent business integration probes on SQLite and actual PostgreSQL."""
import io
from copy import deepcopy
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient
from test_procurement_operations import decimal_case as decimal_fixture
from test_procurement_operations import decimal_pg_url as pg_fixture
from test_procurement_operations import operations as operations_fixture
from test_procurement_operations import project_cost as cost_fixture

from hive.enterprise.permissions import AccessPolicy
from hive.enterprise.procurement import RESERVATIONS
from hive.enterprise.project_cost import ASSIGNMENTS, BASELINES, REVERSALS
from hive.enterprise.records import RECORDS
from hive.store import AccessError, ConflictError

decimal_case = decimal_fixture
decimal_pg_url = pg_fixture
project_cost = cost_fixture
operations = operations_fixture


def generic_api(c):
    from hive.enterprise.api import install_enterprise_routes

    app = FastAPI()

    @app.exception_handler(ValueError)
    async def errors(_request, error):
        return JSONResponse({"detail": str(error)}, status_code=403 if isinstance(error, AccessError) else 409)

    install_enterprise_routes(app, c.store, SimpleNamespace(), lambda: c.user)
    return TestClient(app)


def test_new_project_absorption_rechecks_effective_change_source_before_mutation(operations):
    c = operations
    old = c.setup()
    change = c.change(old, "8", "400")[0]
    c.apply_change(old, change)
    project = c.project()
    before = {kind: deepcopy(c.store.list(kind, c.user)) for kind in (RESERVATIONS, ASSIGNMENTS, BASELINES)}
    AccessPolicy(c.store).save(c.user, "purchase_change", {"version": 0, "fields": {"reason": {"read": []}}})
    with pytest.raises(AccessError):
        c.baseline(project, old.budget, "1000", absorb=[old.purchase["id"]])
    assert all(c.store.list(kind, c.user) == facts for kind, facts in before.items())


def test_project_change_revalidates_original_cost_file_before_replacing_commitment(operations):
    c = operations
    old = c.setup(project=True)
    source = c.change(old, "8", "400")[0]
    before = deepcopy(c.store.list(RESERVATIONS, c.user))
    _, path = c.materials.download(c.user, old.material["id"])
    path.write_bytes(b"substituted original approved expense file")
    with pytest.raises(ConflictError):
        c.apply_change(old, source)
    assert c.store.list(RESERVATIONS, c.user) == before


@pytest.mark.parametrize("with_cost", [False, True])
def test_project_aggregate_does_not_accept_invalid_return_evidence_in_child_chain(operations, with_cost):
    c = operations
    old = c.setup(project=with_cost)
    project = old.p if with_cost else c.project()
    if not with_cost:
        c.baseline(project, old.budget, "1000", absorb=[old.purchase["id"]])
    returned = c.create_return(old)
    c.confirm(old, returned)
    _, path = c.materials.download(c.user, returned.material["id"])
    path.write_bytes(b"substituted actual physical return handover file")
    summary = c.cost_service.summary(c.user, project["id"])
    assert summary["totals_visibility"] == "restricted"
    assert all(value is None for value in summary["totals"].values())


def test_whole_original_cost_reversal_rechecks_actual_return_evidence_before_writing(operations):
    c = operations
    old = c.setup(project=True)
    returned = c.create_return(old)
    c.confirm(old, returned)
    _, path = c.materials.download(c.user, returned.material["id"])
    path.write_bytes(b"substituted physical handover before original cost reversal")
    before = deepcopy(c.store.list(REVERSALS, c.user))
    with pytest.raises(ConflictError):
        c.cost_service.reverse(c.user, old.cost["id"], {"version": c.current(old.p)["version"],
            "reason": "实际整笔更正要求当前完整来源有效", "idempotency_key": "review-original-whole-reversal"})
    assert c.store.list(REVERSALS, c.user) == before


def test_changed_purchase_absorbs_current_commitment_and_replenishment_records_new_cost(operations):
    c = operations
    old = c.setup(quantity=10, accepted=10)
    returned = c.create_return(old, "4")
    c.confirm(old, returned)
    changed = c.apply_change(old, c.change(old, "8", "400")[0])[0]["change"]
    project = c.project()
    baseline = c.baseline(project, old.budget, "1000", absorb=[old.purchase["id"]])[0]
    replenishment = c.receipt(old.purchase, 2)
    expense, material = c.expense("120")
    c.post(project, expense, material, baseline, receipt=replenishment.source)
    totals = c.cost_service.summary(c.user, project["id"])["totals"]
    assert totals["actual_cost"] == "120" and totals["committed_unspent"] == "280"
    assert totals["available_amount"] == "600"
    assert c.procurement.summary(c.user, old.budget["id"])["reserved_amount"] == "1000"
    summary = c.service.summary(c.user, old.purchase["id"])
    assert summary["gross_accepted_quantity"] == "12" and summary["returned_quantity"] == "4"
    assert summary["net_accepted_quantity"] == "8" and summary["effective"]["change_id"] == changed["id"]


@pytest.mark.parametrize("kind", ["purchase_return", "purchase_change", "purchase_cost_adjustment"])
def test_generic_api_operation_detail_history_list_search_export_obey_current_typed_refs(operations, kind):
    c = operations
    old = c.setup(project=kind == "purchase_cost_adjustment")
    if kind == "purchase_return":
        source = c.create_return(old).source
    elif kind == "purchase_change":
        source = c.change(old, "8", "400")[0]
    else:
        source = c.credit(old, c.create_return(old)).source
    with generic_api(c) as client:
        assert client.get(f"/api/enterprise/records/{source['id']}").status_code == 200
        assert client.get(f"/api/enterprise/records/{source['id']}/history").status_code == 200
        AccessPolicy(c.store).save(c.user, "purchase_request", {"version": 0, "fields": {"budget": {"read": []}}})
        detail = client.get(f"/api/enterprise/records/{source['id']}")
        history = client.get(f"/api/enterprise/records/{source['id']}/history")
        listing = client.get("/api/enterprise/records", params={"object_key": kind})
        search = client.get("/api/enterprise/records", params={"object_key": kind, "search": old.purchase["id"]})
        export = client.get("/api/enterprise/record-export", params={"object_key": kind})
        leaks = {"detail": detail.status_code == 200, "history": history.status_code == 200,
                 "list": source["id"] in listing.text, "search": source["id"] in search.text,
                 "export": source["id"] in export.text}
        assert not any(leaks.values()), leaks
        assert listing.headers["X-Total-Count"] == search.headers["X-Total-Count"] == "0"


def test_generic_operation_history_authorizes_old_refs_after_draft_edit(operations):
    c = operations
    old, current = c.setup(actor=c.member), c.setup()
    source = c.create_return(old, approved=False, material=False).source
    c.records.edit(c.user, source["id"], {"version": c.current(source)["version"], "values": {
        **source["values"], "purchase_id": current.purchase["id"], "receipt_id": current.received.source["id"],
        "posting_id": current.received.posting["id"],
    }})
    c.store.update(RECORDS, old.purchase["id"], c.user, {"scope": "private"})
    with generic_api(c) as client:
        history = client.get(f"/api/enterprise/records/{source['id']}/history")
        assert old.purchase["id"] not in history.text and old.received.source["id"] not in history.text


def test_legacy_purchase_summary_hides_effective_reservation_amount_from_restricted_reader(operations):
    c = operations
    old = c.setup()
    c.apply_change(old, c.change(old, "8", "400")[0])
    AccessPolicy(c.store).save(c.user, "purchase_change", {"version": 0,
        "fields": {"budget": {"read": [{"type": "owner"}]}}})
    summary = c.procurement.summary(c.member, old.purchase["id"])
    assert summary["totals_visibility"] == "restricted" and summary["effective"] is None
    assert summary["reservation"] is None or "amount" not in summary["reservation"]


def test_operation_material_and_process_http_reads_obey_parent_typed_reference_closure(operations):
    c = operations
    old = c.setup()
    returned = c.create_return(old, approved=False, material=False)
    key = "independent-real-original-file"
    uploaded = c.materials.upload(c.user, returned.source["id"], c.current(returned.source)["version"], key,
        "signed-return.txt", io.BytesIO(b"actual original confidential return handover"))["material"]
    source = c.approve(returned.source)
    process_id = source["last_process_id"]
    with generic_api(c) as client:
        assert client.get(f"/api/enterprise/materials/{uploaded['id']}/download").status_code == 200
        assert client.get(f"/api/enterprise/processes/{process_id}").status_code == 200
        AccessPolicy(c.store).save(c.user, "purchase_request", {"version": 0, "fields": {"budget": {"read": []}}})
        listing = client.get(f"/api/enterprise/records/{source['id']}/materials")
        download = client.get(f"/api/enterprise/materials/{uploaded['id']}/download")
        status = client.get("/api/enterprise/material-upload-status", params={"record_id": source["id"], "idempotency_key": key})
        process = client.get(f"/api/enterprise/processes/{process_id}")
        processes = client.get("/api/enterprise/processes")
        leaks = {"material_list": uploaded["id"] in listing.text, "material_download": download.status_code == 200,
                 "material_status": uploaded["id"] in status.text, "process_detail": process.status_code == 200,
                 "process_list": process_id in processes.text}
        assert not any(leaks.values()), leaks
