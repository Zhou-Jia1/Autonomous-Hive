"""Defensive offline checks over encrypted samples; no network or execution adapter.

Receipts prove only deterministic properties of supplied samples. In particular,
matching HTTP responses are candidates, and JWT decoding is never authentication.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import re
from collections import defaultdict
from typing import Any, Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StrictBool,
    StrictInt,
    ValidationError,
    field_validator,
    model_validator,
)

from hive.store import AccessError, ConflictError, NotFoundError

from .credentials import CredentialService
from .repository import ASSETS, EVIDENCE, TRAFFIC, rows, stable

RESULTS = "security_verification_results"
MAX_SAMPLE_BYTES = 1048576
ORIGIN = "deterministic_offline_verification"
PROOF_SCOPE = "offline_supplied_sample_only"


class Sample(BaseModel):
    # Errors can reach HTTP handlers; a rejected token/secret must never be echoed.
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False, strict=True, hide_input_in_errors=True)


class AccessObservation(Sample):
    identity: str = Field(min_length=1, max_length=200)
    endpoint: str = Field(min_length=1, max_length=4096)
    method: str = Field(default="GET", pattern=r"^[A-Z]{1,20}$")
    status: StrictInt = Field(ge=100, le=599)
    response_sha256: str | None = Field(default=None, pattern=r"^[a-f0-9]{64}$")
    expected_access: Literal["allow", "deny"] | None = None


class AccessSample(Sample):
    observations: list[AccessObservation] = Field(default_factory=list, max_length=1000)


class JWTSample(Sample):
    token: str | None = Field(default=None, max_length=32768, repr=False)
    allowed_algorithms: list[str] = Field(default_factory=list, max_length=50)
    require_expiration: StrictBool | None = None
    require_issuer: StrictBool | None = None
    require_audience: StrictBool | None = None


class CORSExchange(Sample):
    origin: str = Field(min_length=1, max_length=2048)
    credentials: StrictBool = False
    status: StrictInt = Field(ge=100, le=599)
    response_headers: dict[str, str] = Field(default_factory=dict, max_length=100)
    preflight: StrictBool = False
    requested_method: str = Field(default="GET", pattern=r"^[A-Z]{1,20}$")
    requested_headers: list[str] = Field(default_factory=list, max_length=100)

    @field_validator("origin")
    @classmethod
    def captured_origin(cls, value):
        if value != "null" and not re.fullmatch(
            r"https?://(?:\[[a-fA-F0-9:]+\]|[A-Za-z0-9.-]+)(?::[0-9]{1,5})?", value
        ):
            raise ValueError("样本须包含单个序列化Origin。")
        return value


class CORSSample(Sample):
    trusted_origins: list[str] = Field(default_factory=list, max_length=200)
    exchanges: list[CORSExchange] = Field(default_factory=list, max_length=500)


class GraphQLSample(Sample):
    schema_text: str | None = Field(default=None, alias="schema", max_length=500000)
    introspection_response: dict[str, Any] | None = None
    unauthenticated: StrictBool | None = None


class UploadPolicy(Sample):
    allowed_extensions: list[str] = Field(default_factory=list, max_length=100)
    allowed_media_types: list[str] = Field(default_factory=list, max_length=100)
    max_bytes: StrictInt | None = Field(default=None, ge=1, le=1073741824)
    serve_as_attachment: StrictBool | None = None
    execution_disabled: StrictBool | None = None


class UploadSample(Sample):
    filename: str | None = Field(default=None, max_length=255)
    declared_media_type: str | None = Field(default=None, max_length=200)
    detected_media_type: str | None = Field(default=None, max_length=200)
    size_bytes: StrictInt | None = Field(default=None, ge=0, le=1073741824)
    policy: UploadPolicy | None = None


class PaymentSample(Sample):
    self_owned: Literal[True]
    payload: str | None = Field(default=None, max_length=500000, repr=False)
    secret: str | None = Field(default=None, min_length=16, max_length=4096, repr=False)
    credential_id: str | None = Field(default=None, min_length=1, max_length=200)
    signature: str | None = Field(default=None, pattern=r"^[a-fA-F0-9]{64}$", repr=False)
    timestamp: StrictInt | None = Field(default=None, ge=0, le=253402300799)
    observed_at: StrictInt | None = Field(default=None, ge=0, le=253402300799)
    nonce: str | None = Field(
        default=None, min_length=1, max_length=200, pattern=r"^[A-Za-z0-9_-]+$", repr=False
    )
    key_id: str = Field(default="local", min_length=1, max_length=200)
    tolerance_seconds: StrictInt = Field(default=300, ge=1, le=900)
    amount_minor: StrictInt | None = Field(default=None, ge=0, le=9007199254740991)
    expected_amount_minor: StrictInt | None = Field(default=None, ge=0, le=9007199254740991)
    currency: str | None = Field(default=None, pattern=r"^[A-Z]{3}$")
    expected_currency: str | None = Field(default=None, pattern=r"^[A-Z]{3}$")

    @model_validator(mode="before")
    @classmethod
    def explicit_self_owned(cls, value):
        if not isinstance(value, dict) or value.get("self_owned") is not True:
            raise ValueError("支付离线验证仅接受明确声明的自有样本。")
        return value

    @model_validator(mode="after")
    def single_signing_key(self):
        if self.secret is not None and self.credential_id is not None:
            raise ValueError("支付样本只能选择明文密钥或凭据引用。")
        return self


class VerificationRequest(Sample):
    check_id: str = Field(min_length=1, max_length=100)
    evidence_id: str | None = Field(default=None, min_length=1, max_length=200)
    sample: dict[str, Any] | None = None

    @model_validator(mode="after")
    def single_input(self):
        if (self.evidence_id is None) == (self.sample is None):
            raise ValueError("请选择一个证据引用或结构化样本。")
        return self


SCHEMAS = {
    "access.comparison": (AccessSample, "身份响应对比", "相同响应或策略差异仅是候选，不能证明真实越权。"),
    "jwt.configuration": (JWTSample, "JWT结构与配置", "仅解码结构，不验证令牌真实性，不破解或伪造签名。"),
    "cors.matrix": (CORSSample, "CORS已录矩阵", "仅计算所录响应的浏览器CORS规则，不发出探测。"),
    "graphql.exposure": (
        GraphQLSample,
        "GraphQL已录暴露",
        "提供的模式不证明在线暴露；内省响应仅是复核候选。",
    ),
    "upload.policy": (
        UploadSample,
        "上传元数据策略",
        "只验证所提供元数据与声明策略的一致性，不执行内容或证明运行时隔离。",
    ),
    "payment.hmac": (
        PaymentSample,
        "自有支付样本HMAC",
        "仅适用自有本地样本；时间比较采用提供的observed_at，重放范围为当前项目；不产生交易、修改订单或证明实际支付处理行为。",
    ),
}


def _check(code, outcome):
    return {"code": code, "outcome": outcome if outcome in {"pass", "fail", "unknown"} else "unknown"}


def _outcome(value):
    return "unknown" if value is None else "pass" if value else "fail"


def _json(value):
    try:
        return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
    except (ValueError, TypeError, RecursionError):
        raise ValueError("离线验证样本必须是有限的JSON对象。") from None


def _unique_object(pairs):
    result = {}
    for name, value in pairs:
        if name in result:
            raise ValueError("重复JSON属性。")
        result[name] = value
    return result


def _load_json(content):
    def reject_nonfinite(value):
        raise ValueError("JSON不接受非有限数字。")

    return json.loads(content, object_pairs_hook=_unique_object, parse_constant=reject_nonfinite)


def _source_format(sample):
    return (
        "recorded_http_exchange"
        if (
            isinstance(sample, dict)
            and isinstance(sample.get("request"), dict)
            and isinstance(sample.get("response"), dict)
        )
        else "structured_sample"
    )


def _captured_headers(value):
    """Only unambiguous captured headers may feed deterministic adapters."""
    if isinstance(value, dict):
        pairs = list(value.items())
    elif isinstance(value, list) and len(value) <= 100:
        if any(not isinstance(item, dict) or set(item) != {"name", "value"} for item in value):
            return None
        pairs = [(item["name"], item["value"]) for item in value]
    else:
        return None
    if len(pairs) > 100:
        return None
    result = {}
    for name, content in pairs:
        if (
            not isinstance(name, str)
            or not isinstance(content, str)
            or not re.fullmatch(r"[!#$%&'*+.^_`|~0-9A-Za-z-]+", name)
            or "\r" in content
            or "\n" in content
            or name.lower() in result
        ):
            return None
        result[name.lower()] = content
    return result


def _captured_sample(check_id, exchange):
    request, response = exchange["request"], exchange["response"]
    request_headers = _captured_headers(request.get("headers"))
    checks = [_check("recorded_http_exchange", "pass")]
    if check_id == "jwt.configuration":
        authorization = (request_headers or {}).get("authorization", "")
        match = re.fullmatch(r"(?i:Bearer)\s+(\S+)", authorization)
        if match is None:
            return None, checks + [_check("recorded_authorization_bearer", "unknown")]
        return {"token": match.group(1)}, checks
    if check_id == "cors.matrix":
        response_headers = _captured_headers(response.get("headers"))
        # HAR does not normally record either Fetch credentials mode or the
        # application's trusted-origin policy. Never infer them from cookies,
        # ACAO, the capture URL, or the absence of an Authorization header.
        has_credentials = type(request.get("credentials")) is bool
        has_policy = isinstance(exchange.get("trusted_origins"), list)
        if not has_credentials:
            checks.append(_check("recorded_browser_credentials", "unknown"))
        if not has_policy:
            checks.append(_check("recorded_trusted_origin_policy", "unknown"))
        if not has_credentials or not has_policy or request_headers is None or response_headers is None:
            return None, checks
        origin = request_headers.get("origin")
        method = request.get("method")
        if origin is None or method == "OPTIONS" or not isinstance(method, str):
            # An OPTIONS capture needs its own complete preflight semantics.
            return None, checks + [_check("complete_recorded_cors_context", "unknown")]
        return {
            "trusted_origins": exchange["trusted_origins"],
            "exchanges": [
                {
                    "origin": origin,
                    "credentials": request["credentials"],
                    "status": response.get("status"),
                    "response_headers": response_headers,
                    "requested_method": method,
                }
            ],
        }, checks
    return None, checks + [_check("prepared_verification_sample_required", "unknown")]


def _access(sample):
    groups = defaultdict(list)
    for observation in sample.observations:
        groups[(observation.endpoint, observation.method)].append(observation)
    comparable = [group for group in groups.values() if len({item.identity for item in group}) >= 2]
    if not comparable:
        return "unknown", [_check("multi_identity_samples", "unknown")]
    matched, unexpected = False, False
    for group in comparable:
        successful = [item for item in group if 200 <= item.status < 300]
        unexpected = unexpected or any(item.expected_access == "deny" for item in successful)
        hashes = defaultdict(set)
        for item in successful:
            if item.response_sha256:
                hashes[item.response_sha256].add(item.identity)
        matched = matched or any(len(identities) > 1 for identities in hashes.values())
    return ("candidate" if matched or unexpected else "unknown"), [
        _check("multi_identity_samples", "pass"),
        _check("cross_identity_response_match", "fail" if matched else "unknown"),
        _check("declared_access_expectation", "fail" if unexpected else "unknown"),
    ]


def _jwt(sample):
    checks, risky = [], False
    algorithms = sample.allowed_algorithms
    if algorithms:
        unsafe = any(algorithm.lower() in {"none", "*"} for algorithm in algorithms)
        mixed = any(algorithm.startswith("HS") for algorithm in algorithms) and any(
            algorithm.startswith(("RS", "PS", "ES")) for algorithm in algorithms
        )
        checks.append(_check("algorithm_configuration", "fail" if unsafe or mixed else "pass"))
        risky = unsafe or mixed
    if not sample.token:
        return ("candidate" if risky else "unknown"), checks + [_check("token_structure", "unknown")]
    try:
        parts = sample.token.split(".")
        if len(parts) != 3 or any(not re.fullmatch(r"[A-Za-z0-9_-]*", part) for part in parts):
            raise TypeError()
        header, claims = [
            _load_json(base64.b64decode(part + "=" * (-len(part) % 4), altchars=b"-_", validate=True))
            for part in parts[:2]
        ]
        if (
            not isinstance(header, dict)
            or not isinstance(claims, dict)
            or not isinstance(header.get("alg"), str)
        ):
            raise TypeError()
    except (ValueError, TypeError, UnicodeError, RecursionError):
        return ("candidate" if risky else "unknown"), checks + [_check("token_structure", "unknown")]
    checks.append(_check("token_structure", "pass"))
    unsafe = header["alg"].lower() == "none" or not parts[2]
    checks.append(_check("signed_algorithm_structure", "fail" if unsafe else "pass"))
    risky = risky or unsafe
    if algorithms:
        allowed = header["alg"] in algorithms
        checks.append(_check("declared_algorithm_match", _outcome(allowed)))
        risky = risky or not allowed
    for option, claim, code in [
        (sample.require_expiration, "exp", "expiration_claim"),
        (sample.require_issuer, "iss", "issuer_claim"),
        (sample.require_audience, "aud", "audience_claim"),
    ]:
        if option is True:
            present = claim in claims and claims[claim] is not None
            if claim == "exp":
                present = type(claims.get(claim)) is int
            checks.append(_check(code, _outcome(present)))
            risky = risky or not present
    checks.append(_check("signature_authenticity", "unknown"))
    return ("candidate" if risky else "unknown"), checks


def _cors(sample):
    missing_context = []
    if "trusted_origins" not in sample.model_fields_set:
        missing_context.append(_check("recorded_trusted_origin_policy", "unknown"))
    if any("credentials" not in exchange.model_fields_set for exchange in sample.exchanges):
        missing_context.append(_check("recorded_browser_credentials", "unknown"))
    if missing_context:
        return "unknown", missing_context
    checks, untrusted, risky, uncertain = [], 0, False, False
    for index, exchange in enumerate(sample.exchanges):
        # Omitted capture data is not proof that the actual response omitted CORS
        # headers. An explicitly provided empty map records their absence.
        if "response_headers" not in exchange.model_fields_set:
            uncertain = True
        headers = {}
        for name, value in exchange.response_headers.items():
            lowered = name.lower()
            if lowered in headers or "\r" in value or "\n" in value:
                uncertain = True
            headers[lowered] = value
        # HTTP field values trim only optional SP/HTAB whitespace. Origin and
        # ACAC remain case-sensitive, and malformed/duplicate captures stay unknown.
        origin = headers.get("access-control-allow-origin", "").strip(" \t")
        credential_allowed = headers.get("access-control-allow-credentials", "").strip(" \t") == "true"
        invalid_combination = origin == "*" and credential_allowed and exchange.credentials
        if invalid_combination:
            risky = True
            checks.append(_check("wildcard_credentials_configuration", "fail"))
        grants = origin == exchange.origin or (origin == "*" and not exchange.credentials)
        if exchange.credentials:
            grants = grants and origin != "*" and credential_allowed
        if exchange.preflight:
            methods = {
                method.strip() for method in headers.get("access-control-allow-methods", "").split(",")
            }
            grants = (
                grants
                and 200 <= exchange.status < 300
                and (
                    exchange.requested_method in {"GET", "HEAD", "POST"}
                    or exchange.requested_method in methods
                    or ("*" in methods and not exchange.credentials)
                )
            )
            allowed_headers = {
                value.strip().lower() for value in headers.get("access-control-allow-headers", "").split(",")
            }
            grants = grants and all(
                name.lower() in allowed_headers
                or ("*" in allowed_headers and not exchange.credentials and name.lower() != "authorization")
                for name in exchange.requested_headers
            )
        if exchange.origin not in sample.trusted_origins:
            untrusted += 1
            risky = risky or grants
            checks.append(_check(f"captured_origin_policy_{index + 1}", "fail" if grants else "pass"))
    if uncertain:
        return "unknown", checks + [_check("unambiguous_captured_headers", "unknown")]
    return ("candidate" if risky else "verified_control" if untrusted else "unknown"), checks or [
        _check("captured_untrusted_origin_samples", "unknown")
    ]


def _graphql(sample):
    response = sample.introspection_response
    if isinstance(response, dict) and isinstance(response.get("data"), dict):
        response = response["data"]
    exposed = (
        isinstance(response, dict)
        and isinstance(response.get("__schema"), dict)
        and isinstance(response["__schema"].get("types"), list)
        and bool(response["__schema"]["types"])
    )
    return ("candidate" if exposed and sample.unauthenticated is True else "unknown"), [
        _check("provided_schema", "pass" if sample.schema_text else "unknown"),
        _check(
            "recorded_anonymous_introspection",
            "fail" if exposed and sample.unauthenticated is True else "unknown",
        ),
    ]


def _upload(sample):
    policy = sample.policy
    if policy is None:
        return "unknown", [_check("upload_policy", "unknown")]
    checks = []
    filename = sample.filename
    if filename is not None:
        safe_name = bool(filename) and all(value not in filename for value in ["/", "\\", "\x00", "\r", "\n"])
        checks.append(_check("filename_is_basename", _outcome(safe_name)))
        extension = "." + filename.rsplit(".", 1)[1].lower() if "." in filename else ""
        checks.append(
            _check(
                "extension_policy",
                _outcome(extension in {value.lower() for value in policy.allowed_extensions})
                if policy.allowed_extensions
                else "unknown",
            )
        )
    else:
        checks.append(_check("extension_policy", "unknown"))
    for field, code in [
        (sample.declared_media_type, "declared_media_policy"),
        (sample.detected_media_type, "detected_media_policy"),
    ]:
        checks.append(
            _check(
                code,
                _outcome(field in policy.allowed_media_types)
                if field is not None and policy.allowed_media_types
                else "unknown",
            )
        )
    checks.append(
        _check(
            "media_type_consistency",
            _outcome(sample.declared_media_type == sample.detected_media_type)
            if sample.declared_media_type and sample.detected_media_type
            else "unknown",
        )
    )
    checks.append(
        _check(
            "size_policy",
            _outcome(sample.size_bytes <= policy.max_bytes)
            if sample.size_bytes is not None and policy.max_bytes is not None
            else "unknown",
        )
    )
    checks.append(_check("declared_attachment_policy", _outcome(policy.serve_as_attachment)))
    checks.append(_check("declared_execution_disabled", _outcome(policy.execution_disabled)))
    outcomes = {check["outcome"] for check in checks}
    return (
        "candidate" if "fail" in outcomes else "unknown" if "unknown" in outcomes else "verified_control"
    ), checks


def _payment(sample, replay_seen):
    if any(
        getattr(sample, field) is None
        for field in ["payload", "secret", "signature", "timestamp", "observed_at", "nonce"]
    ):
        return "unknown", [_check("complete_self_owned_payment_sample", "unknown")], None
    message = f"{sample.timestamp}.{sample.nonce}.{sample.payload}".encode()
    expected = hmac.new(sample.secret.encode(), message, hashlib.sha256).hexdigest()
    signature_matches = hmac.compare_digest(expected, sample.signature.lower())
    # A caller-controlled, unsigned key label must not reset nonce history. The
    # keyed digest binds the journal to the actual HMAC key without retaining it.
    replay_fingerprint = hmac.new(
        sample.secret.encode(), ("offline-payment-nonce-v1\x00" + sample.nonce).encode(), hashlib.sha256
    ).hexdigest()
    checks = [
        _check("hmac_sha256", _outcome(signature_matches)),
        _check(
            "timestamp_window",
            _outcome(abs(sample.observed_at - sample.timestamp) <= sample.tolerance_seconds),
        ),
        _check("nonce_replay", _outcome(replay_fingerprint not in replay_seen)),
    ]
    try:
        payload = _load_json(sample.payload)
        if not isinstance(payload, dict):
            payload = {}
    except (ValueError, TypeError, RecursionError):
        payload = {}
    for field, expected_field, code in [
        ("amount_minor", "expected_amount_minor", "amount_match"),
        ("currency", "expected_currency", "currency_match"),
    ]:
        actual_value, expected_value = getattr(sample, field), getattr(sample, expected_field)
        if actual_value is not None or expected_value is not None:
            checks.append(
                _check(
                    code,
                    _outcome(actual_value == expected_value)
                    if actual_value is not None and expected_value is not None
                    else "unknown",
                )
            )
            signed_value = payload.get(field)
            matches = type(signed_value) is type(actual_value) and signed_value == actual_value
            checks.append(_check("signed_" + code, _outcome(matches) if field in payload else "unknown"))
    outcomes = {check["outcome"] for check in checks}
    return (
        ("candidate" if "fail" in outcomes else "unknown" if "unknown" in outcomes else "verified_control"),
        checks,
        replay_fingerprint,
    )


class VerificationService:
    def __init__(self, service):
        self.service, self.repo, self.store = service, service.repo, service.store

    def catalogue(self, actor, project_id):
        with self.repo.read() as c:
            actor = self.store._read_actor(c, actor)
            self.service.project(actor, project_id, c=c)
            return {
                "mode": "offline",
                "network_requests": 0,
                "request_schema": VerificationRequest.model_json_schema(),
                "checks": [
                    {
                        "id": identifier,
                        "name": name,
                        "sample_schema": schema.model_json_schema(),
                        "limitations": [limitation],
                        "available": True,
                    }
                    for identifier, (schema, name, limitation) in SCHEMAS.items()
                ],
                "unavailable": [
                    "live_probing",
                    "oob_callbacks",
                    "payload_execution",
                    "token_forgery",
                    "real_payment_orders",
                ],
                "payment_signature_format": "HMAC-SHA256(secret, UTF8(timestamp + '.' + nonce + '.' + payload)); hex signature; nonce uses A-Z a-z 0-9 _ -",
            }

    def list_results(self, actor, project_id):
        with self.repo.read() as c:
            actor = self.store._read_actor(c, actor)
            self.service.project(actor, project_id, c=c)
            return rows(self.store, c, actor, RESULTS, project_id)

    def _task_context(self, c, actor, project_id, task, asset_id):
        context = self.service.admit_task(actor, task, tool="security.verification.execute", c=c)
        if context is None or context["project"]["id"] != project_id:
            raise AccessError("离线核验任务不属于当前安全项目。")
        asset = self.service._resource(c, actor, ASSETS, asset_id, project_id)
        if asset["id"] not in context["run"]["assets"]:
            raise AccessError("离线核验资产不在当前运行的已选范围。")
        return context["run"], asset

    def source_admission(self, c, actor, run, asset, evidence):
        """A project-wide sample is never implicitly available to a worker."""
        if (
            evidence.get("project_id") != run["project_id"]
            or asset.get("project_id") != run["project_id"]
            or asset["id"] not in run["assets"]
            or evidence.get("run_id") not in {None, run["id"]}
            or evidence.get("asset_id") not in {None, asset["id"]}
        ):
            raise AccessError("离线核验来源不属于当前运行与已选资产。")
        if evidence.get("run_id") == run["id"]:
            return "current_run"
        if evidence.get("asset_id") == asset["id"] or asset.get("evidence_id") == evidence["id"]:
            return "selected_asset_reference"
        if asset.get("traffic_id"):
            traffic = self.service._resource(c, actor, TRAFFIC, asset["traffic_id"], run["project_id"])
            if traffic.get("evidence_id") == evidence["id"] and traffic.get("run_id") in {None, run["id"]}:
                return "selected_asset_reference"
        raise AccessError("离线核验来源未明确纳入当前运行或已选资产。")

    def prepared_sources(self, actor, task):
        """Expose safe references, never archived samples or signing material."""
        with self.repo.read() as c:
            actor = self.store._read_actor(c, actor)
            context = self.service.admit_task(actor, task, c=c)
            if context is None:
                return []
            run = context["run"]
            assets = [
                row
                for row in rows(self.store, c, actor, ASSETS, run["project_id"])
                if row["id"] in run["assets"]
            ]
            result = []
            for evidence in rows(self.store, c, actor, EVIDENCE, run["project_id"]):
                check_id = evidence.get("metadata", {}).get("check_id")
                check_ids = (
                    [check_id]
                    if check_id in SCHEMAS
                    else (
                        ["jwt.configuration", "cors.matrix"]
                        if evidence.get("evidence_type") == "har_entry"
                        else []
                    )
                )
                if not check_ids or evidence.get("media_type") != "application/json":
                    continue
                admitted = []
                for asset in assets:
                    try:
                        self.source_admission(c, actor, run, asset, evidence)
                    except (AccessError, NotFoundError):
                        continue
                    admitted.append(asset["id"])
                if admitted:
                    for check_id in check_ids:
                        result.append(
                            {
                                "evidence_id": evidence["id"],
                                "asset_ids": admitted,
                                "check_id": check_id,
                                "sha256": evidence["sha256"],
                                "mode": "offline",
                            }
                        )
            return result[-24:]

    def operation_result(self, actor, task, operation_key, arguments):
        """Recovery reads immutable proof without evaluating or reusing a nonce."""
        with self.repo.read() as c:
            actor = self.store._read_actor(c, actor)
            run, asset = self._task_context(
                c, actor, task.get("security_project_id"), task, arguments.get("asset_id")
            )
            evidence = self.service._resource(
                c, actor, EVIDENCE, arguments.get("evidence_id"), run["project_id"]
            )
            admission = self.source_admission(c, actor, run, asset, evidence)
            for receipt in rows(self.store, c, actor, RESULTS, run["project_id"]):
                expected = {
                    "receipt_key": "hive:" + operation_key,
                    "task_id": task["id"],
                    "run_id": run["id"],
                    "generation": run["generation"],
                    "scope_digest": run["scope_digest"],
                    "asset_id": asset["id"],
                    "check_id": arguments.get("check_id"),
                    "evidence_ids": [evidence["id"]],
                    "evidence_sha256": {evidence["id"]: evidence["sha256"]},
                    "source_admission": admission,
                    "origin": ORIGIN,
                    "proof_scope": PROOF_SCOPE,
                    "mode": "offline",
                    "immutable": True,
                    "network_requests": 0,
                }
                if all(receipt.get(name) == value for name, value in expected.items()):
                    return receipt
            return None

    @staticmethod
    def _evaluate(check_id, sample, replay_seen):
        captured_checks = []
        if _source_format(sample) == "recorded_http_exchange":
            sample, captured_checks = _captured_sample(check_id, sample)
            if sample is None:
                return "unknown", captured_checks, None
        schema = SCHEMAS[check_id][0]
        try:
            parsed = schema.model_validate(sample)
        except (ValidationError, ValueError, RecursionError):
            return "unknown", captured_checks + [_check("valid_sample_schema", "unknown")], None
        if check_id == "payment.hmac":
            return _payment(parsed, replay_seen)
        function = {
            "access.comparison": _access,
            "jwt.configuration": _jwt,
            "cors.matrix": _cors,
            "graphql.exposure": _graphql,
            "upload.policy": _upload,
        }[check_id]
        status, checks = function(parsed)
        return status, captured_checks + checks, None

    def _evidence_sample(self, c, actor, project_id, evidence_id, *, run=None, asset=None):
        evidence = self.service._resource(c, actor, EVIDENCE, evidence_id, project_id)
        if run is not None:
            self.source_admission(c, actor, run, asset, evidence)
        raw = self.service.archive.read(actor, evidence["sha256"])
        if len(raw) > MAX_SAMPLE_BYTES:
            return evidence, None
        try:
            sample = _load_json(raw)
            return evidence, sample if isinstance(sample, dict) else None
        except (ValueError, UnicodeError, RecursionError):
            return evidence, None

    def _credential_sample(self, c, actor, project_id, check_id, sample, *, audit=True):
        if check_id != "payment.hmac" or not isinstance(sample, dict) or sample.get("credential_id") is None:
            return sample, {}
        try:
            parsed = PaymentSample.model_validate(sample)
        except (ValidationError, ValueError, RecursionError):
            # Invalid archived samples remain unknown, without attempting to use
            # a malformed or ambiguous reference.
            return sample, {}
        credentials = CredentialService(self.service)
        secret = credentials.resolve(
            c, actor, project_id, parsed.credential_id, purpose="payment.hmac", audit=audit
        )
        record = credentials._record(c, actor, parsed.credential_id, project_id)
        # Only this transient copy reaches the deterministic evaluator. Evidence,
        # command fingerprints and receipts retain the reference and version.
        transient = {**sample, "secret": secret}
        transient.pop("credential_id")
        return transient, {"credential_id": parsed.credential_id, "credential_version": record["version"]}

    def verify(self, actor, project_id, body, key, *, task=None, asset_id=None):
        try:
            request = VerificationRequest.model_validate(
                body.model_dump() if hasattr(body, "model_dump") else body
            )
            if request.check_id not in SCHEMAS:
                raise ValueError()
            if task is not None and (request.sample is not None or not asset_id):
                raise ValueError()
            # The native key adds "hive:" to the bounded tool-operation key.
            # Hashing the task namespace must not make invalid keys admissible.
            if task is not None and (not isinstance(key, str) or not 1 <= len(key) <= 205):
                raise ValueError()
            if request.sample is not None:
                SCHEMAS[request.check_id][0].model_validate(request.sample)
            content = _json(request.sample) if request.sample is not None else None
            if content is not None and len(content.encode("utf-8")) > MAX_SAMPLE_BYTES:
                raise ValueError()
        except (ValidationError, ValueError, TypeError, RecursionError, UnicodeError):
            raise ValueError("离线验证请求或样本结构无效；请选择已注册检查及单个有效样本。") from None
        with self.repo.transaction() as c:
            actor = self.repo.admit(c, actor)
            self.repo.lock(c, actor, "project:" + project_id)
            self.service.project(actor, project_id, c=c, execute=True)
            run, asset, provenance = None, None, {}
            if task is not None:
                self.repo.lock(c, actor, "run:" + str(task.get("security_run_id", "")))
                run, asset = self._task_context(c, actor, project_id, task, asset_id)
            # Serializes the nonce journal across service instances on PostgreSQL.
            self.repo.lock(c, actor, "verification:" + project_id)
            evidence = None
            if request.evidence_id:
                evidence, sample = self._evidence_sample(
                    c, actor, project_id, request.evidence_id, run=run, asset=asset
                )
                digest = evidence["sha256"]
                if task is not None:
                    provenance = {
                        "run_id": run["id"],
                        "generation": run["generation"],
                        "asset_id": asset["id"],
                        "scope_digest": run["scope_digest"],
                        "receipt_key": key,
                        "source_admission": self.source_admission(c, actor, run, asset, evidence),
                    }
            else:
                sample = request.sample
                digest = hashlib.sha256(content.encode("utf-8")).hexdigest()
            evaluation_sample, credential = self._credential_sample(
                c, actor, project_id, request.check_id, sample
            )
            fingerprint = {
                "check_id": request.check_id,
                "evidence_id": request.evidence_id,
                "sample_sha256": digest,
                **({"task_id": task["id"], **provenance} if task is not None else {}),
                **credential,
            }
            command_id, replay = self.repo.command(
                c,
                actor,
                "verification.verify",
                project_id,
                fingerprint,
                "native:" + stable(task["id"], key) if task is not None else key,
            )
            if replay:
                return self.service._resource(c, actor, RESULTS, replay["id"], project_id)
            if evidence is None:
                evidence = self.service.record_evidence(
                    actor,
                    project_id,
                    {
                        "evidence_type": "offline_verification_sample",
                        "content": content,
                        "media_type": "application/json",
                        "metadata": {"check_id": request.check_id, "mode": "offline"},
                    },
                    "verification:" + command_id,
                    c=c,
                )
            previous = rows(self.store, c, actor, RESULTS, project_id)
            seen = {
                item["replay_fingerprint"]
                for item in previous
                if item.get("status") == "verified_control" and item.get("replay_fingerprint")
            }
            status, checks, nonce_digest = self._evaluate(request.check_id, evaluation_sample, seen)
            fields = {
                "project_id": project_id,
                "check_id": request.check_id,
                "status": status,
                "checks": checks,
                "evidence_ids": [evidence["id"]],
                "evidence_sha256": {evidence["id"]: evidence["sha256"]},
                "mode": "offline",
                "network_requests": 0,
                "origin": ORIGIN,
                "source_format": _source_format(sample),
                "immutable": True,
                "proof_scope": PROOF_SCOPE,
                "limitations": [SCHEMAS[request.check_id][2]],
                "replay_fingerprint": nonce_digest,
                "sequence": len(previous) + 1,
                **provenance,
                **credential,
            }
            result = self.store._create(
                c, RESULTS, fields, actor, "private", task["id"] if task is not None else None
            )
            self.repo.event(
                c,
                actor,
                project_id,
                "verification.completed",
                {
                    "result_id": result["id"],
                    "check_id": request.check_id,
                    "status": status,
                    "evidence_ids": result["evidence_ids"],
                    **provenance,
                },
                task["id"] if task is not None else None,
            )
            self.repo.complete(
                c, actor, command_id, fingerprint, {"kind": RESULTS, "id": result["id"]}, project_id
            )
            return result

    def verify_receipt(self, c, actor, receipt):
        """Re-evaluate archived inputs for assurance; never trust a caller's claim.

        Replay comparison uses the receipt's prior journal entries, so a subsequent
        duplicate does not retroactively invalidate the first valid local sample.
        """
        try:
            current = self.service._resource(c, actor, RESULTS, receipt["id"], receipt["project_id"])
            if (
                current != receipt
                or current.get("origin") != ORIGIN
                or current.get("proof_scope") != PROOF_SCOPE
            ):
                return False
            check_id = current["check_id"]
            if (
                check_id not in SCHEMAS
                or len(current["evidence_ids"]) != 1
                or current.get("mode") != "offline"
            ):
                return False
            evidence, sample = self._evidence_sample(
                c, actor, current["project_id"], current["evidence_ids"][0]
            )
            if current["evidence_sha256"] != {evidence["id"]: evidence["sha256"]}:
                return False
            if current.get("source_format", _source_format(sample)) != _source_format(sample):
                return False
            with self.repo.trusted():
                evaluation_sample, credential = self._credential_sample(
                    c, actor, current["project_id"], check_id, sample, audit=False
                )
            if any(
                current.get(name) != credential.get(name) for name in ("credential_id", "credential_version")
            ):
                return False
            seen = {
                item["replay_fingerprint"]
                for item in rows(self.store, c, actor, RESULTS, current["project_id"])
                if item.get("sequence", 0) < current["sequence"]
                and item.get("status") == "verified_control"
                and item.get("replay_fingerprint")
            }
            status, checks, digest = self._evaluate(check_id, evaluation_sample, seen)
            return (
                status == current["status"]
                and checks == current["checks"]
                and digest == current.get("replay_fingerprint")
            )
        except (AccessError, ConflictError, NotFoundError, ValueError, KeyError, TypeError, RecursionError):
            return False
