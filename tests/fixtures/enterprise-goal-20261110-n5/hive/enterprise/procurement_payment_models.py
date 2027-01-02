"""Strict commands for local AP collaboration; no command asserts bank success."""
from datetime import date
from typing import Annotated, Any, Literal

from pydantic import BeforeValidator, Field, field_validator, model_validator

from hive.enterprise.decimal_values import decimal_value
from hive.enterprise.records import Contract


def decimal_text(value):
    if decimal_value(value) < 0:
        raise ValueError('金额不能为负。')
    return value


Money = Annotated[str, BeforeValidator(decimal_text)]
ID = Annotated[str, Field(min_length=1, max_length=160)]


class NewSource(Contract):
    anchor_id: ID
    version: int = Field(strict=True, ge=1)
    reason: str = Field(min_length=1, max_length=10000)
    idempotency_key: ID
    extra_values: dict[str, Any] = Field(default_factory=dict)

    @field_validator('reason')
    @classmethod
    def nonempty(cls, value):
        if not value.strip(): raise ValueError('须填写实际依据。')
        return value.strip()


class ApplySource(Contract):
    version: int = Field(strict=True, ge=1)
    material_id: ID
    idempotency_key: ID


class BuyerCreate(NewSource):
    legal_name: str = Field(min_length=1, max_length=500)
    legal_identity: str = Field(min_length=1, max_length=200)
    identity_scheme: str = Field(min_length=1, max_length=100)
    jurisdiction: str = Field(min_length=1, max_length=100)


class SupplierProfileCreate(NewSource):
    buyer_id: ID
    supplier_id: ID
    legal_name: str = Field(min_length=1, max_length=500)
    legal_identity: str = Field(min_length=1, max_length=200)
    identity_scheme: str = Field(min_length=1, max_length=100)


class AccountSecret(Contract):
    buyer_id: ID
    supplier_profile_id: ID
    account_holder: str = Field(min_length=1, max_length=500, repr=False)
    account_number: str = Field(min_length=3, max_length=200, repr=False)
    bank_name: str = Field(min_length=1, max_length=300, repr=False)
    currency: str = Field(pattern=r'^[A-Z]{3}$')
    idempotency_key: ID

    @field_validator('account_holder','account_number','bank_name')
    @classmethod
    def actual_value(cls,value):
        value=value.strip()
        if not value:raise ValueError('账户资料不能是空白。')
        return value


class AccountCreate(NewSource):
    buyer_id: ID
    supplier_profile_id: ID
    secret_ref: ID
    checker_user_id: ID
    previous_account_id: ID | None = None


class Installment(Contract):
    key: ID
    amount: Money
    due_date: str
    basis_type: Literal['fixed_date', 'invoice_date', 'receipt_date']
    basis_date: str
    basis_reason: str = Field(min_length=1, max_length=2000)

    @field_validator('due_date', 'basis_date')
    @classmethod
    def actual_date(cls, value):
        if date.fromisoformat(value).isoformat() != value: raise ValueError('日期须为YYYY-MM-DD。')
        return value


class ScheduleCreate(NewSource):
    payable_id: ID
    expected_epoch: int = Field(strict=True, ge=0)
    previous_schedule_id: ID | None = None
    installments: list[Installment] = Field(min_length=1, max_length=100)

    @model_validator(mode='after')
    def unique(self):
        if len({i.key for i in self.installments}) != len(self.installments): raise ValueError('分期key不能重复。')
        return self


class RequestLine(Contract):
    payable_id: ID
    amount: Money
    schedule_id: ID | None = None
    installment_key: ID | None = None


class PaymentRequestCreate(NewSource):
    account_id: ID
    lines: list[RequestLine] = Field(min_length=1, max_length=100)

    @model_validator(mode='after')
    def unique(self):
        if len({i.payable_id for i in self.lines}) != len(self.lines): raise ValueError('申请内同一应付不能重复。')
        return self


class ManualPaymentCreate(NewSource):
    account_id: ID
    amount: Money
    paid_date: str
    source_system: str = Field(min_length=1, max_length=100)
    source_reference: ID
    request_id: ID | None = None
    linked_event_id: ID | None = None
    advance_id: ID | None = None
    distinct_payment_reason: str = Field(default='', max_length=3000)

    @field_validator('paid_date')
    @classmethod
    def actual_date(cls, value):
        if date.fromisoformat(value).isoformat() != value: raise ValueError('日期须为YYYY-MM-DD。')
        return value


class SettlementLine(Contract):
    key: ID
    payable_id: ID
    amount: Money
    request_id: ID | None = None
    schedule_id: ID | None = None
    installment_key: ID | None = None


class SettlementCreate(NewSource):
    payment_event_id: ID
    lines: list[SettlementLine] = Field(min_length=1, max_length=100)

    @model_validator(mode='after')
    def unique(self):
        if len({i.key for i in self.lines}) != len(self.lines): raise ValueError('结算行key不能重复。')
        return self


class CorrectionCreate(NewSource):
    correction_type: Literal['settlement_reverse', 'reservation_release', 'payment_identity_merge', 'refund']
    target_ids: list[ID] = Field(min_length=1, max_length=100)
    canonical_event_id: ID | None = None
    reverse_settlement_ids: list[ID] = Field(default_factory=list, max_length=100)
    amount: Money | None = None
    source_system: str | None = Field(default=None, max_length=100)
    source_reference: ID | None = None


class ExecutionObserve(NewSource):
    request_id: ID | None = None
    advance_id: ID | None = None
    state: Literal['outcome_unknown', 'not_executed']
    # This endpoint is an approved manual incident observation; it cannot set
    # succeeded/cleared/posted or fabricate a provider observation.
    @model_validator(mode='after')
    def one_purpose(self):
        if bool(self.request_id)==bool(self.advance_id):raise ValueError('须明确一项实际付款申请或预付款义务。')
        return self


class AdvanceCreate(NewSource):
    purchase_id: ID
    allocation_id: ID | None = None
    buyer_id: ID
    supplier_profile_id: ID
    account_id: ID
    amount: Money
    currency: str = Field(pattern=r'^[A-Z]{3}$')
    due_date: str
    order_kind: Literal['allocated', 'legacy']
    issue_id: ID
    terms_evidence: str = Field(min_length=1, max_length=5000)

    @field_validator('due_date')
    @classmethod
    def actual_date(cls,value):
        if date.fromisoformat(value).isoformat()!=value:raise ValueError('日期须为YYYY-MM-DD。')
        return value


class AdvanceTransferCreate(NewSource):
    advance_id: ID
    payment_event_id: ID | None = None
    payable_id: ID
    amount: Money


class CaseAction(Contract):
    version: int = Field(strict=True, ge=1)
    action: Literal['assign', 'close', 'reopen']
    responsible_user_id: ID | None = None
    comment: str = Field(min_length=1, max_length=5000)
    idempotency_key: ID
