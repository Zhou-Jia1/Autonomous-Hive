"""Strict command DTOs. No supplied approval, eligibility or computed metrics."""

from datetime import date
from typing import Annotated, Literal

from pydantic import BeforeValidator, Field, StrictBool, StrictInt, StringConstraints, model_validator

from hive.enterprise.decimal_values import decimal_value
from hive.enterprise.records import Contract

ID = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=160)]
Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=2000)]
Code = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]
Currency = Annotated[str, StringConstraints(pattern=r"^[A-Z]{3}$")]
IdentityInput = Annotated[str, StringConstraints(min_length=1, max_length=2000)]


def day(value):
    if not isinstance(value, str) or date.fromisoformat(value).isoformat() != value:
        raise ValueError("业务日期须为YYYY-MM-DD。")
    return value


def positive(value):
    if decimal_value(value) <= 0:
        raise ValueError("数量或金额须为严格正十进制字符串。")
    return value


def exact(value):
    decimal_value(value)
    return value


Day = Annotated[str, BeforeValidator(day)]
Positive = Annotated[str, BeforeValidator(positive)]


class FactRef(Contract):
    kind: ID
    id: ID


class Dated(Contract):
    valid_from: Day
    valid_until: Day

    @model_validator(mode="after")
    def ordered(self):
        if self.valid_until < self.valid_from:
            raise ValueError("结束日不能早于起始日；截止当日包含在内。")
        return self


class CategoryDefine(Contract):
    operation: Literal["category_define"]
    organization_unit_id: ID
    code: Code
    label: Text
    rule_version: Code
    previous_category_id: ID | None = None


class ScopePolicy(Dated):
    operation: Literal["scope_policy"]
    organization_unit_id: ID
    category_id: ID
    region: Code
    buyer_id: ID | None = None
    policy_version: Code
    enabled: StrictBool
    enforcement: Literal["selected_origins", "all_new_commitments"]
    legacy_strategy: Literal["unreviewed_requires_review"] = "unreviewed_requires_review"
    required_qualification_types: list[Code] = Field(default_factory=list, max_length=100)
    allowed_grades: list[Code] = Field(min_length=1, max_length=50)
    reviewer_user_ids: list[ID] = Field(min_length=1, max_length=100)
    previous_policy_id: ID | None = None


class OriginMapping(Contract):
    operation: Literal["origin_mapping"]
    purchase_id: ID
    policy_id: ID
    previous_mapping_id: ID | None = None


class Registration(Contract):
    operation: Literal["registration"]
    supplier_id: ID
    jurisdiction: Code
    identity_scheme: Literal["manual_exact_v1"] = "manual_exact_v1"
    identity_value: IdentityInput
    legal_name: Text
    aliases: list[Text] = Field(default_factory=list, max_length=100)
    submitted_date: Day
    submitter_kind: Literal["internal_reentry"] = "internal_reentry"
    responsible_user_id: ID


class IdentityResolution(Contract):
    operation: Literal["identity_resolution"]
    candidate_id: ID
    decision: Literal["link_existing", "reject_registration"]
    reviewer_user_ids: list[ID] = Field(min_length=1, max_length=100)
    review_basis: Text


class Qualification(Dated):
    operation: Literal["qualification"]
    supplier_id: ID
    policy_ids: list[ID] = Field(min_length=1, max_length=100)
    qualification_type: Code
    rule_version: Code
    certificate_reference: Text
    declared_issuer: Text
    information_date: Day
    previous_qualification_id: ID | None = None
    reviewer_user_ids: list[ID] = Field(min_length=1, max_length=100)


class QualificationWithdrawal(Contract):
    operation: Literal["qualification_withdrawal"]
    qualification_id: ID
    withdrawal_date: Day
    reviewer_user_ids: list[ID] = Field(min_length=1, max_length=100)


class AdmissionLimit(Contract):
    operation: Literal[
        "quote_create",
        "quote_edit",
        "quote_submit",
        "order_create",
        "order_issue",
        "order_increase",
        "supplier_change",
    ]
    currency: Currency
    maximum_amount: Positive


class Admission(Dated):
    operation: Literal["admission"]
    supplier_id: ID
    policy_id: ID
    decision: Literal["admitted", "conditional", "rejected"]
    grade: Code
    rule_version: Code
    qualification_ids: list[ID] = Field(default_factory=list, max_length=100)
    reviewer_user_ids: list[ID] = Field(min_length=1, max_length=100)
    review_basis: Text
    review_due: Day
    limits: list[AdmissionLimit] = Field(default_factory=list, max_length=100)
    previous_admission_id: ID | None = None

    @model_validator(mode="after")
    def actual_conditions(self):
        if not self.valid_from <= self.review_due <= self.valid_until:
            raise ValueError("复审日须位于本次准入有效期内。")
        if (self.decision == "conditional") != bool(self.limits):
            raise ValueError("附条件准入须明确逐操作币种限额，其他结论不携带条件限额。")
        if len({(item.operation, item.currency) for item in self.limits}) != len(self.limits):
            raise ValueError("附条件限额不能重复。")
        return self


