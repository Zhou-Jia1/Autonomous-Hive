"""Pure configuration DTOs, not publication proof, delegation or domain authority."""

import math
import re
from typing import Annotated, Any, Literal, Union, get_args, get_origin

from pydantic import BaseModel, Field, StringConstraints, model_validator

from hive.enterprise.supplier_governance_models import Operation
from hive.enterprise.tool_models import ID, SHA, MaterialOrigin, SourceRequest, StrictContract

ConversionID = Literal["identity", "iso_date", "decimal_string"]
TargetOperation = Literal[
    "category_define",
    "scope_policy",
    "origin_mapping",
    "registration",
    "identity_resolution",
    "qualification",
    "qualification_withdrawal",
    "admission",
    "capability",
    "contact_change",
    "performance",
    "performance_review",
    "risk",
    "exit",
    "exit_close",
]
Pointer = Annotated[str, StringConstraints(max_length=2000)]
OPERATION_MODELS = {
    get_args(model.model_fields["operation"].annotation)[0]: model
    for model in get_args(get_args(Operation)[0])
}
FIXED_ONLY_FIELDS = frozenset({"responsible_user_id", "handling_owner_id", "visibility"})
MATERIAL_FIELDS = {
    "task_input": frozenset({"material_id", "expected_sha256", "expected_bytes", "display_name"}),
    "workspace_generated": frozenset({"relative_path", "expected_sha256", "expected_bytes", "display_name"}),
}


def pointer_tokens(pointer):
    """RFC 6901 string form, without URI decoding, attributes or expressions."""
    if not isinstance(pointer, str) or len(pointer) > 2000:
        raise ValueError("JSON Pointer须为有界字符串。")
    if pointer == "":
        return ()
    if not pointer.startswith("/") or re.search(r"~(?![01])", pointer):
        raise ValueError("须使用精确JSON Pointer，转义仅允许~0与~1。")
    tokens = tuple(part.replace("~1", "/").replace("~0", "~") for part in pointer[1:].split("/"))
    if len(tokens) > 32:
        raise ValueError("JSON Pointer层级过深。")
    return tokens


def json_value(value, ancestors=None):
    """Only real finite JSON values; never invoke custom mapping/object hooks."""
    if value is None or type(value) in {str, bool, int}:
        return value
    if type(value) is float:
        if not math.isfinite(value):
            raise ValueError("JSON数字必须有限。")
        return value
    if type(value) not in {dict, list}:
        raise ValueError("映射值须为普通JSON。")
    ancestors = set() if ancestors is None else ancestors
    if len(ancestors) >= 64:
        raise ValueError("JSON结构超过安全层级。")
    if id(value) in ancestors:
        raise ValueError("映射值不能循环引用。")
    ancestors = ancestors | {id(value)}
    if type(value) is dict:
        if any(type(key) is not str for key in value):
            raise ValueError("JSON对象键须为字符串。")
        for item in value.values():
            json_value(item, ancestors)
    else:
        for item in value:
            json_value(item, ancestors)
    return value


def _unwrap(annotation):
    while get_origin(annotation) is Annotated:
        annotation = get_args(annotation)[0]
    if get_origin(annotation) in {Union, type(str | None)}:
        members = [item for item in get_args(annotation) if item is not type(None)]
        if len(members) == 1:
            return _unwrap(members[0])
    return annotation


def target_tokens(pointer, operation, *, dynamic=False):
    tokens = pointer_tokens(pointer)
    if tokens and tokens[0] in {"reason", "anchor_id", "version"} and len(tokens) == 1:
        return tokens
    if len(tokens) < 2 or tokens[0] != "data":
        raise ValueError("只能选择SourceRequest的明确可写字段，不能整包映射。")
    field = tokens[1]
    if field in {"operation", "reviewer_user_ids"}:
        raise ValueError("操作和审核人只能由配置或正式host绑定提供。")
    if dynamic and field in FIXED_ONLY_FIELDS:
        raise ValueError("业务责任人与可见性仅允许用户明确固定。")
    annotation = OPERATION_MODELS[operation]
    for token in tokens[1:]:
        annotation = _unwrap(annotation)
        if isinstance(annotation, type) and issubclass(annotation, BaseModel):
            if token not in annotation.model_fields:
                raise ValueError("目标不是已发布DTO的实际可写字段。")
            annotation = annotation.model_fields[token].annotation
        elif get_origin(annotation) is list:
            if re.fullmatch(r"0|[1-9][0-9]*", token, re.ASCII) is None or len(token) > 2 or int(token) >= 100:
                raise ValueError("DTO数组索引须为0至99的规范索引。")
            annotation = get_args(annotation)[0]
        else:
            raise ValueError("标量字段不能继续作为路径或任意对象。")
    return tokens


def _overlaps(paths):
    seen = []
    for path in paths:
        tokens = pointer_tokens(path)
        if any(tokens[: len(old)] == old or old[: len(tokens)] == tokens for old in seen):
            raise ValueError("映射目标不能重复、覆盖或同时指定父子字段。")
        seen.append(tokens)


class FieldMap(StrictContract):
    output_json_pointer: Pointer
    target_dto_field: Pointer
    conversion_id: ConversionID = "identity"

    @model_validator(mode="after")
    def paths(self):
        pointer_tokens(self.output_json_pointer)
        if not pointer_tokens(self.target_dto_field):
            raise ValueError("目标不能是整个请求。")
        return self


class MaterialOutputBinding(StrictContract):
    kind: Literal["task_input", "workspace_generated"]
    field_map: list[FieldMap] = Field(default_factory=list, max_length=20)
    fixed_fields: dict[str, Any] = Field(default_factory=dict, max_length=20)

    @model_validator(mode="after")
    def fields(self):
        json_value(self.fixed_fields)
        targets = [item.target_dto_field for item in self.field_map] + list(self.fixed_fields)
        _overlaps(targets)
        for target in targets:
            tokens = pointer_tokens(target)
            if len(tokens) != 1 or tokens[0] not in MATERIAL_FIELDS[self.kind]:
                raise ValueError("材料仅映射所选来源类型的路径/ID、SHA、bytes和展示名。")
        return self


class MappingCreate(StrictContract):
    source_node_id: ID
    expected_output_schema_digest: SHA
    target_adapter: Literal["supplier_governance_v1"] = "supplier_governance_v1"
    target_operation: TargetOperation
    field_map: list[FieldMap] = Field(default_factory=list, max_length=200)
    fixed_fields: dict[str, Any] = Field(default_factory=dict, max_length=200)
    material_output_binding: MaterialOutputBinding | None = None

    @model_validator(mode="after")
    def fields(self):
        if self.source_node_id == "*":
            raise ValueError("映射须选定实际来源节点。")
        json_value(self.fixed_fields)
        _overlaps([item.target_dto_field for item in self.field_map] + list(self.fixed_fields))
        for item in self.field_map:
            target_tokens(item.target_dto_field, self.target_operation, dynamic=True)
        for target in self.fixed_fields:
            target_tokens(target, self.target_operation)
        return self


class AssemblyIssue(StrictContract):
    field: str
    code: Literal[
        "invalid_pointer", "invalid_conversion", "invalid_json", "invalid_target", "invalid_review_binding"
    ]


class AssemblyResult(StrictContract):
    status: Literal["ready", "needs_input", "invalid_input"]
    request: SourceRequest | None = None
    material_origin: MaterialOrigin | None = None
    missing_fields: list[str] = Field(default_factory=list)
    missing_material_fields: list[str] = Field(default_factory=list)
    issues: list[AssemblyIssue] = Field(default_factory=list)
