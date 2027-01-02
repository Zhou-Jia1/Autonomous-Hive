"""Closed contracts for the enterprise execution bridge, never model authority."""
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

from hive.enterprise.supplier_governance_contract import OPERATION_SOURCE
from hive.enterprise.supplier_governance_models import Operation, SupplierSourceCreate

TOOL_NAMES = (
    "enterprise.supplier.options", "enterprise.supplier.summary", "enterprise.supplier.eligibility",
    "enterprise.supplier.source.read", "enterprise.supplier.source.preview", "enterprise.supplier.source.create",
    "enterprise.supplier.command.status", "enterprise.materials.list", "enterprise.materials.read",
    "enterprise.materials.attach", "enterprise.materials.status", "enterprise.review.submit",
    "enterprise.review.read", "enterprise.review.status", "enterprise.supplier.source.apply",
)
SUPPLIER_OPERATIONS = frozenset(OPERATION_SOURCE)
UNIT_OPERATIONS = frozenset({"category_define", "scope_policy"})
ID = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=160)]
IntentID = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]
Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=2000)]
SHA = Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{64}$")]


class StrictContract(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)


class ResourceBindings(StrictContract):
    supplier_ids: list[ID] = Field(default_factory=list, max_length=200)
    purchase_ids: list[ID] = Field(default_factory=list, max_length=200)
    scope_keys: list[ID] = Field(default_factory=list, max_length=200)
    source_ids: list[ID] = Field(default_factory=list, max_length=200)
    unit_ids: list[ID] = Field(default_factory=list, max_length=200)
    unit_root_operations: list[ID] = Field(default_factory=list, max_length=2)

    @model_validator(mode="after")
    def closed_sets(self):
        for name in type(self).model_fields:
            values = getattr(self, name)
            if len(values) != len(set(values)) or "*" in values:
                raise ValueError("业务绑定必须是明确且不重复的标识集合。")
        if set(self.unit_root_operations) - UNIT_OPERATIONS:
            raise ValueError("单位根操作不受支持。")
        if self.unit_root_operations and not self.unit_ids:
            raise ValueError("单位根操作需要明确组织。")
        return self


class DelegationCreate(StrictContract):
    root_task_id: ID
    tool_names: list[ID] = Field(default_factory=list, max_length=15)
    supplier_operations: list[ID] = Field(default_factory=list, max_length=15)
    resource_bindings: ResourceBindings = Field(default_factory=ResourceBindings)
    source_scope: Literal["private", "team"] = "private"
    review_definition_id: ID | None = None
    allow_descendants: bool = False
    expires_at: float | None = Field(default=None, gt=0)
    reason: Text
    idempotency_key: ID

    @model_validator(mode="after")
    def names(self):
        if len(set(self.tool_names)) != len(self.tool_names) or set(self.tool_names) - set(TOOL_NAMES):
            raise ValueError("须选择实际企业工具的精确名称。")
        if (len(set(self.supplier_operations)) != len(self.supplier_operations)
                or set(self.supplier_operations) - SUPPLIER_OPERATIONS):
            raise ValueError("治理操作必须明确且不重复。")
        if set(self.resource_bindings.unit_root_operations) - set(self.supplier_operations):
            raise ValueError("单位根操作不能超过委托操作。")
        if "enterprise.review.submit" in self.tool_names and not self.review_definition_id:
            raise ValueError("提交审核需要固定审批定义。")
        return self


class DelegationNarrow(StrictContract):
    version: int = Field(ge=1)
    tool_names: list[ID] = Field(max_length=15)
    supplier_operations: list[ID] = Field(max_length=15)
    resource_bindings: ResourceBindings
    allow_descendants: bool
    expires_at: float | None
    reason: Text

    @model_validator(mode="after")
    def names(self):
        if (len(set(self.tool_names)) != len(self.tool_names) or set(self.tool_names) - set(TOOL_NAMES)
                or len(set(self.supplier_operations)) != len(self.supplier_operations)
                or set(self.supplier_operations) - SUPPLIER_OPERATIONS):
            raise ValueError("收窄集合须使用不重复的正式名称。")
        if self.expires_at is not None and self.expires_at <= 0:
            raise ValueError("截止时间无效。")
        return self


class SourceRequest(StrictContract):
    anchor_id: ID | None = None
    version: int | None = Field(default=None, ge=1)
    reason: Text
    data: Operation

    @model_validator(mode="after")
    def anchor_pair(self):
        if (self.anchor_id is None) != (self.version is None):
            raise ValueError("所选来源须同时提供真实版本。")
        SupplierSourceCreate(anchor_id=self.anchor_id, version=self.version, scope="private", reason=self.reason,
                             idempotency_key="bridge-dto-validation", data=self.data, extra_values={})
        return self


