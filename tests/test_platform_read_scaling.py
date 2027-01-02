"""Measure complete permission-aware list reads on isolated SQL data."""
from contextlib import contextmanager
import json
from time import perf_counter

import pytest

from hive.platform_v1.contracts import PlatformError
from hive.store import Principal
from test_platform_business_purchasing import Company

ENTITY = "erp.purchase_order"
LINKED = "erp.purchase_request"


def seed(co, start, count):
    """Direct fixture inserts keep write/numbering throughput out of this read probe."""
    with co.repo.transaction() as c:
        for ix in range(start, start + count):
            base = {"company_id": co.company, "owner_id": co.ids["buyer"],
                    "scope": "company", "state": "draft"}
            ref = f"req-{ix:08d}"
            co.repo.insert(c, "records." + LINKED, co.tenant, {**base,
                "entity": LINKED, "code": f"PR-{ix}", "reason": "审批理由"}, document_id=ref)
            co.repo.insert(c, "records." + ENTITY, co.tenant, {**base, "entity": ENTITY,
                "code": f"PO-{ix:08d}", "total": str(ix), "purchase_request": ref,
                "lines": [{"qty": "2", "item": f"item-{ix}"}],
                "links": [{"id": ref, "entity": LINKED, "relation": "source"}]},
                document_id=f"ord-{ix:08d}")


def measured(co, ctx, monkeypatch, **query):
    select_count = 0
    original = co.repo.store._read_snapshot

    def count(sql):
        nonlocal select_count
        if sql.lstrip().upper().startswith("SELECT"):
            select_count += 1

    @contextmanager
    def traced():
        with original() as c:
            if hasattr(c, "set_trace_callback"):
                c.set_trace_callback(count)
                try:
                    yield c
                finally:
                    c.set_trace_callback(None)
            else:
                execute = c.execute

                def trace_pg(query, parameters=()):
                    count(query)
                    return execute(query, parameters)

                c.execute = trace_pg
                yield c

    with monkeypatch.context() as patch:
        patch.setattr(co.repo.store, "_read_snapshot", traced)
        started = perf_counter()
        result = co.svc.records.list(ctx, ENTITY, view=True, limit=15, sort="total", order="desc", **query)
        metric = {"total": result["total"], "returned": len(result["items"]),
                  "selects": select_count, "elapsed_ms": round((perf_counter() - started) * 1000, 2)}
        print("workspace_read", json.dumps(metric))
        return result, select_count


def actor(co, name):
    return co.svc.identity.resolve(Principal(co.ids[name], co.tenant, "", ""))


def test_permission_scope_and_sql_roundtrips(tmp_path, monkeypatch):
    exercise_page(Company(tmp_path), monkeypatch)


def exercise_page(co, monkeypatch):
    lead = actor(co, "lead")
    seed(co, 0, 15)
    small, before = measured(co, lead, monkeypatch)
    seed(co, 15, 585)
    full, after = measured(co, lead, monkeypatch)
    assert small["total"] == 15 and full["total"] == 600
    assert full["state_counts"] == {"draft": 600}
    assert [int(x["total"]) for x in full["items"]] == list(range(599, 584, -1))
    assert all(row["links"] and row["_titles"]["purchase_request"] != "受限记录" for row in full["items"])
    assert after <= before + 3 and after < 70
    # The list and workspace title must agree about the other side of a handoff.
    warehouse = actor(co, "warehouse")
    page, _ = measured(co, warehouse, monkeypatch, search="PO-00000599")
    line, = page["items"]
    assert not line["links"] and line["_titles"]["purchase_request"] == "受限记录"
    assert measured(co, actor(co, "outside"), monkeypatch)[0]["total"] == 0
    # Scopes only live for the current read. A cached context cannot preserve access.
    with co.repo.transaction() as c:
        pos = co.repo.get(c, "org_positions", co.tenant, lead.position_id)
        co.repo.replace(c, "org_positions", co.tenant, pos["id"], {**pos, "roles": ["employee"]},
                        expected_version=pos["data_version"])
    with pytest.raises(PlatformError) as exc:
        co.svc.records.list(lead, ENTITY)
    assert exc.value.status == 403

def test_per_row_conditions_and_masked_fields_are_not_cached_as_decisions(tmp_path, monkeypatch):
    co = Company(tmp_path)
    lead = actor(co, "lead")
    seed(co, 0, 6)
    with co.repo.transaction() as c:
        co.repo.insert(c, "iam_policies", co.tenant, {"applies": [ENTITY + ":read"],
            "enabled": True, "effect": "deny", "when": 'resource.code == "PO-00000001"',
            "message": "受限单据"}, document_id="restricted")
        co.repo.insert(c, "iam_field_rules", co.tenant, {"role_id": "purchasing_manager",
            "entity": ENTITY, "field": "code", "access": "mask"})
    data, _ = measured(co, lead, monkeypatch)
    assert data["total"] == 5 and "ord-00000001" not in {row["id"] for row in data["items"]}
    assert all("PO-0000" not in row["code"] and "PO-0000" not in row["_title"] for row in data["items"])
    assert measured(co, lead, monkeypatch, search="PO-00000003")[0]["total"] == 0
    for query in ({"sort": "code"}, {"filters": {"code": ["PO-00000003"]}}):
        with pytest.raises(PlatformError) as exc:
            co.svc.records.list(lead, ENTITY, query)
        assert exc.value.code == "FIELD_FORBIDDEN"


