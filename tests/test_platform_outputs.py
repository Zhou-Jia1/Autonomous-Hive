"""Real workspace export and print with department and column restrictions."""
import csv
from io import StringIO

from hive.platform_v1.api import PREFIX
from hive.platform_v1.delivery import EventDelivery
from hive.platform_v1.outputs import OUTPUTS
from test_platform_business_purchasing import Company, PO
from test_platform_read_scaling import ENTITY, seed


def exercise_outputs(co):
    seed(co, 0, 225)
    with co.repo.transaction() as c:
        doc = co.repo.get(c, "records." + ENTITY, co.tenant, "ord-00000000")
        co.repo.replace(c, "records." + ENTITY, co.tenant, doc["id"],
                        {**doc, "code": "\t=2+3", "total": "12345000.50"}, expected_version=doc["data_version"])
        co.repo.insert(c, "iam_field_rules", co.tenant, {"role_id": "purchasing_manager",
            "entity": ENTITY, "field": "total", "access": "mask"})
        co.repo.insert(c, "iam_policies", co.tenant, {"applies": [ENTITY + ":export", ENTITY + ":print"],
            "enabled": True, "effect": "deny", "when": 'resource.code == "PO-00000001"',
            "message": "限制输出"}, document_id="no-export")
    path = PO + "/export?sort=id&order=asc"
    co.api("warehouse", path, status=403)
    co.api("warehouse", PO + "/print-preview", {"ids": [doc["id"]]}, status=403)
    data = co.api("lead", path)
    assert data["total"] == 224 and data["rows"] == 200 and data["truncated"]
    assert "total" in data["masked"] and "12345000" not in data["content"]
    response = co.client.get(PREFIX + path + "&download=1",
                             headers={"Authorization": "Bearer " + co.tokens["lead"]})
    assert response.is_success and response.headers["Content-Type"].startswith("text/csv")
    assert response.headers["x-export-rows"] == "224" and response.headers["cache-control"] == "no-store"
    rows = list(csv.reader(StringIO(response.content.decode("utf-8-sig"))))
    assert len(rows) == 225 and rows[1][0] == "'\t=2+3"
    assert "PO-00000001" not in response.text and "12345000" not in response.text
    assert "PO-00000224" in response.text and "PR-224" in response.text
    co.api("lead", PO + "/print-preview", {"ids": [doc["id"], "ord-00000001"]}, status=404)
    preview = co.api("lead", PO + "/print-preview", {"ids": [doc["id"]]})
    assert "12345000" not in str(preview)
    assert preview["items"][0]["id"] == doc["id"] and "links" not in preview["items"][0]
    with co.repo.read() as c:
        stored = co.repo.list(c, OUTPUTS, co.tenant)
        assert len(stored) == 3 and "PO-0000" not in str(stored) and "12345000" not in str(stored)
    delivery = EventDelivery(co.repo)
    while delivery.pump(100):
        pass
    with co.repo.read() as c:
        events = c.execute("""SELECT o.state FROM platform_outbox o JOIN platform_events e ON
              e.tenant_id=o.tenant_id AND e.event_id=o.event_id
              WHERE e.topic='platform.records.output' AND o.tenant_id=?""", (co.tenant,)).fetchall()
        assert len(events) == 3 and all(r["state"] == "delivered" for r in events)


def test_output_scopes_and_audit(tmp_path):
    co = Company(tmp_path)
    with co.client:
        exercise_outputs(co)