class SourceCreate(StrictContract):
    intent_id: IntentID
    request: SourceRequest


class TaskInputMaterial(StrictContract):
    kind: Literal["task_input"]
    material_id: ID
    expected_sha256: SHA
    expected_bytes: int = Field(gt=0, le=100_000_000)
    display_name: ID


class GeneratedWorkspaceFile(StrictContract):
    kind: Literal["workspace_generated"]
    relative_path: Annotated[str, StringConstraints(min_length=1, max_length=500)]
    expected_sha256: SHA
    expected_bytes: int = Field(gt=0, le=100_000_000)
    display_name: ID

    @model_validator(mode="after")
    def relative(self):
        value = self.relative_path.replace("\\", "/")
        if (value.startswith("/") or ":" in value or any(
                p.casefold() in {"", ".", "..", ".receipts", ".executions"} or p != p.rstrip(" .")
                for p in value.split("/"))):
            raise ValueError("材料须为当前工作区中的普通相对文件。")
        return self


MaterialOrigin = Annotated[TaskInputMaterial | GeneratedWorkspaceFile, Field(discriminator="kind")]


class MaterialAttach(StrictContract):
    intent_id: IntentID
    source_id: ID
    source_version: int = Field(ge=1)
    origin: MaterialOrigin


class CommandStatus(StrictContract):
    intent_id: IntentID
    action: Literal["create", "apply", "attach", "submit"]


class SourceApply(StrictContract):
    intent_id: IntentID
    source_id: ID
    source_version: int = Field(ge=1)
    material_id: ID


class SupplierOptions(StrictContract):
    supplier_id: ID | None = None


class SupplierSummary(StrictContract):
    supplier_id: ID


class SupplierEligibility(StrictContract):
    supplier_id: ID
    purchase_id: ID
    operation: ID

    @model_validator(mode="after")
    def new_commitment(self):
        from hive.enterprise.supplier_governance_contract import NEW_OPERATIONS
        if self.operation not in NEW_OPERATIONS:
            raise ValueError("仅能查询明确的新增承诺操作。")
        return self


class SourceRead(StrictContract):
    source_id: ID


class SourcePreview(StrictContract):
    request: SourceRequest


class MaterialList(StrictContract):
    record_id: ID


class MaterialRead(StrictContract):
    material_id: ID
    view: Literal["metadata", "text"] = "metadata"
    offset: int = Field(default=0, ge=0)
    limit: int = Field(default=2000, ge=1, le=20000)


class MaterialStatus(StrictContract):
    source_id: ID
    intent_id: IntentID


class ReviewSubmit(StrictContract):
    intent_id: IntentID
    source_id: ID
    source_version: int = Field(ge=1)


class ReviewRead(StrictContract):
    process_id: ID


class ReviewStatus(StrictContract):
    intent_id: IntentID


TOOL_INPUTS = dict(zip(TOOL_NAMES, (
    SupplierOptions, SupplierSummary, SupplierEligibility, SourceRead, SourcePreview, SourceCreate,
    CommandStatus, MaterialList, MaterialRead, MaterialAttach, MaterialStatus, ReviewSubmit, ReviewRead,
    ReviewStatus, SourceApply,
), strict=True))


class DerivedResourceBinding(StrictContract):
    protocol: Literal["enterprise_tool_resource_binding_v1"]
    tenant_id: ID
    root_task_id: ID
    delegation_id: ID
    owner_user_id: ID
    owner_identity_version: int = Field(ge=0)
    resource_kind: Literal["supplier_source"]
    resource_id: ID
    intent_id: ID
    origin_operation_id: ID
    supplier_operation: ID
    source_scope: Literal["private", "team"]
    request_digest: SHA
    created_at: ID

    @model_validator(mode="after")
    def operation_name(self):
        if self.supplier_operation not in SUPPLIER_OPERATIONS:
            raise ValueError("派生来源的治理操作无效。")
        return self


class DerivedSourceValidation(StrictContract):
    """Trusted adapter proof AFTER exact intent/commit/generated-command checks.

    Never accept this object from a model or HTTP caller. The base layer checks
    its exact source/operation and all direct resource sets against current
    delegation bounds; the adapter is responsible for deriving the complete sets.
    """
    source_id: ID
    supplier_operation: ID
    supplier_ids: list[ID]
    purchase_ids: list[ID]
    scope_keys: list[ID]
    unit_ids: list[ID]
