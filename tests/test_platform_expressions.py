"""Contract-typed decimal comparisons, static checks and actual approval routing."""
from copy import deepcopy
from decimal import Decimal
from pathlib import Path
import json

import pytest

from hive.platform_v1.contracts import PlatformError
from hive.platform_v1.validation import (
    compile_expression, compute_formulas, evaluate, expression_values, validate_required,
)
from hive.platform_v1.workflow_models import validate_definition
from test_platform_finance import VOUCHERS, draft, ledger_company


def test_configured_expressions_are_valid_without_a_sample_record():
    catalog = Path(__file__).resolve().parents[1] / "hive/platform_v1/catalog.json"
    def sources(node):
        if isinstance(node, dict):
            for key, value in node.items():
                if key in {"guard", "requiredIf", "showIf", "formula", "defaultExpr"}:
                    yield value
                else:
                    yield from sources(value)
        if isinstance(node, list):
            for value in node:
                yield from sources(value)
    expressions = list(sources(json.loads(catalog.read_text(encoding="utf8"))))
    assert expressions and all(compile_expression(v) for v in expressions)


def test_exact_numbers_while_codes_and_dates_remain_text():
    fields = [{"key":"a", "type":"money"}, {"key":"b", "type":"rate"}, {"key":"c", "type":"int"},
              {"key":"serial", "type":"text"}, {"key":"day", "type":"date"}]
    record = {"a":"7.01", "b":"25", "c":8, "serial":"0007", "day":"2026-09-11"}
    scope = expression_values(fields, record)
    assert evaluate("a < c < b && serial != '7' && day < '2026-12-01'", scope)
    assert scope["a"] == Decimal("7.01") and record["a"] == "7.01"
    assert not evaluate("b <= a", scope)
    assert evaluate("b == a", expression_values(fields, {**record, "a": "25.00000000"}))
    assert not evaluate("a == b", expression_values(fields, {
        **record, "a":"9007199254740992.000001", "b":"9007199254740992.000002"}))
    assert not evaluate("a > b", expression_values(fields, {**record, "b":"75"}))


def test_line_and_parent_fields_use_their_declared_types():
    schema = {"fields":[{"key":"budget","type":"money"}, {"key":"threshold","type":"money"},
                        {"key":"approval","type":"text","label":"支持凭据","requiredIf":"budget > threshold"}],
              "lines":{"fields":[{"key":"cost", "type":"money"},
                                 {"key":"flag","type":"int","formula":"IF(cost > parent.budget, 1, 0)"}]}}
    row = {"budget": "25", "threshold":"7", "lines":[{"cost":"8"}, {"cost":"31"}]}
    compute_formulas(schema, row, today="2026-01-01")
    assert [part["flag"] for part in row["lines"]] == [0, 1]
    with pytest.raises(PlatformError) as error:
        validate_required(schema, row, today="2026-01-01")
    assert error.value.fields[0]["field"] == "approval"


def graph(director):
    return {"name":"按金额审核", "entity":"fin.voucher", "nodes":[
        {"type":"start","id":"s"}, {"type":"condition","id":"gate"},
        *[{"type":"approval","id":k,"name":k,"assignee":{"kind":"user","value":director}}
          for k in ("large", "regular")], {"type":"end","id":"e"}],
        "edges":[{"id":"enter","from":"s","to":"gate"},
                 {"id":"high","from":"gate","to":"large","condition":"total_debit >= 10 && total_debit == total_credit"},
                 {"id":"other","from":"gate","to":"regular","isDefault":True},
                 {"id":"done","from":"large","to":"e"},{"id":"finish","from":"regular","to":"e"}]}


def test_static_validation_rejects_invalid_inactive_branches_and_function_arity():
    definition = graph("director")
    saved = deepcopy(definition)
    assert not validate_definition(definition)["errors"]
    assert saved == definition
    for source in ("true || UNKNOWN(amount)", "IF(true, 1, SUM(1, row._private))", "ROUND(amount)",
                   "LEN(lines) > 2 && ()", "1.1e400 > 1", "10 ** 3 > 0", ["invalid"]):
        definition["edges"][1]["condition"] = source
        assert validate_definition(definition)["errors"]


def test_workflow_compiles_with_no_record_then_routes_posted_precision_at_threshold(tmp_path):
    with ledger_company(tmp_path) as co:
        path = "/workflow/definitions/generic_approval.fin.voucher"
        co.api("admin", path, graph(co.ids["director"]), method="PUT")
        co.api("admin", path + "/publish", {"data_version":1})
        for value, route in (("9.99","regular"), ("10.00","large"), ("10.01","large")):
            row = co.action("writer", VOUCHERS, draft(co, value), "submit")
            with co.repo.read() as c:
                instance = co.repo.get(c, "workflow_instances", co.tenant, row["workflow_instance_id"])
            steps = [step["detail"] for step in instance["history"] if step["type"] == "route"]
            assert steps == (["high"] if route == "large" else ["other"])
            task, = co.api("director", "/workflow/tasks")
            co.api("director", "/workflow/tasks/" + task["id"] + "/decision",
                   {"decision":"approve", "version":task["data_version"]})

