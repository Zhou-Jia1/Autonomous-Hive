"""HTTP model adapter with typed decisions and explicit rate feedback."""

import asyncio
import ipaddress
import json
import math
import re
import time
from dataclasses import dataclass
from email.utils import parsedate_to_datetime
from urllib.parse import urlsplit, urlunsplit

import httpx
from pydantic import ValidationError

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
    request_id: str | None = None


def api_bases(base_url):
    try:
        parsed = urlsplit(base_url.strip())
        _ = parsed.port
    except ValueError as exc:
        raise ValueError("Invalid API URL. Check the hostname and port.") from exc
    if (
        parsed.scheme not in {"http", "https"}
        or not parsed.hostname
        or parsed.username is not None
        or parsed.password is not None
    ):
        raise ValueError("Use an HTTP(S) API URL without credentials.")
    if parsed.query or parsed.fragment:
        raise ValueError("The API URL cannot contain a query or fragment. Enter the key in the API key field.")
    path = parsed.path.rstrip("/")
    for suffix in ("/chat/completions", "/responses", "/messages", "/models"):
        if path.endswith(suffix):
            path = path[: -len(suffix)]
            break
    base = urlunsplit((parsed.scheme, parsed.netloc, path, "", ""))
    candidates = [base]
    if not path.endswith("/v1"):
        candidates.append(base + "/v1")
    return candidates


def _loopback_model_url(base: str) -> bool:
    """Syntactic check only. Never resolve an external name to decide proxy policy."""
    host = (urlsplit(base).hostname or "").lower()
    if host in {"localhost", "localhost."}:
        return True
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        return False
    if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped:
        address = address.ipv4_mapped
    return address.is_loopback


def _retry_delay(headers):
    """Normalize gateway cooldowns to the runtime's seconds, including HTTP dates."""
    value = headers.get("retry-after")
    if value:
        try:
            delay = float(value)
        except ValueError:
            try:
                date = parsedate_to_datetime(value)
                if date.tzinfo is not None:
                    return min(max(date.timestamp() - time.time(), 1), 3600)
            except (ValueError, TypeError, OverflowError, OSError):
                pass
        else:
            if math.isfinite(delay) and delay >= 0:
                return min(max(delay, 1), 3600)
    try:
        milliseconds = float(headers.get("retry-after-ms", ""))
    except ValueError:
        return 30
    if not math.isfinite(milliseconds) or milliseconds < 0:
        return 30
    return min(max(milliseconds / 1000, 1), 3600)


def _missing_route(body):
    """Retry a POST on /v1 only for a plain routing failure, never a model verdict."""
    if isinstance(body, dict):
        if not body:
            return True
        if set(body) not in ({"detail"}, {"message"}):
            return False
        body = body.get("detail", body.get("message"))
    return isinstance(body, str) and body.strip().lower() in {
        "",
        "not found",
        "method not allowed",
        "404 page not found",
        "404 not found",
        "405 method not allowed",
    }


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
    if "error_code" not in details and (kind := scalar(fault.get("type"))):
        details["error_code"] = kind
    evidence = {**details, "response_excerpt": json.dumps(redact(body), ensure_ascii=False)[:16000]}
    return details, evidence


