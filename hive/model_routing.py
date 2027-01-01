"""Account-private ordinary-turn routing. No probing, currency conversion or implicit replays."""

import json
import time
from collections import OrderedDict, deque
from dataclasses import dataclass, replace
from decimal import Decimal, localcontext
from functools import lru_cache
from heapq import merge
from itertools import islice
from statistics import median
from threading import Lock
from typing import Literal

from pydantic import Field, model_validator

from hive.models import (
    Contract,
    Contribution,
    Decision,
    ProviderPricing,
    ProviderRoutingProfile,
    RunCostBudget,
)
from hive.provider import ProviderError
from hive.store import ConflictError

Strategy = Literal["priority", "economy", "latency"]
POLICIES = "model_routing_policies"


class RoutingPolicy(Contract):
    strategy: Strategy = "priority"
    review_strategy: Strategy | None = None
    currency: str | None = Field(default=None, pattern=r"^[A-Z]{3}$")
    max_estimated_cost: Decimal | None = Field(
        default=None, ge=0, max_digits=24, decimal_places=15, allow_inf_nan=False,
        description="Estimated per-call limit based on the account's prices and reserved usage. Actual provider charges may differ.",
    )
    max_output_tokens: int | None = Field(default=None, ge=256, le=65536, strict=True)
    review_max_output_tokens: int | None = Field(default=None, ge=256, le=65536, strict=True)
    latency_target_ms: int | None = Field(default=None, gt=0, strict=True, description="Preferred latency based on past calls")

    @model_validator(mode="after")
    def budget_currency(self):
        if self.max_estimated_cost is not None and self.currency is None:
            raise ValueError("Specify a currency for the estimated cost limit per call.")
        return self


class RoutingUpdate(Contract):
    version: int = Field(ge=0, strict=True, description="Use 0 for initial setup and the current version for updates.")
    policy: RoutingPolicy


class RoutePreview(Contract):
    token_budget: int | None = Field(default=None, ge=100, le=100_000_000, strict=True)
    cost_budget: RunCostBudget | None = None
    provider_id: str | None = Field(default=None, min_length=1)
    is_verifier: bool = False
    mode: Literal["hive", "colony"] = "hive"
    input_tokens: int = Field(ge=0, strict=True, description="Estimated input usage including shared message overhead.")


def ordinary_configuration(provider):
    """Use the same protocol in a connection check and an ordinary model turn."""
    if not provider.get("routing"):
        return provider
    profile = ProviderRoutingProfile.model_validate(provider["routing"])
    return {**provider, "api_format": profile.api_format, "reasoning_effort": profile.reasoning_effort}


@lru_cache(maxsize=2)
def _schema_bytes(colony):
    # Anthropic also receives the decision contract in its output_config.
    return len(json.dumps((Contribution if colony else Decision).model_json_schema(), ensure_ascii=False).encode())


def _amount(price, incoming, outgoing):
    if price is None or incoming is None or outgoing is None:
        return None
    with localcontext() as ctx:
        ctx.prec = 48
        return (price.input_per_million * incoming + price.output_per_million * outgoing) / 1_000_000


def _money(value):
    return format(value, "f") if value is not None else None


def _split(raw, total, provider):
    """Do not decompose a total, a missing usage record or a contradictory token count."""
    usage = raw.get("usage") if isinstance(raw, dict) else None
    if not isinstance(usage, dict):
        return None, None
    incoming = usage.get("input_tokens", usage.get("prompt_tokens"))
    outgoing = usage.get("output_tokens", usage.get("completion_tokens"))
    counts = [incoming, outgoing]
    if provider.get("api_format") == "anthropic":
        counts.extend(usage.get(k, 0) for k in ("cache_creation_input_tokens", "cache_read_input_tokens"))
    if any(type(n) is not int or n < 0 for n in counts):
        return None, None
    if sum(counts) != total or usage.get("total_tokens", total) != total:
        return None, None
    return total - outgoing, outgoing


