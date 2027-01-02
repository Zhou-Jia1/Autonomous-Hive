"""Strict procurement invoice and three-way matching commands."""
from datetime import date
from typing import Annotated, Literal

from pydantic import AfterValidator, Field, StrictInt, StrictStr, model_validator

from hive.enterprise.decimal_values import decimal_value
from hive.enterprise.procurement import exact_sum
from hive.enterprise.records import Contract


def nonnegative(value):
    if decimal_value(value) < 0:
        raise ValueError('数量和金额须为非负十进制字符串。')
    return value


def iso_date(value):
    if date.fromisoformat(value).isoformat() != value:
        raise ValueError('日期须为YYYY-MM-DD。')
    return value


Amount = Annotated[StrictStr, AfterValidator(nonnegative)]
Date = Annotated[StrictStr, AfterValidator(iso_date)]
Identifier = Annotated[StrictStr, Field(min_length=1, max_length=160)]
Version = Annotated[StrictInt, Field(ge=1)]


class CreateCommand(Contract):
    reason: StrictStr = Field(min_length=1, max_length=10000)
    idempotency_key: Identifier
    extra_values: dict = Field(default_factory=dict)


class ApplyCommand(Contract):
    version: Version
    material_id: Identifier
    idempotency_key: Identifier


class InvoiceLine(Contract):
    key: Identifier
    kind: Literal['goods', 'charge'] = 'goods'
    description: StrictStr = Field(min_length=1, max_length=2000)
    quantity: Amount | None = None
    unit: StrictStr = Field(default='', max_length=100)
    net_amount: Amount
    tax_amount: Amount
    gross_amount: Amount
    original_fields: dict[StrictStr, StrictStr] = Field(default_factory=dict)

    @model_validator(mode='after')
    def meaningful(self):
        if decimal_value(self.gross_amount) != exact_sum([decimal_value(self.net_amount), decimal_value(self.tax_amount)]):
            raise ValueError('票面含税金额须等于明确净额加税额，不隐式舍入。')
        if self.kind == 'goods' and (self.quantity is None or decimal_value(self.quantity) <= 0 or not self.unit.strip()):
            raise ValueError('物品行须明确正数量和单位。')
        if self.kind == 'charge' and (self.quantity is not None or self.unit):
            raise ValueError('无实物费用行不伪造数量或单位。')
        return self


class CreateInvoice(CreateCommand):
    anchor_id: Identifier
    buyer_id: Identifier
    supplier_profile_id: Identifier
    identity_scheme: Literal['literal_v1'] = 'literal_v1'
    official_identity: StrictStr = Field(min_length=1, max_length=200)
    invoice_type: StrictStr = Field(min_length=1, max_length=100)
    invoice_date: Date
    currency: StrictStr = Field(pattern=r'^[A-Z]{3}$')
    direction: Literal['blue', 'red'] = 'blue'
    original_invoice_id: Identifier | None = None
    lines: list[InvoiceLine] = Field(min_length=1, max_length=100)
    manual_review: StrictStr = Field(min_length=1, max_length=10000)

    @model_validator(mode='after')
    def unique(self):
        if len({line.key for line in self.lines}) != len(self.lines):
            raise ValueError('票面行标识不能重复。')
        if not self.official_identity.strip() or (self.direction == 'red') != bool(self.original_invoice_id):
            raise ValueError('红字须指向原蓝字票，蓝字不附造原票关联。')
        if exact_sum(decimal_value(line.gross_amount) for line in self.lines) <= 0:
            raise ValueError('本次发票含税总额须为正。')
        return self


class OrderRef(Contract):
    kind: Literal['allocated', 'legacy']
    order_id: Identifier
    issue_id: Identifier
    order_line_id: Identifier | None = None


class ReceiptRef(Contract):
    posting_id: Identifier
    binding_id: Identifier | None = None
    legacy_link_id: Identifier | None = None


class ComponentAllocation(Contract):
    invoice_component: Literal['net', 'tax']
    order_component: Literal['net', 'tax', 'freight']
    amount: Amount


class DueBasis(Contract):
    type: Literal['invoice_date', 'receipt_date', 'fixed_date']
    date: Date
    reason: StrictStr = Field(min_length=1, max_length=4000)