class ModelProvider:
    async def request(self, configuration, api_key, resource, payload=None):
        headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
        if configuration.get("api_format") == "anthropic":
            headers = {"anthropic-version": "2023-06-01", **({"x-api-key": api_key} if api_key else {})}
        bases = api_bases(configuration["base_url"])
        timeout = configuration.get("timeout_seconds", 120)
        if type(timeout) not in (int, float) or not 0 < timeout <= 600:
            error = ProviderError("Model connection timeout is invalid", code="provider_config")
            error.billable_tokens = 0
            raise error
        try:
            # HTTPX applies timeouts per I/O phase. Bound the whole turn as well,
            # including slow trickles and a possible /v1 route correction.
            # Local inference and test servers must not send prompts or credentials
            # to an inherited OS proxy. All route corrections use the same origin.
            loopback = _loopback_model_url(bases[0])
            options = {"trust_env": not loopback}
            if loopback and urlsplit(bases[0]).scheme == "https":
                # Preserve the configured CA bundle for local TLS, without a proxy.
                options["verify"] = httpx.create_ssl_context()
            async with asyncio.timeout(timeout), httpx.AsyncClient(timeout=timeout, **options) as client:
                for index, base in enumerate(bases):
                    response = await client.request(
                        "GET" if payload is None else "POST",
                        base + "/" + resource,
                        headers=headers,
                        **({"json": payload} if payload is not None else {}),
                    )
                    try:
                        body = response.json()
                    except (ValueError, RecursionError):
                        if payload is None and response.is_success and index < len(bases) - 1:
                            continue
                        body = response.text
                    if (
                        index < len(bases) - 1
                        and response.status_code in {404, 405}
                        and (payload is None or _missing_route(body))
                    ):
                        continue
                    break
        except (httpx.HTTPError, TimeoutError) as exc:
            error = ProviderError(
                f"Model transport failure: {type(exc).__name__}",
                transient=True,
                code="timeout" if isinstance(exc, (httpx.TimeoutException, TimeoutError)) else "transport",
            )
            if isinstance(exc, (httpx.ConnectError, httpx.ConnectTimeout, httpx.UnsupportedProtocol)):
                error.billable_tokens = 0
            raise error from exc
        if response.is_success and not (isinstance(body, dict) and body.get("error")):
            return response, base
        from hive.task_protocols import usage_tokens

        reported = usage_tokens(body, configuration)
        details, evidence = error_evidence(response, api_key)
        evidence["request"] = {
            "base_url": base,
            "resource": resource,
            "model": payload.get("model") if isinstance(payload, dict) else None,
        }
        code = details.get("error_code", "").lower()
        unavailable = code in {
            "no_available_channel",
            "service_unavailable",
            "overloaded_error",
            "rate_limit_exceeded",
            "rate_limit_error",
        }
        if response.status_code in (408, 429) or response.status_code >= 500 or unavailable:
            error = ProviderError(
                f"Model service unavailable (HTTP {response.status_code}, {code or 'upstream'})",
                retry_after=_retry_delay(response.headers),
                transient=True,
                status_code=response.status_code,
                code="upstream_unavailable",
            )
            error.details, error.raw = details, evidence
            error.billable_tokens = reported
            if reported is None and (
                response.status_code == 429 or (unavailable and response.status_code < 500)
            ):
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
        error.billable_tokens = reported if reported is not None or response.is_success else 0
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
        from hive.task_protocols import DecisionFormatError, usage_tokens, validate_decision
        from hive.task_protocols import payload as decision_payload
        from hive.task_protocols import result as decision_result

        resource, payload = decision_payload(configuration, system, context, contract)
        response, base = await self.request(configuration, api_key, resource, payload)
        try:
            raw = response.json()
        except (ValueError, RecursionError) as exc:
            raise ProviderError("Model response is not JSON", code="decision_format") from exc
        try:
            content, tokens = decision_result(raw, configuration)
            decision = validate_decision(content, contract)
        except (TypeError, ValueError, RecursionError) as exc:
            # Runtime includes this summary in subsequent attempts. Do not echo
            # Pydantic's input_value, raw response, or unknown JSON keys there.
            reason = "Invalid JSON decision"
            if isinstance(exc, DecisionFormatError):
                reason = str(exc)
            elif isinstance(exc, ValidationError):
                issue = exc.errors(include_input=False, include_context=False, include_url=False)[0]
                loc = issue["loc"]
                field = loc[0] if loc and loc[0] in contract.model_fields else "decision"
                reason = f"{field} ({issue['type']})"
            error = ProviderError(
                f"Model decision did not satisfy contract: {reason}", code="decision_format"
            )
            error.raw = raw
            error.billable_tokens = usage_tokens(raw, configuration)
            raise error from None
        if isinstance(tokens, bool) or not isinstance(tokens, int) or tokens < 0:
            # Conservative fallback for compatible providers that omit usage.
            tokens = len(json.dumps(payload, ensure_ascii=False).encode()) + len(content.encode())
        headers = getattr(response, "headers", {})
        return ModelResult(decision, tokens, raw, base, headers.get("x-request-id") or headers.get("request-id"))
