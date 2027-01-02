"""Transport-neutral commands; identities and evidence provenance are server owned."""

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, StrictInt, model_validator


class Contract(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False, str_strip_whitespace=True)


class Target(Contract):
    url: str = Field(min_length=1, max_length=4096)
    path_prefix: str | None = Field(default=None, max_length=2048)
    include_subdomains: bool = False


class Rules(Contract):
    requests_per_second: float = Field(default=1, ge=0.05, le=5)
    timeout_seconds: float = Field(default=10, ge=0.1, le=60)
    max_response_bytes: StrictInt = Field(default=65536, ge=1024, le=1048576)


class ProjectCreate(Contract):
    name: str = Field(min_length=1, max_length=200)
    description: str = Field(default="", max_length=10000)
    grant_id: str = Field(min_length=1, max_length=200)
    provider_id: str | None = None
    assignment_id: str | None = None
    targets: list[Target] = Field(default_factory=list, max_length=200)
    allowed_checks: list[str] = Field(default_factory=lambda: ["http.configuration"], max_length=100)
    status: Literal["active", "archived"] = "active"
    environment: Literal["authorized_http", "lab", "source"] = "authorized_http"
    source_ids: list[str] = Field(default_factory=list, max_length=100)
    rules: Rules = Field(default_factory=Rules)

    @model_validator(mode="before")
    @classmethod
    def environment_checks(cls, value):
        if isinstance(value, dict) and "allowed_checks" not in value:
            default = {"lab": "lab.http_fixture", "source": "source.static_candidates"}.get(
                value.get("environment")
            )
            if default:
                value = {**value, "allowed_checks": [default]}
        return value


class ProjectPatch(Contract):
    version: StrictInt = Field(ge=1)
    name: str | None = Field(default=None, min_length=1, max_length=200)
    description: str | None = Field(default=None, max_length=10000)
    grant_id: str | None = None
    provider_id: str | None = None
    assignment_id: str | None = None
    targets: list[Target] | None = None
    allowed_checks: list[str] | None = None
    status: Literal["active", "archived"] | None = None
    environment: Literal["authorized_http", "lab", "source"] | None = None
    source_ids: list[str] | None = None
    rules: Rules | None = None


class AssetCreate(Contract):
    asset_type: Literal["url", "source", "lab", "traffic"] = "url"
    url: str | None = None
    source_id: str | None = None
    traffic_id: str | None = None
    label: str = Field(default="", max_length=200)


class RunCreate(Contract):
    assets: list[str] = Field(default_factory=list, max_length=5000)
    checks: list[str] = Field(default_factory=list, max_length=100)
    goal: str = Field(default="执行已授权的只读安全检查并保留证据。", max_length=30000)
    execution: Literal["deterministic", "hive", "hybrid"] = "deterministic"


class RunControl(Contract):
    version: StrictInt = Field(ge=1)


class EvidenceCreate(Contract):
    # Evidence is byte-significant: model-wide trimming must never alter an original.
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False, str_strip_whitespace=False)
    run_id: str | None = None
    asset_id: str | None = None
    check_id: str | None = None
    evidence_type: str = Field(default="observation", min_length=1, max_length=100)
    content: str = Field(max_length=16000000)
    media_type: str = Field(default="text/plain", max_length=120)
    metadata: dict[str, Any] = Field(default_factory=dict)


class FindingCreate(Contract):
    title: str = Field(min_length=1, max_length=300)
    description: str = Field(default="", max_length=20000)
    run_id: str | None = None
    asset_id: str | None = None
    evidence_ids: list[str] = Field(default_factory=list, max_length=200)
    classification: Literal["observation", "candidate"] = "observation"
    severity: Literal["info", "low", "medium", "high", "critical"] = "info"


class FindingPatch(Contract):
    version: StrictInt = Field(ge=1)
    title: str | None = Field(default=None, min_length=1, max_length=300)
    description: str | None = Field(default=None, max_length=20000)
    evidence_ids: list[str] | None = None
    status: Literal["open", "risk_accepted", "fixed", "false_positive"] | None = None
    severity: Literal["info", "low", "medium", "high", "critical"] | None = None
    reason: str | None = Field(default=None, min_length=1, max_length=3000)


class TrafficImport(Contract):
    har: dict[str, Any]
    run_id: str | None = None


class ReportCreate(Contract):
    title: str = Field(default="安全测试报告", min_length=1, max_length=200)
    run_id: str | None = None