class MatchLine(Contract):
    key: Identifier
    invoice_line_id: Identifier
    order_ref: OrderRef
    receipt_ref: ReceiptRef
    expected_capacity_epoch: Annotated[StrictInt, Field(ge=0)] = 0
    quantity: Amount | None = None
    unit: StrictStr = Field(default='', max_length=100)
    net_amount: Amount
    tax_amount: Amount
    gross_amount: Amount
    component_allocations: list[ComponentAllocation] = Field(min_length=1, max_length=20)
    due_basis: DueBasis

    @model_validator(mode='after')
    def sums(self):
        if decimal_value(self.gross_amount) != exact_sum([decimal_value(self.net_amount), decimal_value(self.tax_amount)]):
            raise ValueError('匹配含税额须等于净额加税额。')
        for key in ['net', 'tax']:
            if exact_sum(decimal_value(v.amount) for v in self.component_allocations if v.invoice_component == key) != decimal_value(getattr(self, key + '_amount')):
                raise ValueError('发票金额组件须逐项完整桥接真实订单组成。')
        return self


class CoverageGrant(Contract):
    cost_entry_id: Identifier
    payable_key: Identifier
    debt_component_id: Literal['net', 'tax']
    amount: Amount
    economic_slice_key: Identifier


class AdvanceTransfer(Contract):
    advance_id: Identifier
    payable_key: Identifier
    amount: Amount
    payment_event_id: Identifier | None = None


class CoverageRelease(Contract):
    coverage_id: Identifier
    amount: Amount


class TransferRelease(Contract):
    transfer_id: Identifier
    quantity: Amount


class CreateInvoiceMatch(CreateCommand):
    invoice_id: Identifier
    expected_invoice_epoch: Annotated[StrictInt, Field(ge=0)] = 0
    origin_versions: dict[StrictStr, Version]
    lines: list[MatchLine] = Field(min_length=1, max_length=100)
    coverage_grants: list[CoverageGrant] = Field(default_factory=list, max_length=200)
    advance_transfers: list[AdvanceTransfer] = Field(default_factory=list, max_length=100)

    @model_validator(mode='after')
    def unique(self):
        keys = [line.key for line in self.lines]
        if len(set(keys)) != len(keys) or not self.origin_versions:
            raise ValueError('匹配行标识须唯一并明确全部原需求版本。')
        if any(grant.payable_key not in keys for grant in [*self.coverage_grants, *self.advance_transfers]):
            raise ValueError('成本覆盖须引用本次真实匹配片段。')
        return self


class ApplyInvoiceMatch(ApplyCommand):
    origin_versions: dict[StrictStr, Version]


class CreateLegacyLink(CreateCommand):
    purchase_id: Identifier
    purchase_version: Version
    posting_id: Identifier
    order_ref: OrderRef
    quantity: Amount
    unit: StrictStr = Field(min_length=1, max_length=100)
    net_amount: Amount
    tax_amount: Amount
    freight_amount: Amount


class ChangeCapacity(CreateCommand):
    order_ref: OrderRef
    expected_epoch: Annotated[StrictInt, Field(ge=0)]
    quantity_cap: Amount
    net_cap: Amount
    tax_cap: Amount
    freight_cap: Amount


class CorrectInvoiceMatch(CreateCommand):
    match_id: Identifier
    expected_epoch: Annotated[StrictInt, Field(ge=0)]
    mode: Literal['credit', 'release', 'transfer']
    quantity: Amount
    net_amount: Amount
    tax_amount: Amount
    red_invoice_id: Identifier | None = None
    red_invoice_line_id: Identifier | None = None
    replacement_receipt: ReceiptRef | None = None
    coverage_releases: list[CoverageRelease] = Field(default_factory=list, max_length=200)
    transfer_releases: list[TransferRelease] = Field(default_factory=list, max_length=100)

    @model_validator(mode='after')
    def authority(self):
        if self.mode == 'credit' and not (self.red_invoice_id and self.red_invoice_line_id):
            raise ValueError('正式贷项须使用真实登记红字票及对应票面行。')
        if self.mode == 'transfer' and (self.replacement_receipt is None or decimal_value(self.net_amount) or decimal_value(self.tax_amount)):
            raise ValueError('换货只迁移真实履约覆盖，不增加金额或应付。')
        return self
