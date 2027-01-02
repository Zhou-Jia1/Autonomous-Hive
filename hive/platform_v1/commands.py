"""Atomic request deduplication for organization and workflow mutations."""
from __future__ import annotations

from dataclasses import asdict
import hashlib

from .contracts import PlatformError
from .persistence import canonical_json, stable_id


class CommandService:
    def __init__(self, repo, authorization):
        self.repo = repo
        self.authorization = authorization

    def execute(self, ctx, operation, payload, key, permission, handler, *, before_replay=None):
        if not isinstance(key, str) or not key.strip() or len(key) > 200:
            raise PlatformError(422, "IDEMPOTENCY_REQUIRED", "写入须提供 Idempotency-Key。")
        identifier = stable_id(ctx.user_id, key)
        fingerprint = hashlib.sha256(canonical_json({
            "operation": operation, "payload": payload, "context": asdict(ctx),
        }).encode()).hexdigest()
        with self.repo.transaction() as c:
            # Replays still require the current account, assignment and grants.
            if permission:
                self.authorization.require(ctx, permission, c=c)
            else:
                self.authorization.effective(ctx, c=c)
            self.repo.lock(c, ctx.tenant_id, "command:" + identifier)
            previous = self.repo.get(c, "platform_commands", ctx.tenant_id, identifier, missing_ok=True)
            if previous:
                if previous["fingerprint"] != fingerprint:
                    raise PlatformError(409, "IDEMPOTENCY_CONFLICT", "幂等键已用于其他请求内容或任职上下文。")
                if before_replay:
                    before_replay(c)
                return previous["result"]
            result = handler(c)
            self.repo.insert(c, "platform_commands", ctx.tenant_id,
                {"operation": operation, "fingerprint": fingerprint, "result": result,
                 "assignment_id": ctx.assignment_id}, document_id=identifier,
                owner_id=ctx.user_id, company_id=ctx.company_id, dept_id=ctx.dept_id)
            return result
