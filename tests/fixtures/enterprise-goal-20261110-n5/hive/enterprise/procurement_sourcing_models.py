"""Public commands for approved procurement sourcing and local order records."""
from datetime import date

from pydantic import Field, field_validator, model_validator

from hive.enterprise.records import Contract


class CompareQuotes(Contract):
    purchase_id: str = Field(min_length=1, max_length=100)
    quote_ids: list[str] = Field(min_length=1, max_length=100)

    @field_validator("quote_ids")
    @classmethod
    def distinct_quotes(cls, value):
        if len(set(value)) != len(value) or any(not isinstance(v, str) or not v.strip() or len(v) > 100 for v in value):
            raise ValueError("报价ID须为不重复的有效记录ID。")
        return value


class CreateOrder(CompareQuotes):
    version: int = Field(ge=1)
    selected_quote_id: str = Field(min_length=1, max_length=100)
    selection_reason: str = Field(min_length=1, max_length=10000)
    single_source_reason: str = Field(default="", max_length=10000)
    previous_issue_id: str | None = Field(default=None, min_length=1, max_length=100)
    idempotency_key: str = Field(min_length=1, max_length=160)

    @field_validator("selection_reason", "single_source_reason")
    @classmethod
    def clean_reason(cls, value):
        return value.strip()

    @model_validator(mode="after")
    def selected_candidate(self):
        if not self.selection_reason or self.selected_quote_id not in self.quote_ids:
            raise ValueError("须在比较报价中选择一项并填写明确选择依据。")
        return self


class IssueOrder(Contract):
    version: int = Field(ge=1)
    purchase_version: int = Field(ge=1)
    order_number: str = Field(min_length=1, max_length=200)
    issue_date: str
    material_id: str = Field(min_length=1, max_length=100)
    idempotency_key: str = Field(min_length=1, max_length=160)

    @field_validator("issue_date")
    @classmethod
    def actual_date(cls, value):
        if date.fromisoformat(value).isoformat() != value:
            raise ValueError("发行日期须使用YYYY-MM-DD格式。")
        return value

    @field_validator("order_number")
    @classmethod
    def meaningful_number(cls, value):
        if not value.strip():
            raise ValueError("采购订单编号不能为空。")
        return value.strip()


class MapExternalOrder(Contract):
    version: int = Field(ge=1)
    purchase_version: int = Field(ge=1)
    source_system: str = Field(min_length=1, max_length=200)
    external_order_number: str = Field(min_length=1, max_length=300)
    material_id: str = Field(min_length=1, max_length=100)
    evidence: str = Field(min_length=1, max_length=10000)
    idempotency_key: str = Field(min_length=1, max_length=160)

    @field_validator("source_system", "external_order_number", "evidence")
    @classmethod
    def meaningful(cls, value):
        if not value.strip():
            raise ValueError("外部订单来源、编号和核对说明不能为空。")
        return value.strip()
