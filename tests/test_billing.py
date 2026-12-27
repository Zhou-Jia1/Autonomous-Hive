"""Actual runtime receipts with local model fixtures, never real supplier statements."""
import json
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal

from fastapi.testclient import TestClient
import pytest

from hive.api import create_app
from hive.auth import Auth
from hive.billing import BillingService, BillFormatError, CSV_HEADER, parse_bill
from hive.model_routing import RoutingUpdate
from test_model_routing import ordinary_runtime, setup

ROOT = "/api/providers/routing/billing"


def csv(*rows):
    return (CSV_HEADER + "\n" + "\n".join(rows)).encode()


@pytest.mark.parametrize("bad", [
    csv("a,m,1,2,CNY,1", "a,m,1,2,CNY,1"), csv("r,m,1,2,CNY,NaN"), csv("r,m,1,2,CNY,-2"),
    csv("r,m,1,,CNY,0"), csv("r,m,1,2,usd,1.2"), csv("r,m,1,2,USD,1e5"), csv(), b"\xff",
])
def test_reject_malformed_invoices(bad):
    with pytest.raises(BillFormatError):
        parse_bill("id", bad)


def test_billing_import_account_separation_void_and_conflict(tmp_path):
    app = create_app(tmp_path, run_workers=False)
    with TestClient(app) as owner, TestClient(app) as other:
        assert owner.get(ROOT).status_code == 401
        for client, email in ((owner, "owner@billing.test"), (other, "other@billing.test")):
            client.post("/api/auth/register", json={"email": email, "password": "long invoice password"}).raise_for_status()
        saved = owner.post("/api/providers", json={"name": "Model", "api_key": "provider-key",
            "model": "a", "base_url": "https://example.invalid/v1"}).json()
        upload = ROOT + "/import/" + saved["id"]
        headers = {"Origin": "http://testserver"}
        content = csv("private-reference,a,3,5,CNY,0.015")
        def send(client, data, origin=headers):
            return client.post(upload, files={"file": ("invoice.csv", data, "text/csv")}, headers=origin)
        assert send(owner, content, {"Origin": "https://invalid.example"}).status_code == 403
        assert send(other, content).status_code == 404
        assert owner.get(ROOT + "/template").content.decode("utf-8-sig").strip() == CSV_HEADER
        assert send(owner, b"invalid").status_code == 422
        with ThreadPoolExecutor(2) as pool:
            results = list(pool.map(lambda _: send(owner, content).raise_for_status().json(), range(2)))
        assert sorted(r["accepted"] for r in results) == [0, 1]
        batch = next(r["batch_id"] for r in results if r["batch_id"])
        assert send(owner, csv("extra,a,3,5,CNY,0.1", "private-reference,a,3,5,CNY,0.017")).status_code == 409
        report = owner.get(ROOT).json()
        assert report["total"] == 1 and report["matched"] == 0 and not report["comparisons"]
        assert report["totals"][0]["unmatched"] == "0.015"
        assert owner.get(ROOT + "?limit=0").status_code == 422
        assert all(x not in json.dumps(report) for x in ["provider-key", "private-reference"])
        assert other.get(ROOT).json()["total"] == 0
        assert other.get(ROOT + "?batch_id=" + batch).status_code == 404
        void = ROOT + "/batches/" + batch + "/void"
        assert other.post(void, headers=headers).status_code == 404
        for _ in range(2):
            assert owner.post(void, headers=headers).json()["void"]
        assert owner.get(ROOT).json()["total"] == 0
        assert send(owner, content).json()["accepted"] == 1


async def exercise_billing(environment):
    router, user, large, small = setup(environment)
    billing = BillingService(router.store)
    for stage in ("priority", "economy"):
        if stage == "economy":
            router.update(user, RoutingUpdate(version=0, policy={"strategy": "economy"}))
        runtime, model, task = ordinary_runtime(environment, scope="team")
        raw_request = model.request

        async def with_id(*args, **kwargs):
            response, base = await raw_request(*args, **kwargs)
            response.headers["x-request-id"] = f"{stage}-{len(model.requests)}"
            return response, base

        model.request = with_id
        await runtime.execute_turn(user, runtime.claim(user, task["id"]))
        verifier = next(t for t in router.store.list("tasks", user)
                        if t.get("is_verifier") and t["parent_id"] == task["id"])
        await runtime.execute_turn(user, runtime.claim(user, verifier["id"]))
        runtime.maintenance()
        assert router.store.get("tasks", task["id"], user)["status"] == "completed"
    exposed = json.dumps(router.store.list("decisions", user))
    assert "_billing_receipt" not in exposed and "usage_cost_at_configured_rates" not in exposed
    assert "priority-1" not in exposed and "economy-1" not in exposed
    assert billing.report(user)["calls_without_bill"] == 4
    billing.import_bill(user, large["id"], csv("priority-1,large,70,30,CNY,0.00252",
        "priority-2,large,71,30,CNY,0.001", "missing,large,70,30,USD,6.5"))
    assert not billing.report(user)["comparisons"]
    billing.import_bill(user, small["id"], csv("economy-1,small,70,30,CNY,0.000112",
        "economy-2,small,70,30,USD,0.01"))
    report = billing.report(user, limit=1)
    assert report["calls"] == 4 and report["matched"] == 2 and len(report["items"]) == 1
    assert report["counts"] == {"currency_mismatch": 1, "matched": 2, "missing_call": 1, "usage_mismatch": 1}
    assert len(report["totals"]) == 2
    assert Decimal(report["totals"][0]["matched"]) == Decimal("0.002632")
    assert Decimal(report["totals"][0]["difference"]) == Decimal("0.001202")
    assert report["comparisons"] == [{"currency": "CNY", "stage": "work", "pairs": 1,
                                     "priority": "0.00252", "economy": "0.000112", "difference": "0.002408"}]
    other, _ = Auth(router.store).register("other@billing.test", "other long password", "Other",
                                          invite_token=Auth(router.store).invite(user))
    assert billing.report(other)["calls"] == billing.report(other)["total"] == 0


async def test_live_receipt_mapping_with_fixture_model(environment):
    await exercise_billing(environment)

