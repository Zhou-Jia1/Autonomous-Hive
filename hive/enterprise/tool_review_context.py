"""Authenticated review channel set by server routes, never by model arguments.

This records a separately authenticated user action. It does not attest physical
human presence. Ordinary historical service approvals retain their old channel.
"""
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass

from hive.enterprise.tool_invocation import require_user_control
from hive.store import AccessError, ConflictError

_CURRENT_REVIEW = ContextVar("enterprise_authenticated_review", default=None)


@dataclass(frozen=True, slots=True)
class AuthenticatedReview:
    tenant_id: str
    user_id: str
    identity_version: int


@contextmanager
def user_review_scope(user):
    """Only authenticated route code (or explicit trusted tests) calls this."""
    require_user_control()
    review = AuthenticatedReview(user.tenant_id, user.user_id, user.identity_version)
    previous = _CURRENT_REVIEW.get()
    if previous is not None and previous != review:
        raise AccessError("嵌套审核通道不能切换用户或身份代际。")
    token = _CURRENT_REVIEW.set(review)
    try:
        yield review
    finally:
        _CURRENT_REVIEW.reset(token)


def review_origin(user):
    """Call after the transaction has checked the current member/identity."""
    require_user_control()
    review = _CURRENT_REVIEW.get()
    if review is None:
        return {"channel": "user_service", "actor_id": user.user_id,
                "identity_version": user.identity_version}
    if review != AuthenticatedReview(user.tenant_id, user.user_id, user.identity_version):
        raise AccessError("审核用户或身份代际已变化，请重新认证。")
    return {"channel": "authenticated_user_review", "actor_id": review.user_id,
            "identity_version": review.identity_version}


def require_bridge_review(source, first_revision, process):
    """A new protected origin cannot silently fall back to historical approval."""
    from hive.enterprise.records import stable_id

    names = ("execution_origin", "bridge_origin_required")
    if not any(name in item for item in (source, first_revision) for name in names):
        return
    origin, marker = source.get("execution_origin"), source.get("bridge_origin_required")
    if (not isinstance(origin, dict) or origin.get("protocol") != "enterprise_invocation_v1"
            or origin.get("actor_kind") != "agent" or not isinstance(marker, dict)
            or set(marker) != {"protocol", "origin_digest"}
            or marker.get("protocol") != "enterprise_tool_source_v1"
            or marker.get("origin_digest") != stable_id(origin)
            or any(source.get(name) != first_revision.get(name) for name in names)
            or process.get("record_execution_origin") != origin
            or process.get("record_bridge_origin_required") != marker):
        raise ConflictError("企业提案缺少一致的首次执行来源及审批固定链。")
    approved = [item for item in process.get("history", []) if item.get("action") == "approve"]
    if not approved:
        raise ConflictError("企业提案须由独立认证审核通道实际批准。")
    for item in approved:
        channel = item.get("execution_origin")
        if (not isinstance(channel, dict) or set(channel) != {"channel", "actor_id", "identity_version"}
                or channel.get("channel") != "authenticated_user_review"
                or channel.get("actor_id") != item.get("actor_id")
                or type(channel.get("identity_version")) is not int or channel["identity_version"] < 0):
            raise ConflictError("企业提案不能把Agent或无认证通道动作作为人工批准。")