@dataclass(frozen=True)
class Route:
    provider: dict
    policy_version: int
    strategy: str
    selected_by: str
    stage: str
    eligible: int
    input_tokens: int
    pricing: ProviderPricing | None
    estimate: Decimal | None
    latency_ms: float | None
    met_target: bool | None
    candidates: tuple = ()
    run_budgeted: bool = False

    def cost_usage(self, result):
        if not self.run_budgeted:
            return {}
        return {"cost_split": _split(result.raw, result.tokens, self.provider)}

    def preview(self):
        return {
            "provider_id": self.provider["id"],
            "provider_version": self.provider["version"],
            "model": self.provider["model"],
            "api_format": self.provider.get("api_format", "openai"),
            "policy_version": self.policy_version,
            "stage": self.stage,
            "strategy": self.strategy,
            "selected_by": self.selected_by,
            "eligible_count": self.eligible,
            "input_token_estimate": self.input_tokens,
            "max_output_tokens": self.provider["max_output_tokens"],
            "currency": self.pricing.currency if self.pricing else None,
            "estimated_cost": _money(self.estimate),
            "median_latency_ms": self.latency_ms,
            "latency_target_met": self.met_target,
        }

    def billing_receipt(self, result, task, *, work=None, reservation_id=None):
        """Keep provider identifiers and rates out of team-visible execution data."""
        from hive.billing import call_receipt

        return call_receipt(self.receipt(result, None, True), result, task, work, self.candidates, reservation_id)

    def receipt(self, result, latency_ms, private):
        incoming, outgoing = _split(result.raw, result.tokens, self.provider)
        facts = {
            "stage": self.stage, "input_tokens": incoming, "output_tokens": outgoing,
            "max_output_tokens": self.provider["max_output_tokens"], "latency_ms": latency_ms,
        }
        if not private:
            return facts  # Never publish a private account's rates or policy via a shared task.
        return {
            **self.preview(), **facts,
            "usage_cost_at_configured_rates": _money(_amount(self.pricing, incoming, outgoing)),
        }


