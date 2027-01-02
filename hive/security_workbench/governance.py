"""Durable target-protection budgets shared by all native security executors.

A reservation is deliberately conservative: a lost or cancelled network attempt
still consumes its slot. Changing profile/resuming cannot refund external effects.
"""

from __future__ import annotations

import time
from urllib.parse import urlsplit

from pydantic import Field, StrictInt

from hive.store import AccessError, ConflictError

from .contracts import Contract
from .policy import url_in_scope
from .repository import ASSETS, owned, rows, stable

POLICIES = "security_governance"
COUNTERS = "security_request_counters"
CLOCKS = "security_request_clocks"
PROFILES = {
    "low": {"name": "低速保护", "requests_per_second": 0.25},
    "standard": {"name": "标准保护", "requests_per_second": 1.0},
    "controlled": {"name": "受控高吞吐", "requests_per_second": 5.0},
}


class PolicyPatch(Contract):
    version: StrictInt = Field(ge=0)
    profile: str = "standard"
    max_requests: StrictInt = Field(default=10000, ge=1, le=1000000)
    per_host_requests: StrictInt = Field(default=5000, ge=1, le=1000000)


class GovernanceService:
    def __init__(self, service):
        self.service, self.store, self.repo = service, service.store, service.repo

    @staticmethod
    def _id(actor, project_id):
        return stable("governance", actor.tenant_id, actor.user_id, project_id)

    def _policy(self, c, actor, project_id):
        result = c.execute(
            "SELECT * FROM documents WHERE kind=? AND id=? AND tenant_id=?",
            (POLICIES, self._id(actor, project_id), actor.tenant_id),
        ).fetchone()
        return (
            self.store._document(result)
            if result
            else {
                "version": 0,
                "profile": "standard",
                "max_requests": 10000,
                "per_host_requests": 5000,
                "project_id": project_id,
            }
        )

    def workspace(self, actor, project_id):
        with self.repo.read() as c:
            project = self.service.project(actor, project_id, c=c)
            policy = self._policy(c, actor, project_id)
            return {
                "policy": policy,
                "profiles": PROFILES,
                "effective_rps": min(
                    PROFILES[policy["profile"]]["requests_per_second"],
                    project.get("rules", {}).get("requests_per_second", 1),
                ),
                "usage": rows(self.store, c, actor, COUNTERS, project_id),
                "semantics": "按运行累计预留请求；等待、失败与取消也不退款，恢复与切换档位不清零。",
            }

    def update(self, actor, project_id, body, key):
        data = PolicyPatch.model_validate(body).model_dump(mode="json")
        if data["profile"] not in PROFILES:
            raise ValueError("请选择低速、标准或受控高吞吐保护档位。")
        with self.repo.transaction() as c:
            actor = self.repo.admit(c, actor)
            self.service.project(actor, project_id, c=c, execute=True)
            self.repo.lock(c, actor, "governance:" + project_id)
            command, replay = self.repo.command(c, actor, "governance.update", project_id, data, key)
            if replay:
                return self.service._replayed(c, actor, replay)
            old = self._policy(c, actor, project_id)
            if old["version"] != data.pop("version"):
                raise ConflictError("请求治理策略已变化，请刷新后重试。")
            fields = {**data, "project_id": project_id}
            if old["version"]:
                result = self.store._update(c, old, actor, fields, old["version"])
            else:
                result = self.store._create(
                    c, POLICIES, fields, actor, "private", None, self._id(actor, project_id)
                )
            self.repo.event(
                c,
                actor,
                project_id,
                "governance.updated",
                {"profile": result["profile"], "version": result["version"]},
            )
            return self.service._done(
                c, actor, command, PolicyPatch.model_validate(body).model_dump(), result, project_id
            )

    def reserve(self, actor, run, asset, url, method, deadline):
        """Atomically admit and reserve one actual HTTP hop. Deadline is wall time."""
        if method not in {"GET", "HEAD", "OPTIONS"}:
            raise AccessError("请求治理仅允许授权的只读HTTP方法。")
        with self.repo.transaction() as c:
            actor = self.repo.admit(c, actor)
            self.repo.lock(c, actor, "project:" + run["project_id"])
            self.repo.lock(c, actor, "run:" + run["id"])
            project, grant, current = self.service._admit_run(c, actor, run)
            actual = self.service._resource(c, actor, ASSETS, asset["id"], project["id"])
            if actual["id"] not in current["assets"] or actual.get("asset_type") != "url":
                raise AccessError("请求资产不在当前运行中。")
            if not url_in_scope(url, project["targets"], grant.get("domains", [])):
                raise AccessError("请求超出当前项目与授权交集。")
            self.repo.lock(c, actor, "governance:" + project["id"])
            policy = self._policy(c, actor, project["id"])
            counter_id = stable("request_count", actor.user_id, current["id"])
            counter_row = c.execute(
                "SELECT * FROM documents WHERE kind=? AND id=? AND tenant_id=?",
                (COUNTERS, counter_id, actor.tenant_id),
            ).fetchone()
            old = self.store._document(counter_row) if counter_row else None
            total, hosts = (old["reserved_requests"], dict(old["hosts"])) if old else (0, {})
            host = urlsplit(url).hostname.lower()
            host_state = dict(hosts.get(host, {"reserved_requests": 0, "next_at": 0}))
            if (
                total >= policy["max_requests"]
                or host_state["reserved_requests"] >= policy["per_host_requests"]
            ):
                raise AccessError("运行或单主机请求预算已用尽；请核对后显式调整保护策略。")
            clock_id = stable("request_clock", actor.user_id, project["id"])
            clock_row = c.execute(
                "SELECT * FROM documents WHERE kind=? AND id=? AND tenant_id=?",
                (CLOCKS, clock_id, actor.tenant_id),
            ).fetchone()
            clock = self.store._document(clock_row) if clock_row else None
            rate = min(
                PROFILES[policy["profile"]]["requests_per_second"],
                project.get("rules", {}).get("requests_per_second", 1),
            )
            scheduled = max(time.time(), clock["next_at"] if clock else 0, host_state["next_at"])
            if scheduled >= deadline:
                raise TimeoutError("请求保护等待将超过检查截止时间。")
            host_state.update(
                reserved_requests=host_state["reserved_requests"] + 1, next_at=scheduled + 1 / rate
            )
            hosts[host] = host_state
            fields = {
                "project_id": project["id"],
                "run_id": current["id"],
                "reserved_requests": total + 1,
                "hosts": hosts,
            }
            if old:
                self.store._update(c, old, actor, fields, old["version"])
            else:
                self.store._create(c, COUNTERS, fields, actor, "private", None, counter_id)
            fields = {"project_id": project["id"], "next_at": scheduled + 1 / rate}
            if clock:
                self.store._update(c, clock, actor, fields, clock["version"])
            else:
                self.store._create(c, CLOCKS, fields, actor, "private", None, clock_id)
            return {"scheduled_at": scheduled, "effective_rps": rate, "reserved_requests": total + 1}

    def wait(self, actor, run, asset, url, method, deadline):
        reserved = self.reserve(
            actor, run, asset, url, method, time.time() + max(0, deadline - time.monotonic())
        )
        scheduled = reserved["scheduled_at"]
        while True:
            while (delay := scheduled - time.time()) > 0:
                if time.monotonic() >= deadline:
                    raise TimeoutError("请求保护等待已超过检查截止时间。")
                self.service.admit_execution(actor, run, asset, url=url, method=method)
                time.sleep(min(delay, 0.1))
            if time.monotonic() >= deadline:
                raise TimeoutError("请求保护等待已超过检查截止时间。")
            delay = self._claim_start(actor, run, asset, url, method)
            if delay <= 0:
                break
            scheduled = time.time() + delay
        self.service.admit_execution(actor, run, asset, url=url, method=method)
        return reserved

    def _claim_start(self, actor, run, asset, url, method):
        """Recheck late waiters instead of letting old reservations burst together."""
        if method not in {"GET", "HEAD", "OPTIONS"}:
            raise AccessError("只读HTTP方法不合法。")
        with self.repo.transaction() as c:
            actor = self.repo.admit(c, actor)
            self.repo.lock(c, actor, "project:" + run["project_id"])
            self.repo.lock(c, actor, "run:" + run["id"])
            project, grant, current = self.service._admit_run(c, actor, run)
            actual = self.service._resource(c, actor, ASSETS, asset["id"], project["id"])
            if actual["id"] not in current["assets"] or actual.get("asset_type") != "url":
                raise AccessError("请求资产不在当前运行中。")
            if not url_in_scope(url, project["targets"], grant.get("domains", [])):
                raise AccessError("请求超出当前范围。")
            self.repo.lock(c, actor, "governance:" + project["id"])
            clock = owned(self.store, c, actor, CLOCKS, stable("request_clock", actor.user_id, project["id"]))
            policy = self._policy(c, actor, project["id"])
            rate = min(
                PROFILES[policy["profile"]]["requests_per_second"],
                project.get("rules", {}).get("requests_per_second", 1),
            )
            now = time.time()
            delay = clock.get("last_started_at", 0) + 1 / rate - now
            if delay > 0:
                return delay
            self.store._update(c, clock, actor, {"last_started_at": now}, clock["version"])
            return 0
