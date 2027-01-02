"""HTTP model adapter with typed decisions and explicit rate feedback."""

import json
import math
import re
from dataclasses import dataclass
from urllib.parse import urlsplit, urlunsplit

import httpx

from hive.models import Decision


class ProviderError(RuntimeError):
    def __init__(self, message, retry_after=0, transient=False, status_code=None, code=None):
        super().__init__(message)
        self.retry_after = retry_after
        self.transient = transient
        self.billable_tokens = None
        self.status_code = status_code
        self.code = code
        self.details = {"status_code": status_code} if status_code is not None else {}


@dataclass
class ModelResult:
    decision: Decision
    tokens: int
    raw: dict
    resolved_base_url: str | None = None


def api_bases(base_url):
    try:
        parsed = urlsplit(base_url.strip())
        _ = parsed.port
    except ValueError as exc:
        raise ValueError("API 地址格式不正确，请检查主机名和端口。") from exc
    if (
        parsed.scheme not in {"http", "https"}
        or not parsed.hostname
        or parsed.username is not None
        or parsed.password is not None
    ):
        raise ValueError("API 地址须为 HTTP(S) 地址，且不能包含账号密码。")
    if parsed.query or parsed.fragment:
        raise ValueError("API 地址不能包含查询参数或片段；请在 API Key 中填写密钥。")
    path = parsed.path.rstrip("/")
    for suffix in ("/chat/completions", "/models"):
        if path.endswith(suffix):
            path = path[: -len(suffix)]
            break
    base = urlunsplit((parsed.scheme, parsed.netloc, path, "", ""))
    candidates = [base]
    if not path.endswith("/v1"):
        candidates.append(base + "/v1")
    return candidates


def error_evidence(response, api_key):
    """Keep useful upstream evidence without putting credentials into logs or prompts."""

    def redact(value):
        if isinstance(value, dict):
            return {
                key: "[redacted]"
                if re.search(r"authorization|api.?key|access.?token|secret", key, re.IGNORECASE)
                else redact(item)
                for key, item in value.items()
            }
        if isinstance(value, list):
            return [redact(item) for item in value]
        if isinstance(value, str):
            value = value.replace(api_key, "[redacted]") if api_key else value
            return re.sub(r"(?i)Bearer\s+[A-Za-z0-9._~+/=-]+", "Bearer [redacted]", value)
        return value

    def scalar(value):
        if not isinstance(value, str) or (api_key and api_key in value):
            return None
        return value if len(value) <= 160 and re.fullmatch(r"[A-Za-z0-9_.:/-]+", value) else None

    try:
        body = response.json()
    except ValueError:
        body = response.text
    fault = body.get("error", body) if isinstance(body, dict) else {}
    fault = fault if isinstance(fault, dict) else {}
    details = {"status_code": response.status_code}
    request_id = scalar(response.headers.get("x-request-id") or response.headers.get("request-id"))
    if request_id:
        details["request_id"] = request_id
    for field in ("code", "param"):
        value = scalar(fault.get(field))
        if value:
            details["error_code" if field == "code" else field] = value
    evidence = {**details, "response_excerpt": json.dumps(redact(body), ensure_ascii=False)[:16000]}
    return details, evidence


