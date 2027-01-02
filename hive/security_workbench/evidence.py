"""Immutable encrypted evidence and deliberately dehydrated model projections."""

import base64
import hashlib
import json
import re
from pathlib import Path
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from hive.store import AccessError, ConflictError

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


def projection(content, media_type):
    if "json" in media_type:
        try:
            value = json.loads(content)
            if (
                isinstance(value, dict)
                and isinstance(value.get("request"), dict)
                and isinstance(value.get("response"), dict)
            ):
                request, response = value["request"], value["response"]
                method = request.get("method", "GET")
                status = response.get("status")
                return {
                    "request": {
                        "url": redacted_url(str(request.get("url", ""))),
                        "method": method
                        if isinstance(method, str) and re.fullmatch(r"[A-Z]{1,20}", method)
                        else "[OMITTED]",
                        "headers": "[VALUES OMITTED]",
                        "body": "[BODY OMITTED]",
                    },
                    "response": {
                        "status": status if type(status) is int and 100 <= status <= 599 else None,
                        "headers": "[VALUES OMITTED]",
                        "body": "[BODY OMITTED]",
                    },
                    "truncated": value.get("truncated") is True,
                }
        except (ValueError, TypeError):
            pass
    # Unknown JSON properties can hold arbitrary customer data just like a text body.
    # Source/traffic observations live in independently structured check receipts.
    return {"body": "[BODY OMITTED]", "bytes": len(content.encode("utf-8"))}


class EvidenceArchive:
    def __init__(self, data_dir, vault):
        self.root = Path(data_dir).resolve() / "security" / "evidence"
        self.vault = vault

    def save(self, actor, content):
        raw = content.encode("utf-8")
        digest = hashlib.sha256(raw).hexdigest()
        # Each tenant/owner has a physically separate encrypted private namespace.
        namespace = hashlib.sha256(f"{actor.tenant_id}:{actor.user_id}".encode()).hexdigest()
        directory = self.root / namespace
        directory.mkdir(parents=True, exist_ok=True)
        path = directory / (digest + ".sealed")
        encrypted = self.vault.seal(base64.b64encode(raw).decode("ascii")).encode("ascii")
        try:
            with path.open("xb") as output:
                output.write(encrypted)
        except FileExistsError:
            self.read(actor, digest)
        return digest, len(raw)

    def read(self, actor, digest):
        if not re.fullmatch(r"[a-f0-9]{64}", digest):
            raise AccessError("证据摘要无效。")
        namespace = hashlib.sha256(f"{actor.tenant_id}:{actor.user_id}".encode()).hexdigest()
        path = self.root / namespace / (digest + ".sealed")
        if path.is_symlink() or not path.resolve().is_relative_to(self.root):
            raise AccessError("证据文件路径无效。")
        try:
            raw = base64.b64decode(self.vault.open(path.read_text("ascii")), validate=True)
        except (OSError, ValueError) as error:
            raise ConflictError("证据私有归档不可用。") from error
        if hashlib.sha256(raw).hexdigest() != digest:
            raise ConflictError("证据哈希不匹配，文件可能已损坏。")
        return raw
