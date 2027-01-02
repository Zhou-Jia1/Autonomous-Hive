"""Shared transport-neutral contracts; request headers are never an identity."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any


def now_iso() -> str:
    return datetime.now(UTC).isoformat(timespec="microseconds")


class PlatformError(Exception):
    def __init__(self, status: int, code: str, message: str, fields=None, details=None, retryable=False):
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message
        self.fields = list(fields or [])
        self.details = dict(details or {})
        self.retryable = bool(retryable)

    def envelope(self, request_id: str) -> dict[str, Any]:
        return {"error": {"status": self.status, "code": self.code, "message": self.message,
                          "request_id": request_id, "fields": self.fields, "details": self.details,
                          "retryable": self.retryable}}


@dataclass(frozen=True, slots=True)
class PlatformContext:
    user_id: str
    tenant_id: str
    company_id: str | None = None
    dept_id: str | None = None
    position_id: str | None = None
    assignment_id: str | None = None
    assignment_kind: str = "primary"
    device: str = "desktop"
    now: str | None = None
    via: str = "user"


def require_version(value: Any) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise PlatformError(422, "VERSION_REQUIRED", "请提供当前记录的有效版本。")
    return value
