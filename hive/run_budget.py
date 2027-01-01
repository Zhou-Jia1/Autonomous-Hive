"""Run-wide spend admission. Amounts are decimal strings, never floats.

A reservation is an upper estimate at configured token rates, not a promise
about a vendor's invoice. The live task row arbitrates concurrent workers.
"""
from __future__ import annotations

from decimal import Decimal, localcontext

from hive.store import ConflictError


def amount_string(value):
    with localcontext() as ctx:
        ctx.prec = 56
        return format(value.normalize(), "f") if value else "0"


def remaining(root):
    limit = root.get("cost_budget")
    if not limit:
        return None
    with localcontext() as ctx:
        ctx.prec = 56
        return (Decimal(limit["amount"]) - Decimal(root.get("cost_used", "0"))
                - Decimal(root.get("cost_reserved", "0")))


def summary(root):
    cost = root.get("cost_budget")
    free = remaining(root)
    limit = root.get("token_budget")
    spent, held = root.get("tokens_used", 0), root.get("tokens_reserved", 0)
    return {
        "root_id": root["id"],
        "tokens": {"limit": limit, "used": spent, "reserved": held,
                   "remaining": None if limit is None else max(0, limit - spent - held)},
        "cost": None if free is None else {
            "currency": cost["currency"], "limit": cost["amount"], "basis": "configured_rates",
            "used": root.get("cost_used", "0"), "reserved": root.get("cost_reserved", "0"),
            "remaining": amount_string(max(Decimal(0), free)),
            "overrun": amount_string(max(Decimal(0), -free)),
        },
    }


def affordable_output(root, price, incoming, maximum):
    """Prefer a full answer on a cheaper eligible model before cutting output."""
    if root.get("token_budget") is not None:
        available = root["token_budget"] - root.get("tokens_used", 0) - root.get("tokens_reserved", 0)
        maximum = max(0, min(maximum, available - incoming))
    free = remaining(root)
    if free is None:
        return maximum
    if not price or price.currency != root["cost_budget"]["currency"] or free < 0:
        return 0
    with localcontext() as ctx:
        ctx.prec = 56
        left = free * 1_000_000 - price.input_per_million * incoming
        if left < 0:
            return 0
        if price.output_per_million:
            maximum = min(maximum, int(left // price.output_per_million))
        return max(0, maximum)


def quote_fields(route):
    if route is None or not route.run_budgeted:
        return {}
    return {"cost_quote": {
        "currency": route.pricing.currency,
        "input_rate": amount_string(route.pricing.input_per_million),
        "output_rate": amount_string(route.pricing.output_per_million),
        "input_tokens": route.input_tokens,
        "output_tokens": route.provider["max_output_tokens"],
        "provider_id": route.provider["id"], "provider_version": route.provider["version"],
    }}


def _price(quote, incoming, outgoing):
    with localcontext() as ctx:
        ctx.prec = 56
        return (Decimal(quote["input_rate"]) * incoming + Decimal(quote["output_rate"]) * outgoing) / 1_000_000


def reserve(root, quote, token_count):
    """Called inside Store.reserve_budget after locking the actual root."""
    free = remaining(root)
    if free is None and quote is None:
        return {}, {}
    if free is None or not quote or quote["currency"] != root["cost_budget"]["currency"]:
        raise ConflictError("Run cost budget requires a trusted price in the configured currency")
    if any(type(quote[k]) is not int or quote[k] < 0 for k in ("input_tokens", "output_tokens")) or (
        quote["input_tokens"] + quote["output_tokens"] != token_count
    ):
        raise ConflictError("Run cost budget quote does not match the token reservation")
    for key in ("input_rate", "output_rate"):
        number = Decimal(quote[key])
        if not number.is_finite() or number < 0:
            raise ConflictError("Run cost budget has an invalid rate")
    amount = _price(quote, quote["input_tokens"], quote["output_tokens"])
    if amount > free:
        raise ConflictError("Run cost budget exceeded")
    with localcontext() as ctx:
        ctx.prec = 56
        held = Decimal(root.get("cost_reserved", "0")) + amount
    return ({"cost_reserved": amount_string(held)},
            {"cost_quote": quote, "cost_hold": amount_string(amount)})


def settle(root, reservation, actual_tokens, split, expired):
    """Settle exactly once in the same transaction as the token debit.

    A missing split must not be interpreted as free output. An expired lease
    keeps its hold even when a provider returns a low token count later.
    """
    quote = reservation.get("cost_quote")
    if not quote:
        return {}, {}
    held = Decimal(reservation["cost_hold"])
    with localcontext() as ctx:
        ctx.prec = 56
        verified = (isinstance(split, tuple) and len(split) == 2 and
                    all(type(count) is int and count >= 0 for count in split) and sum(split) == actual_tokens)
        if verified and not expired:
            charge, basis = _price(quote, *split), "reported_split"
        elif actual_tokens == 0 and not expired:
            charge, basis = Decimal(0), "no_charge"
        else:
            excess = max(0, actual_tokens - reservation["amount"])
            rate = max(Decimal(quote["input_rate"]), Decimal(quote["output_rate"]))
            charge = held + rate * excess / 1_000_000
            basis = "expired_hold" if expired else "conservative_hold"
        changes = {}
        if root is not None:
            reserved = Decimal(root.get("cost_reserved", "0")) - held
            if reserved < 0:
                raise ConflictError("Cost reservation ledger is inconsistent")
            changes = {"cost_reserved": amount_string(reserved),
                       "cost_used": amount_string(Decimal(root.get("cost_used", "0")) + charge)}
        return changes, {"charged_cost": amount_string(charge), "cost_basis": basis}
