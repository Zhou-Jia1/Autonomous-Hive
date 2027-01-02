"""Strict commands for immutable origin-preserving procurement allocations."""
from pydantic import Field, field_validator, model_validator

from hive.enterprise.records import Contract
from hive.enterprise.decimal_values import decimal_value


class OriginInput(Contract):
    purchase_id: str = Field(min_length=1, max_length=100)
    version: int = Field(ge=1, strict=True)
    expected_epoch: int = Field(ge=0, strict=True)
    retained_amount: str = Field(min_length=1, max_length=80)
    retained_reason: str = Field(default="", max_length=10000)
    adopt_issue_id: str | None = Field(default=None, min_length=1, max_length=100)

    @field_validator("retained_amount")
    @classmethod
    def money(cls, value):
        if decimal_value(value) < 0:
            raise ValueError("保留金额不能为负。")
        return value


class LotInput(Contract):
    key: str = Field(pattern=r"^[a-zA-Z0-9_-]{1,80}$")
    title: str = Field(min_length=1, max_length=200)


class AllocationInput(Contract):
    key: str = Field(pattern=r"^[a-zA-Z0-9_-]{1,80}$")
    purchase_id: str = Field(min_length=1, max_length=100)
    lot_key: str = Field(min_length=1, max_length=80)
    quantity: str = Field(min_length=1, max_length=80)
    amount_cap: str = Field(min_length=1, max_length=80)
    item_label: str = Field(min_length=1, max_length=2000)

    @field_validator("quantity", "amount_cap")
    @classmethod
    def nonnegative(cls, value, info):
        amount = decimal_value(value)
        if amount < 0 or (info.field_name == "quantity" and amount == 0):
            raise ValueError("分配数量须为正数，金额上限须非负。")
        return value


class ReleaseInput(Contract):
    allocation_id: str = Field(min_length=1, max_length=100)
    quantity: str = Field(min_length=1, max_length=80)
    amount: str = Field(min_length=1, max_length=80)
    close_order_id: str | None = Field(default=None, min_length=1, max_length=100)

    @field_validator("quantity", "amount")
    @classmethod
    def nonnegative(cls, value):
        if decimal_value(value) < 0:
            raise ValueError("释放数量和金额须非负。")
        return value

    @model_validator(mode="after")
    def changed(self):
        if decimal_value(self.quantity) == decimal_value(self.amount) == 0:
            raise ValueError("释放数量和金额不能同时为零。")
        return self


class CreatePlan(Contract):
    version: int = Field(ge=1, strict=True)
    origins: list[OriginInput] = Field(min_length=1, max_length=100)
    lots: list[LotInput] = Field(default_factory=list, max_length=100)
    lines: list[AllocationInput] = Field(default_factory=list, max_length=200)
    releases: list[ReleaseInput] = Field(default_factory=list, max_length=200)
    reason: str = Field(min_length=1, max_length=10000)
    idempotency_key: str = Field(min_length=1, max_length=160)

    @model_validator(mode="after")
    def consistent(self):
        ids = [origin.purchase_id for origin in self.origins]
        lot_keys = [lot.key for lot in self.lots]
        line_keys = [line.key for line in self.lines]
        releases = [line.allocation_id for line in self.releases]
        if (len(set(ids)) != len(ids) or len(set(lot_keys)) != len(lot_keys)
                or len(set(line_keys)) != len(line_keys) or len(set(releases)) != len(releases)):
            raise ValueError("原需求、批次、分配行和释放项须不重复。")
        if any(line.purchase_id not in ids or line.lot_key not in lot_keys for line in self.lines):
            raise ValueError("每条分配须明确关联本方案原需求和执行批次。")
        if any(lot not in {line.lot_key for line in self.lines} for lot in lot_keys):
            raise ValueError("执行批次至少需要一条真实需求份额。")
        if not self.reason.strip():
            raise ValueError("请填写非空分配/释放依据。")
        self.reason = self.reason.strip()
        return self


class ApplyPlan(Contract):
    version: int = Field(ge=1, strict=True)
    origin_versions: dict[str, int]
    material_id: str | None = Field(default=None, min_length=1, max_length=100)
    idempotency_key: str = Field(min_length=1, max_length=160)

    @field_validator("origin_versions", mode="before")
    @classmethod
    def versions(cls, value):
        if not isinstance(value, dict) or not value or any(not isinstance(key, str) or not key or type(version) is not int or version < 1 for key, version in value.items()):
            raise ValueError("须明确全部原需求当前版本。")
        return value