class Capability(Dated):
    operation: Literal["capability"]
    supplier_id: ID
    policy_ids: list[ID] = Field(min_length=1, max_length=100)
    capacity: Positive
    capacity_unit: Code
    period_start: Day
    period_end: Day
    delivery_regions: list[Code] = Field(min_length=1, max_length=100)
    information_date: Day
    declared_by: Text
    reviewer_user_ids: list[ID] = Field(min_length=1, max_length=100)
    previous_capability_id: ID | None = None

    @model_validator(mode="after")
    def period(self):
        if self.period_end < self.period_start:
            raise ValueError("产能期间终日不能早于起日。")
        return self


class ContactChange(Dated):
    operation: Literal["contact_change"]
    supplier_id: ID
    purpose: Code
    name: Text
    channel_type: Literal["phone", "email", "postal", "internal_contact"]
    channel: Text
    visibility: Literal["private", "team"]
    reviewer_user_ids: list[ID] = Field(min_length=1, max_length=100)
    previous_contact_id: ID | None = None


class Performance(Contract):
    operation: Literal["performance"]
    supplier_id: ID
    order_kind: Literal["legacy", "allocated"]
    issue_id: ID
    order_line_id: ID | None = None
    evaluation_date: Day
    rule_version: Literal["actual_delivery_v1"] = "actual_delivery_v1"
    dimension: Code
    score: Annotated[str, BeforeValidator(exact)]
    opinion: Text
    reviewer_user_ids: list[ID] = Field(min_length=1, max_length=100)

    @model_validator(mode="after")
    def line_and_score(self):
        if (self.order_kind == "allocated") != bool(self.order_line_id):
            raise ValueError("批次订单评价须选实际订单行；单笔订单不用猜行标识。")
        if not 0 <= decimal_value(self.score) <= 100:
            raise ValueError("主观评分范围为0至100，不能冒充事实指标。")
        return self


class PerformanceReview(Contract):
    operation: Literal["performance_review"]
    performance_id: ID
    review_type: Literal["internal_objection", "review", "correction"]
    opinion: Text
    dimension: Code
    score: Annotated[str, BeforeValidator(exact)] | None = None
    reviewer_user_ids: list[ID] = Field(min_length=1, max_length=100)
    previous_review_id: ID | None = None


class Risk(Dated):
    operation: Literal["risk"]
    supplier_id: ID
    policy_id: ID
    decision: Literal["report", "suspend", "restore"]
    category: Code
    evidence_date: Day
    description: Text
    reviewer_user_ids: list[ID] = Field(min_length=1, max_length=100)
    previous_risk_id: ID | None = None
    restoration_basis: Text | None = None

    @model_validator(mode="after")
    def restored(self):
        if self.decision == "restore" and (not self.previous_risk_id or not self.restoration_basis):
            raise ValueError("恢复须引用当前暂停及新的真实整改依据。")
        return self


class Exit(Contract):
    operation: Literal["exit"]
    supplier_id: ID
    policy_ids: list[ID] = Field(min_length=1, max_length=100)
    exit_date: Day
    handling_owner_id: ID
    handling_due: Day
    reviewer_user_ids: list[ID] = Field(min_length=1, max_length=100)
    obligations_strategy: Literal["retain_actual_obligations"] = "retain_actual_obligations"


class ExitClose(Contract):
    operation: Literal["exit_close"]
    exit_id: ID
    reviewer_user_ids: list[ID] = Field(min_length=1, max_length=100)
    closure_basis: Text


Operation = Annotated[
    CategoryDefine
    | ScopePolicy
    | OriginMapping
    | Registration
    | IdentityResolution
    | Qualification
    | QualificationWithdrawal
    | Admission
    | Capability
    | ContactChange
    | Performance
    | PerformanceReview
    | Risk
    | Exit
    | ExitClose,
    Field(discriminator="operation"),
]


class SupplierSourceCreate(Contract):
    anchor_id: ID | None = None
    version: StrictInt | None = Field(default=None, ge=1)
    scope: Literal["private", "team"] = "team"
    reason: Text
    idempotency_key: ID
    data: Operation
    extra_values: dict = Field(default_factory=dict)

    @model_validator(mode="after")
    def version_pair(self):
        if bool(self.anchor_id) != (self.version is not None):
            raise ValueError("选中资料时须同时提供真实当前版本。")
        for name, value in self.data.model_dump().items():
            if name.endswith(("_ids", "_types", "_grades", "_regions")) and len(value or []) != len(
                set(value or [])
            ):
                raise ValueError("同一命令不能重复列出相同引用、评审人或范围。")
        if self.data.operation == "registration" and not self.data.identity_value.strip():
            raise ValueError("身份原文不能全为空白。")
        if {"account_number", "account_holder", "bank_name", "sealed", "secret_ref", "fingerprint"} & set(
            self.extra_values
        ):
            raise ValueError("治理来源不接收账户明文或账户激活字段，请使用N独立账户办理。")
        return self


class SupplierSourceApply(Contract):
    version: StrictInt = Field(ge=1)
    material_id: ID
    idempotency_key: ID


class SupplierCaseAction(Contract):
    version: StrictInt = Field(ge=1)
    action: Literal["acknowledge", "resolve"]
    reason: Text
    idempotency_key: ID