class ModelRouter:
    """Private policies are durable. Per-process recent latency is advisory and revision-specific."""

    def __init__(self, store, backoffs):
        self.store = store
        self.backoffs = backoffs
        self._lock = Lock()
        self._samples = OrderedDict()

    @staticmethod
    def applies(task, *, colony=False):
        return (not task.get("assistant_api_format") and not task.get("security_project_id")
                and not task.get("execution_engine") and (task.get("mode") == "colony") == colony)

    def settings(self, principal):
        docs = self.store.query(POLICIES, principal, filters={"owner_id": principal.user_id}, limit=1)
        if not docs:
            return {"version": 0, "policy": RoutingPolicy().model_dump(mode="json")}
        return {"version": docs[0]["version"], "policy": docs[0]["policy"]}

    def usage(self, principal, limit, offset):
        def stream(kind):
            page = 0
            while True:
                items = self.store.query(
                    kind, principal, filters={"owner_id": principal.user_id, "routing_version": "v1"},
                    order_by=[("created_at", "desc"), ("id", "desc")], limit=limit, offset=page,
                )
                yield from items
                if len(items) < limit:
                    break
                page += limit

        records = merge(stream("decisions"), stream("contributions"), stream("chat_calls"),
                        key=lambda row: (row["created_at"], row["id"]), reverse=True)
        return [{
            "record_id": row["id"], "mode": "colony" if "contribution" in row else "hive",
            "task_id": row["task_id"], "created_at": row["created_at"],
            "provider_id": row["provider_id"], "model": row["model"], "provider_version": row["provider_version"],
            "status": row["status"], "tokens": row["tokens"], "routing": row["routing"],
        } for row in islice(records, offset, offset + limit)]

    def update(self, principal, update):
        changes = {"policy": update.policy.model_dump(mode="json")}
        if update.version == 0:
            doc, created = self.store.create_once(POLICIES, changes, principal, "ordinary-v1")
            if not created:
                raise ConflictError("A routing policy already exists. Refresh and retry.")
        else:
            docs = self.store.query(POLICIES, principal, filters={"owner_id": principal.user_id}, limit=1)
            if not docs:
                raise ConflictError("No routing policy has been created yet.")
            doc = self.store.update(POLICIES, docs[0]["id"], principal, changes, expected_version=update.version)
        return {"version": doc["version"], "policy": doc["policy"]}

    @staticmethod
    def _key(principal, provider, stage):
        return (principal.tenant_id, principal.user_id, provider["id"], provider["version"], stage)

    def observe(self, principal, route, latency_ms):
        key = self._key(principal, route.provider, route.stage)
        with self._lock:
            window = self._samples.setdefault(key, deque(maxlen=32))
            window.append((time.monotonic(), latency_ms))
            self._samples.move_to_end(key)
            if len(self._samples) > 4096:
                self._samples.popitem(last=False)

    def _latency(self, principal, provider, stage):
        key = self._key(principal, provider, stage)
        cutoff = time.monotonic() - 3600
        with self._lock:
            samples = [ms for stamp, ms in self._samples.get(key, ()) if stamp >= cutoff]
        return median(samples) if samples else None

    def _available(self, principal, pinned):
        if pinned:
            providers = [self.store.get("providers", pinned, principal)]
        else:
            providers = []
            while True:
                page = self.store.query("providers", principal, filters={"owner_id": principal.user_id},
                                        limit=500, offset=len(providers))
                providers.extend(page)
                if len(page) < 500:
                    break
        enabled = [p for p in providers if p.get("enabled", True)]
        if not enabled:
            if pinned:
                raise ProviderError("The selected model provider is disabled", code="provider_config", status_code=400)
            raise ProviderError("Configure a model provider before executing this task")
        now = time.time()
        ready = [p for p in enabled if self.backoffs.get(p["id"], 0) <= now]
        if not ready:
            delay = min(self.backoffs.get(p["id"], now + 1) for p in enabled) - now
            raise ProviderError("Model providers are temporarily rate limited", retry_after=max(1, delay), transient=True)
        return ready

    def choose(self, principal, task, input_tokens):
        settings = self.settings(principal)
        policy = RoutingPolicy.model_validate(settings["policy"])
        pinned = task.get("provider_id")
        review = bool(task.get("is_verifier"))
        stage = "review" if review else "work"
        strategy = (review and policy.review_strategy) or policy.strategy
        cap = (review and policy.review_max_output_tokens) or policy.max_output_tokens
        from hive.run_budget import affordable_output
        # Child and verifier envelopes never own a separate spend allowance.
        root = self.store.get("tasks", task["root_id"], principal) if task.get("root_id") else task
        budgeted = bool(root.get("cost_budget"))
        options, shortened = [], []
        excluded = False
        for provider in self._available(principal, pinned):
            config = ordinary_configuration(provider)
            maximum = config.get("max_output_tokens", 4096)
            maximum = min(maximum, cap) if cap else maximum
            config = {**config, "max_output_tokens": maximum}
            incoming = input_tokens
            if config.get("api_format") == "anthropic":
                incoming += _schema_bytes(task.get("mode") == "colony")
            rates = (config.get("routing") or {}).get("pricing")
            price = ProviderPricing.model_validate(rates) if rates else None
            affordable = affordable_output(root, price, incoming, maximum)
            if affordable < 256 and (budgeted or root.get("token_budget") is not None):
                excluded = True
                continue
            if affordable < maximum:
                config = {**config, "max_output_tokens": affordable}
                excluded = True
            cost = _amount(price, incoming, affordable)
            if policy.max_estimated_cost is not None and (
                price is None or price.currency != policy.currency or cost > policy.max_estimated_cost
            ):
                continue
            ms = self._latency(principal, config, stage)
            met = None if policy.latency_target_ms is None or ms is None else ms <= policy.latency_target_ms
            target = shortened if affordable < maximum else options
            target.append(Route(config, settings["version"], strategy, "", stage, 0, incoming, price, cost, ms,
                                met, run_budgeted=budgeted))
        truncated = not options and bool(shortened)
        options = options or shortened
        if not options:
            if excluded and not budgeted:
                raise ProviderError("Run token budget cannot cover input and a usable reply.", code="model_token_budget")
            raise ProviderError("Estimated model cost budget cannot be verified or would be exceeded.",
                                code="model_cost_budget")
        if any(option.met_target for option in options):
            options = [option for option in options if option.met_target]

        def priority(option):
            return (-option.provider.get("priority", 0), option.latency_ms or 0, option.provider["id"])

        reason = "pinned" if pinned else strategy
        winner = min(options, key=priority)
        if not pinned and strategy == "economy":
            priced = [o for o in options if o.pricing and (not policy.currency or o.pricing.currency == policy.currency)]
            if priced and len({o.pricing.currency for o in priced}) == 1:
                options = priced
                winner = min(priced, key=lambda o: (o.estimate, priority(o)))
            else:
                reason = "priority_missing_or_mixed_rates"
        elif not pinned and strategy == "latency":
            observed = [o for o in options if o.latency_ms is not None]
            if observed:
                options = observed
                winner = min(observed, key=lambda o: (o.latency_ms, priority(o)))
            else:
                reason = "priority_no_samples"
        candidates = tuple(sorted(
            (o.provider["id"], o.provider["version"], o.provider["max_output_tokens"]) for o in options
        ))
        if truncated:
            reason = "budget_output_cap"
        elif excluded and not pinned:
            reason = "remaining_budget"
        return replace(winner, selected_by=reason, eligible=len(options), candidates=candidates)

    def recheck(self, principal, route):
        """A policy or model edit during reservation must not send a stale request."""
        current = self.store.get("providers", route.provider["id"], principal)
        if current["version"] != route.provider["version"] or not current.get("enabled", True):
            raise ConflictError("Model provider changed before dispatch")
        if self.settings(principal)["version"] != route.policy_version:
            raise ConflictError("Model routing policy changed before dispatch")
        remaining = self.backoffs.get(current["id"], 0) - time.time()
        if remaining > 0:
            raise ProviderError("Model providers are temporarily rate limited",
                                retry_after=max(1, remaining), transient=True)
