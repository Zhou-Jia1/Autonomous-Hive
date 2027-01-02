"""Pure explicit conversion. No file reads, publication proof or domain calls."""

import re
from copy import deepcopy

from jsonschema import Draft202012Validator
from jsonschema.exceptions import SchemaError
from pydantic import TypeAdapter, ValidationError

from hive.enterprise.decimal_values import decimal_value
from hive.enterprise.proposal_models import (
    OPERATION_MODELS,
    AssemblyIssue,
    AssemblyResult,
    MappingCreate,
    json_value,
    pointer_tokens,
)
from hive.enterprise.records import stable_id
from hive.enterprise.supplier_governance_models import day
from hive.enterprise.tool_models import ID, MaterialOrigin, SourceRequest

_MISSING = object()


def schema_digest(schema):
    """Shared stable_id contract; validates only Schema shape, not publication."""
    if type(schema) is not dict:
        raise ValueError("输出Schema须为JSON对象。")
    json_value(schema)
    pending = [schema]
    while pending:
        item = pending.pop()
        if type(item) is dict:
            if any(
                key in item and (not isinstance(item[key], str) or not item[key].startswith("#"))
                for key in ("$ref", "$dynamicRef")
            ):
                raise ValueError("输出Schema只允许本地引用。")
            pending.extend(item.values())
        elif type(item) is list:
            pending.extend(item)
    try:
        Draft202012Validator.check_schema(schema)
    except SchemaError:
        raise ValueError("输出Schema无效。") from None
    return stable_id(schema)


def _mapping(value):
    # Revalidate even an instance: nested lists/dicts may have been edited.
    raw = value.model_dump(mode="python") if isinstance(value, MappingCreate) else value
    return MappingCreate.model_validate(raw)


def validate_mapping(mapping, actual_schema):
    result = _mapping(mapping)
    if result.expected_output_schema_digest != schema_digest(actual_schema):
        raise ValueError("映射与实际输出Schema摘要不匹配。")
    return result


def read_json_pointer(value, pointer):
    for token in pointer_tokens(pointer):
        if type(value) is dict:
            if token not in value:
                return _MISSING
            value = value[token]
        elif type(value) is list:
            if re.fullmatch(r"0|[1-9][0-9]*", token, re.ASCII) is None:
                raise ValueError("数组读取须使用规范索引。")
            if len(token) > 20 or int(token) >= len(value):
                return _MISSING
            value = value[int(token)]
        else:
            return _MISSING
    return value


def _convert(value, conversion):
    if conversion == "iso_date":
        day(value)
    elif conversion == "decimal_string":
        decimal_value(value)
    return deepcopy(value)


def _assign(target, tokens, value):
    cursor = target
    for index, token in enumerate(tokens):
        last = index == len(tokens) - 1
        if type(cursor) is list:
            position = int(token)
            while len(cursor) <= position:
                cursor.append(_MISSING)
            if last:
                cursor[position] = value
                return
            if cursor[position] is _MISSING:
                cursor[position] = [] if tokens[index + 1].isdigit() else {}
            cursor = cursor[position]
        else:
            if last:
                cursor[token] = value
                return
            if token not in cursor:
                cursor[token] = [] if tokens[index + 1].isdigit() else {}
            cursor = cursor[token]


def _pointer(tokens):
    return "/" + "/".join(str(token).replace("~", "~0").replace("/", "~1") for token in tokens)


def _holes(value, path=()):
    if value is _MISSING:
        return [_pointer(path)]
    if type(value) is dict:
        return [field for key, item in value.items() for field in _holes(item, (*path, key))]
    if type(value) is list:
        return [field for key, item in enumerate(value) for field in _holes(item, (*path, key))]
    return []


def _populate(target, binding, output, missing, issues, prefix=""):
    for path, value in binding.fixed_fields.items():
        _assign(target, pointer_tokens(path), deepcopy(value))
    for item in binding.field_map:
        path = prefix + item.target_dto_field
        try:
            value = read_json_pointer(output, item.output_json_pointer)
        except ValueError:
            issues.append(AssemblyIssue(field=path, code="invalid_pointer"))
            continue
        if value is _MISSING:
            missing.append(path)
            continue
        try:
            value = _convert(value, item.conversion_id)
        except (TypeError, ValueError):
            issues.append(AssemblyIssue(field=path, code="invalid_conversion"))
            continue
        _assign(target, pointer_tokens(item.target_dto_field), value)