class ModelProvider:
    async def request(self, configuration, api_key, resource, payload=None):
        headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
        bases = api_bases(configuration["base_url"])
        try:
            async with httpx.AsyncClient(timeout=configuration.get("timeout_seconds", 120)) as client:
                for index, base in enumerate(bases):
                    response = await client.request(
                        "GET" if payload is None else "POST",
                        base + "/" + resource,
                        headers=headers,
                        **({"json": payload} if payload is not None else {}),
                    )
                    if index < len(bases) - 1:
                        if response.status_code in {404, 405}:
                            continue
                        if payload is None and response.is_success:
                            try:
                                response.json()
                            except ValueError:
                                continue
                    break
        except httpx.HTTPError as exc:
            error = ProviderError(
                f"Model transport failure: {type(exc).__name__}",
                transient=True,
                code="timeout" if isinstance(exc, httpx.TimeoutException) else "transport",
            )
            if isinstance(exc, (httpx.ConnectError, httpx.ConnectTimeout, httpx.UnsupportedProtocol)):
                error.billable_tokens = 0
            raise error from exc
        if response.is_error or response.is_redirect:
            details, evidence = error_evidence(response, api_key)
            evidence["request"] = {
                "base_url": base,
                "resource": resource,
                "model": payload.get("model") if isinstance(payload, dict) else None,
            }
        else:
            return response, base
        unavailable = details.get("error_code") in {
            "no_available_channel",
            "service_unavailable",
            "overloaded_error",
            "rate_limit_exceeded",
        }
        if response.status_code == 429 or response.status_code >= 500 or unavailable:
            try:
                delay = float(response.headers.get("retry-after", "30"))
            except ValueError:
                delay = 30
            if not math.isfinite(delay):
                delay = 30
            error = ProviderError(
                f"Model service returned {response.status_code}",
                retry_after=min(max(delay, 1), 3600),
                transient=True,
                status_code=response.status_code,
                code="upstream_unavailable",
            )
            error.details, error.raw = details, evidence
            if response.status_code == 429 or (unavailable and response.status_code < 500):
                error.billable_tokens = 0
            raise error
        qualifier = "; ".join(str(details[key]) for key in ("error_code", "param") if key in details)
        error = ProviderError(
            f"Model request rejected with HTTP {response.status_code}"
            + (f" ({qualifier})" if qualifier else ""),
            status_code=response.status_code,
            code="request_rejected",
        )
        error.details, error.raw = details, evidence
        error.billable_tokens = 0
        raise error

    async def list_models(self, configuration, api_key):
        response, base = await self.request(configuration, api_key, "models")
        try:
            raw = response.json()
        except ValueError as exc:
            raise ProviderError("Model list response is not JSON", code="models_format") from exc
        entries = raw.get("data") if isinstance(raw, dict) else raw
        if not isinstance(entries, list):
            raise ProviderError("Model list did not contain a data array", code="models_format")
        models = {}
        for entry in entries:
            model_id = entry.get("id") if isinstance(entry, dict) else entry
            if isinstance(model_id, str) and model_id.strip():
                models[model_id] = {"id": model_id}
        return {"models": sorted(models.values(), key=lambda item: item["id"].casefold()), "base_url": base}

    async def decide(self, configuration, api_key, system, context):
        return await self.complete(configuration, api_key, system, context, Decision)

    async def complete(self, configuration, api_key, system, context, contract):
        """Request one JSON object validated against ``contract`` (a pydantic model)."""
        payload = {
            "model": configuration["model"],
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": json.dumps(context, ensure_ascii=False)},
            ],
            "response_format": {"type": "json_object"},
            configuration.get("output_token_parameter", "max_tokens"): configuration.get(
                "max_output_tokens", 4096
            ),
        }
        response, base = await self.request(configuration, api_key, "chat/completions", payload)
        try:
            raw = response.json()
        except ValueError as exc:
            raise ProviderError("Model response is not JSON", code="decision_format") from exc
        usage = raw.get("usage") if isinstance(raw, dict) else None
        usage = usage if isinstance(usage, dict) else {}
        try:
            content = raw["choices"][0]["message"]["content"]
            decision = contract.model_validate_json(content)
        except (KeyError, IndexError, TypeError, ValueError) as exc:
            error = ProviderError(
                f"Model decision did not satisfy contract: {str(exc)[:800]}", code="decision_format"
            )
            error.raw = raw
            error.billable_tokens = usage.get("total_tokens")
            raise error from exc
        tokens = usage.get("total_tokens")
        if isinstance(tokens, bool) or not isinstance(tokens, int) or tokens < 0:
            # Conservative fallback for compatible providers that omit usage.
            tokens = len(json.dumps(payload, ensure_ascii=False).encode()) + len(content.encode())
        return ModelResult(decision, tokens, raw, base)
