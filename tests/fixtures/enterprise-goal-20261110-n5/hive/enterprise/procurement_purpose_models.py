"""Explicit whole-line purpose correction commands; amounts never imply a reversal fraction."""
from typing import Annotated, Literal

from pydantic import BeforeValidator, Field, model_validator

from hive.enterprise.decimal_values import decimal_value
from hive.enterprise.procurement_payment_models import ID, NewSource
from hive.enterprise.records import Contract


def positive_money(value):
    if decimal_value(value) <= 0:
        raise ValueError('重新匹配金额须为明确正数。')
    return value


PositiveMoney = Annotated[str, BeforeValidator(positive_money)]


class PurposeRematch(Contract):
    key: ID
    payable_id: ID
    amount: PositiveMoney
    schedule_id: ID | None = None
    installment_key: ID | None = None

    @model_validator(mode='after')
    def schedule_pair(self):
        if bool(self.schedule_id) != bool(self.installment_key):
            raise ValueError('重新匹配须同时明确当前批准分期和稳定分期标识。')
        return self


class PurposeCorrectionTarget(Contract):
    operation: Literal['request_settlement_reverse', 'paid_advance_transfer_inverse',
                       'unpaid_advance_transfer_inverse']
    settlement_line_id: ID | None = None
    advance_transfer_id: ID | None = None
    reservation_release_ids: list[ID] = Field(default_factory=list, max_length=100)
    rematches: list[PurposeRematch] = Field(default_factory=list, max_length=100)

    @model_validator(mode='after')
    def actual_consumption(self):
        if len(set(self.reservation_release_ids)) != len(self.reservation_release_ids):
            raise ValueError('原匹配释放标识不能重复。')
        if len({r.key for r in self.rematches}) != len(self.rematches):
            raise ValueError('重新匹配行 key 不能重复。')
        if self.operation == 'request_settlement_reverse':
            if not self.settlement_line_id or self.advance_transfer_id:
                raise ValueError('申请结算反转须明确原完整结算行及其实际匹配释放，不能混入预付核转。')
        elif self.operation == 'paid_advance_transfer_inverse':
            if not self.settlement_line_id or not self.advance_transfer_id or self.reservation_release_ids:
                raise ValueError('已付预付逆核转须明确原核转和完整结算行。')
        elif not self.advance_transfer_id or self.settlement_line_id or self.reservation_release_ids or self.rematches:
            raise ValueError('未付预付逆核转仅能明确原转换核转，不能声明结算、匹配释放或重匹配。')
        return self


class PurposeCorrectionPreview(NewSource):
    targets: list[PurposeCorrectionTarget] = Field(min_length=1, max_length=100)

    @model_validator(mode='after')
    def unique_consumption(self):
        lines = [t.settlement_line_id for t in self.targets if t.settlement_line_id]
        transfers = [t.advance_transfer_id for t in self.targets if t.advance_transfer_id]
        releases = [r for t in self.targets for r in t.reservation_release_ids]
        if any(len(values) != len(set(values)) for values in (lines, transfers, releases)):
            raise ValueError('同一原结算、核转或匹配释放不能在一批重复更正。')
        return self


class PurposeCorrectionCreate(PurposeCorrectionPreview):
    expected_state_digest: ID
