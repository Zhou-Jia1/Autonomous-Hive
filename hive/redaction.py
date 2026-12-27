"""Redaction policy for the read-only work screen."""
import re
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

SENSITIVE = re.compile(
    r"authorization|cookie|password|passwd|secret|token|api.?key|session|credential|csrf", re.IGNORECASE
)
BODY_KEYS = {"body", "text", "content", "postdata", "payload", "data", "message", "value"}
ENCODED_BODY = re.compile(r"base64|(?:^|_)b64(?:_|$)|(?:^|_)raw(?:_|$)|(?:^|_)encoded(?:_|$)", re.IGNORECASE)
BODY_FIELD = re.compile(r"(?:^|_)(?:body|payload|text|content)(?:_|$)", re.IGNORECASE)


def redacted_url(value):
    try:
        parsed = urlsplit(value)
        return urlunsplit(
            (
                parsed.scheme,
                parsed.netloc.rsplit("@", 1)[-1],
                parsed.path,
                urlencode(
                    [(key, "[REDACTED]") for key, _ in parse_qsl(parsed.query, keep_blank_values=True)]
                ),
                "",
            )
        )
    except ValueError:
        return "[REDACTED URL]"


def redact(value, *, key=""):
    """Unknown bodies and header/query values are omitted, never guessed safe."""
    if SENSITIVE.search(key):
        return "[REDACTED]"
    if ENCODED_BODY.search(key):
        return "[ENCODED BODY OMITTED]"
    if key.lower() in BODY_KEYS or BODY_FIELD.search(key):
        return "[BODY OMITTED]"
    if key.lower() in {"headers", "query", "querystring", "cookies"}:
        return "[VALUES OMITTED]"
    if isinstance(value, dict):
        if "name" in value and "value" in value:
            return {"name": str(value["name"])[:200], "value": "[REDACTED]"}
        return {str(name): redact(item, key=str(name)) for name, item in value.items()}
    if isinstance(value, list):
        return [redact(item, key=key) for item in value[:5000]]
    if isinstance(value, str):
        if key.lower() in {"url", "location", "request_url", "final_url"}:
            return redacted_url(value)
        if key.lower() in {"headers", "query", "querystring", "cookies"}:
            return "[VALUES OMITTED]"
        value = re.sub(r"(?i)\bBearer\s+[^\s,;]+", "Bearer [REDACTED]", value)
        value = re.sub(
            r"(?i)((?:password|secret|token|api_key|cookie)\s*[=:]\s*)[^\s,;&]+", r"\1[REDACTED]", value
        )
        return value[:10000]
    return value