def _validation_errors(error, operation, missing, issues, *, material=False):
    for item in error.errors(include_input=False, include_context=False, include_url=False):
        tokens = list(item["loc"])
        if material:
            if tokens and tokens[0] in {"task_input", "workspace_generated"}:
                tokens.pop(0)
            path = "/material" + _pointer(tokens)
        else:
            if len(tokens) > 1 and tokens[:2] == ["data", operation]:
                tokens.pop(1)
            path = _pointer(tokens)
        if item["type"] == "missing":
            missing.append(path)
        elif not material and missing and path in {"/", "/data"} and item["type"] == "value_error":
            # Conditional required fields were already identified explicitly;
            # an aggregate validator cannot make their absence a system fault.
            continue
        else:
            issues.append(AssemblyIssue(field=path, code="invalid_target"))


def _conditional_missing(target):
    result = []
    if target.get("anchor_id") is not None and target.get("version") is None:
        result.append("/version")
    if target.get("version") is not None and target.get("anchor_id") is None:
        result.append("/anchor_id")
    data = target["data"]
    if data.get("operation") == "risk" and data.get("decision") == "restore":
        result.extend(
            "/data/" + key for key in ("previous_risk_id", "restoration_basis") if not data.get(key)
        )
    if (
        data.get("operation") == "admission"
        and data.get("decision") == "conditional"
        and not data.get("limits")
    ):
        result.append("/data/limits")
    if (
        data.get("operation") == "performance"
        and data.get("order_kind") == "allocated"
        and not data.get("order_line_id")
    ):
        result.append("/data/order_line_id")
    return result


def _lexical_material_path(value):
    for part in value.replace("\\", "/").split("/"):
        name = part.split(".")[0].casefold()
        if name in {"con", "prn", "aux", "nul"} or re.fullmatch(r"(com|lpt)[1-9]", name):
            raise ValueError("材料路径不能使用设备名。")


def assemble(mapping, output, *, schema_digest, reviewer_user_ids):
    """Convert host-verified output; ready means DTO-ready, never authorized."""
    mapping = _mapping(mapping)
    if schema_digest != mapping.expected_output_schema_digest:
        raise ValueError("已给输出Schema摘要与映射不匹配。")
    issues, missing, material_missing = [], [], []
    try:
        json_value(output)
    except ValueError:
        return AssemblyResult(status="invalid_input", issues=[AssemblyIssue(field="", code="invalid_json")])
    target = {"data": {"operation": mapping.target_operation}}
    _populate(target, mapping, output, missing, issues)
    if "reviewer_user_ids" in OPERATION_MODELS[mapping.target_operation].model_fields:
        if reviewer_user_ids == []:
            missing.append("/data/reviewer_user_ids")
        else:
            try:
                reviewers = TypeAdapter(list[ID]).validate_python(reviewer_user_ids, strict=True)
                if len(reviewers) != len(set(reviewers)):
                    raise ValueError("重复审核人。")
                target["data"]["reviewer_user_ids"] = reviewers
            except (ValueError, ValidationError):
                issues.append(AssemblyIssue(field="/data/reviewer_user_ids", code="invalid_review_binding"))
    missing.extend(_holes(target))
    missing.extend(_conditional_missing(target))
    request = None
    if not missing and not issues:
        try:
            request = SourceRequest.model_validate(target, strict=True)
        except ValidationError as error:
            _validation_errors(error, mapping.target_operation, missing, issues)
    else:
        # Still discover independent required fields without passing sparse holes
        # or rejected conversion placeholders through a business DTO.
        if not _holes(target):
            try:
                SourceRequest.model_validate(target, strict=True)
            except ValidationError as error:
                _validation_errors(error, mapping.target_operation, missing, issues)
    material = None
    if mapping.material_output_binding is not None:
        origin = {"kind": mapping.material_output_binding.kind}
        material_issues = []
        _populate(
            origin, mapping.material_output_binding, output, material_missing, material_issues, "/material"
        )
        if not material_issues:
            try:
                material = TypeAdapter(MaterialOrigin).validate_python(origin, strict=True)
                if material.kind == "workspace_generated":
                    _lexical_material_path(material.relative_path)
            except ValidationError as error:
                _validation_errors(error, "", material_missing, material_issues, material=True)
                material = None
            except ValueError:
                material_issues.append(AssemblyIssue(field="/material/relative_path", code="invalid_target"))
                material = None
        issues.extend(material_issues)
    status = "invalid_input" if issues else "needs_input" if missing or material_missing else "ready"
    return AssemblyResult(
        status=status,
        request=request,
        material_origin=material,
        missing_fields=sorted(set(missing)),
        missing_material_fields=sorted(set(material_missing)),
        issues=issues,
    )
