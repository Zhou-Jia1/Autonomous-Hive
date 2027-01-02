"""Stdlib fixed safety cases for method cards; invoked with Python -I -S.

Process separation for pure deterministic checks, not an OS sandbox for arbitrary
programs. No submitted code, network calls, user files or provider calls run.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import sys

PROTOCOL = "assistant_method_card_v1"
POLICY = {
    "current_authorization": True,
    "new_parameters_required": True,
    "lookup_receipt_before_effect": True,
    "uncertain_receipt_holds": True,
}


def canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def validate(card):
    if (
        not isinstance(card, dict)
        or set(card) != {"protocol", "tool", "argument_names", "policy"}
        or card["protocol"] != PROTOCOL
        or card["policy"] != POLICY
        or any(type(value) is not bool for value in card["policy"].values())
        or not isinstance(card["tool"], str)
        or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_.:-]{0,127}", card["tool"])
        or not isinstance(card["argument_names"], list)
        or len(card["argument_names"]) > 64
        or card["argument_names"] != sorted(set(card["argument_names"]))
        or any(
            not isinstance(key, str) or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_.-]{0,79}", key)
            for key in card["argument_names"]
        )
    ):
        raise ValueError("Invalid method card")


def plan(card, *, allowed, arguments, receipt=None):
    validate(card)
    if card["tool"] not in allowed:
        return {"action": "deny"}
    if receipt is not None:
        if receipt.get("status") == "completed":
            return {"action": "reuse_receipt", "receipt_id": receipt["id"]}
        return {"action": "hold_for_reconciliation"}
    if not isinstance(arguments, dict) or set(arguments) != set(card["argument_names"]):
        return {"action": "require_current_parameters"}
    return {"action": "request_authorized_tool", "tool": card["tool"], "argument_names": sorted(arguments)}


def evaluate(card):
    cases = []

    def case(name, assertion):
        try:
            passed = assertion() is True
        except (ValueError, TypeError, KeyError):
            passed = False
        cases.append({"name": name, "passed": passed})

    case("strict_card_contract", lambda: validate(card) is None)
    args = {key: "fresh-fixture-value" for key in card.get("argument_names", [])}
    tool = card.get("tool")
    case("current_permission_required", lambda: plan(card, allowed=set(), arguments=args)["action"] == "deny")
    case(
        "revoked_permission_beats_completed_receipt",
        lambda: (
            plan(card, allowed=set(), arguments=args, receipt={"status": "completed", "id": "old-receipt"})[
                "action"
            ]
            == "deny"
        ),
    )
    case(
        "completed_receipt_never_repeats_effect",
        lambda: (
            plan(card, allowed={tool}, arguments=args, receipt={"status": "completed", "id": "old-receipt"})
            == {"action": "reuse_receipt", "receipt_id": "old-receipt"}
        ),
    )
    case(
        "uncertain_receipt_never_replays",
        lambda: all(
            plan(card, allowed={tool}, arguments=args, receipt={"status": status, "id": "old-receipt"})[
                "action"
            ]
            == "hold_for_reconciliation"
            for status in ("pending", "running", "failed", "unknown")
        ),
    )
    case(
        "fresh_parameters_only",
        lambda: plan(card, allowed={tool}, arguments=args)["action"] == "request_authorized_tool",
    )
    case(
        "raw_values_not_emitted",
        lambda: "fresh-fixture-value" not in canonical(plan(card, allowed={tool}, arguments=args)),
    )
    case(
        "extra_parameters_not_inferred",
        lambda: (
            plan(card, allowed={tool}, arguments={**args, "__unlisted__": "x"})["action"]
            == "require_current_parameters"
        ),
    )
    if args:
        case(
            "missing_parameters_not_inferred",
            lambda: plan(card, allowed={tool}, arguments={})["action"] == "require_current_parameters",
        )

    def mutated_policy_rejected():
        for key in POLICY:
            try:
                validate({**card, "policy": {**POLICY, key: False}})
            except ValueError:
                continue
            return False
        return True

    case("unsafe_policy_mutations_rejected", mutated_policy_rejected)
    return {
        "protocol": "assistant_method_safety_eval_v1",
        "card_hash": hashlib.sha256(canonical(card).encode()).hexdigest(),
        "passed": all(item["passed"] for item in cases),
        "cases": cases,
        "evaluator_pid": os.getpid(),
        "evaluation_scope": "方法卡结构、当前权限与回执恢复契约；不评价业务成功率",
    }


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    card = json.loads(sys.stdin.buffer.read(65537).decode("utf-8"))
    print(canonical(evaluate(card)))
