"""Bounded, deterministic observations. None of these checks confirms exploitation."""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass
from urllib.parse import urlsplit


@dataclass(frozen=True)
class CheckDefinition:
    check_id: str
    name: str
    asset_types: tuple[str, ...]
    methods: tuple[str, ...]
    effect: str
    evidence_type: str
    verification: str
    cancellation: str = "Recheck current authority before each operation and before returning results"
    idempotency: str = "Read-only; receipts are persisted once per run, generation, asset, and check"


CHECKS = {
    item.check_id: item
    for item in (
        CheckDefinition(
            "http.configuration",
            "HTTP configuration observations",
            ("url", "http"),
            ("GET",),
            "read_only_http",
            "http_exchange",
            "Informational observations only",
        ),
        CheckDefinition(
            "http.response",
            "HTTP response comparison",
            ("url", "http"),
            ("HEAD", "GET"),
            "read_only_http",
            "http_exchange",
            "Status differences are observations, not vulnerabilities",
        ),
        CheckDefinition(
            "source.static_candidates",
            "Read-only source candidates",
            ("source",),
            (),
            "read_only_source",
            "source_analysis",
            "Static matches require separate validation",
        ),
        CheckDefinition(
            "traffic.review",
            "Imported traffic observations",
            ("url", "traffic"),
            (),
            "read_only_evidence",
            "traffic_analysis",
            "Imported evidence only; no replay",
        ),
        CheckDefinition(
            "lab.http_fixture",
            "Isolated HTTP fixture",
            ("lab",),
            ("HEAD", "GET"),
            "isolated_fixture",
            "lab_receipt",
            "Fixed loopback server inside a network-none container",
        ),
    )
}


def check_definitions():
    return [asdict(item) for item in CHECKS.values()]


def observation(title, description, *, classification="observation", **extra):
    return {
        "title": title,
        "description": description,
        "severity": "info",
        "classification": classification,
        "verification_status": "unverified",
        **extra,
    }


def configuration_observations(exchange):
    headers = {}
    for name, value in exchange.headers:
        headers.setdefault(name.lower(), []).append(value)
    result = []
    for name in ("content-security-policy", "x-content-type-options", "referrer-policy"):
        if name not in headers:
            result.append(
                observation(
                    "Response header absent: " + name,
                    "Configuration observation; applicability and impact require context.",
                )
            )
    if urlsplit(exchange.url).scheme == "https" and "strict-transport-security" not in headers:
        result.append(observation("HSTS header absent", "Observed on this HTTPS response only."))
    cookies = headers.get("set-cookie", [])
    for index, cookie in enumerate(cookies):
        attributes = {part.strip().split("=", 1)[0].lower() for part in cookie.split(";")[1:]}
        missing = sorted({"secure", "httponly", "samesite"} - attributes)
        if missing:
            result.append(
                observation(
                    "Cookie attributes absent",
                    "Cookie value withheld; missing: " + ", ".join(missing),
                    cookie_index=index,
                )
            )
    cache = ", ".join(headers.get("cache-control", []))
    if cookies and "no-store" not in cache.lower() and "private" not in cache.lower():
        result.append(
            observation(
                "Cookie response cache policy",
                "A Set-Cookie response lacks an explicit "
                "private/no-store directive; no sensitive content exposure is established.",
            )
        )
    if exchange.truncated:
        result.append(
            observation("Response capture limited", "Body capture reached the configured byte limit.")
        )
    return result


_SOURCE_RULES = (
    (
        "secret_literal",
        "Possible credential literal",
        re.compile(
            r"\b(?:password|passwd|api_key|secret|access_token)\s*[:=]\s*['\"][^'\"\r\n]{8,}['\"]",
            re.IGNORECASE,
        ),
    ),
    ("dynamic_eval", "Dynamic evaluation candidate", re.compile(r"\b(?:eval|exec)\s*\(")),
    ("shell_execution", "Shell execution candidate", re.compile(r"\bshell\s*=\s*True\b|\bos\.system\s*\(")),
    (
        "unsafe_deserialization",
        "Deserialization candidate",
        re.compile(r"\b(?:pickle\.loads?|yaml\.load)\s*\("),
    ),
)


def source_candidates(path, text, *, remaining=100):
    """Return locations and rule IDs, never source lines or literal secrets."""
    result = []
    for line_number, line in enumerate(text.splitlines(), 1):
        for rule_id, title, pattern in _SOURCE_RULES:
            if pattern.search(line):
                result.append(
                    observation(
                        title,
                        "Static candidate only; reachability and exploitability are "
                        "unverified. Source text and literal values are withheld.",
                        classification="candidate",
                        path=path,
                        line=line_number,
                        rule_id=rule_id,
                    )
                )
                if len(result) >= remaining:
                    return result
    return result


def traffic_observations(har, *, checkpoint=None):
    entries = har.get("log", har).get("entries", [])
    result = []
    reviewed = 0
    for index, entry in enumerate(entries[:500]):
        if checkpoint:
            checkpoint()
        response = entry.get("response", {})
        reviewed += 1
        if int(response.get("status", 0)) >= 500:
            result.append(
                observation(
                    "Server error in imported traffic",
                    "An imported response reports a server error; no request was replayed.",
                    entry_index=index,
                    status=int(response["status"]),
                )
            )
        if len(result) >= 100:
            break
    unreviewed = len(entries) - reviewed
    return {
        "observations": result,
        "reviewed_entries": reviewed,
        "total_entries": len(entries),
        "unreviewed_entries": unreviewed,
        "truncated": bool(unreviewed),
        "stop_reason": ("observation_limit" if len(result) >= 100 else "entry_limit") if unreviewed else None,
    }
