"""Whole-run comparisons across independently completed, separately billed tasks.

Calls can span many invoices or child workers. Match the complete private
reservation ledger first. Do not infer fees for failed or lost model responses,
old receipts without reservation IDs, or use one call as a proxy for a run.
"""
from collections import Counter, defaultdict
from decimal import Decimal


def _inspect(root_id, entries, charges, state):
    if not state or state["state"] != "completed":
        return "not_completed"
    if state["revision"] != 1 or any(r.get("goal_version") != 1 for _, r in entries):
        return "revision_changed"
    reservations = state["entries"]
    if state["reserved"] or any(v is None for v in reservations.values()):
        return "settlement_gap"
    if (len(entries) != len(reservations)
            or {r["reservation_ref"] for _, r in entries} != set(reservations)):
        return "receipt_gap"
    if any(i not in charges for i, _ in entries):
        return "statement_gap"
    if state["used"] != sum(reservations.values()) or any(
            r["input_tokens"] is None or r["output_tokens"] is None
            or reservations[r["reservation_ref"]] != r["input_tokens"] + r["output_tokens"]
            for _, r in entries):
        return "usage_gap"
    currencies = {charges[i][0] for i, _ in entries}
    if len(currencies) != 1:
        return "multiple_currencies"
    choices = {r["selected_by"] for _, r in entries}
    if len(choices) != 1 or not choices <= {"priority", "economy"} or any(
            r["eligible_count"] < 2 or r["selected_by"] != r["strategy"] for _, r in entries):
        return "mixed_routing"
    cohorts = {r.get("cohort") for _, r in entries if r.get("source_task") == root_id}
    if len(cohorts) != 1 or None in cohorts:
        return "profile_gap"
    by_stage = defaultdict(set)
    for _, row in entries:
        by_stage[row["stage"]].add(row.get("candidate_signature"))
    if "work" not in by_stage or any(len(values) != 1 or None in values for values in by_stage.values()):
        return "candidate_changed"
    # Compare the same eligible model/version/token-limit sets per stage.
    # Call counts may differ: the cost of extra iterations must not disappear.
    profile = tuple(sorted((stage, next(iter(values))) for stage, values in by_stage.items()))
    key = next(iter(currencies)), next(iter(cohorts)), profile
    billed = sum((charges[i][1] for i, _ in entries), Decimal())
    first = min(c["created_at"] for _, c in entries)
    return key, next(iter(choices)), (first, root_id, billed, len(entries))


def summarize_runs(calls, charges, roots):
    """Expose only aggregates. Exclusions are disjoint and count each family once."""
    families, legacy = defaultdict(list), 0
    for i, call in enumerate(calls):
        if not call.get("root_task") or not call.get("reservation_ref"):
            legacy += 1
            continue
        families[call["root_task"]].append((i, call))
    excluded = Counter()
    groups = defaultdict(lambda: defaultdict(list))
    for root_id, entries in families.items():
        result = _inspect(root_id, entries, charges, roots.get(root_id))
        if isinstance(result, str):
            excluded[result] += 1
            continue
        key, strategy, metrics = result
        groups[key][strategy].append(metrics)
    totals = {}
    for (currency, _, _), runs in groups.items():
        # FIFO, independently by cohort. No self-matching, re-use or selection
        # by outcome. A later statement import recomputes pairings.
        for control, observed in zip(sorted(runs["priority"]), sorted(runs["economy"])):
            row = totals.setdefault(currency, {"currency": currency, "pairs": 0,
                "priority": Decimal(), "economy": Decimal(), "priority_calls": 0, "economy_calls": 0,
                "cheaper": 0, "equal": 0, "costlier": 0})
            row["pairs"] += 1
            row["priority"] += control[2]
            row["economy"] += observed[2]
            row["priority_calls"] += control[3]
            row["economy_calls"] += observed[3]
            row["cheaper" if control[2] > observed[2] else "costlier" if control[2] < observed[2] else "equal"] += 1
    comparisons = []
    for currency in sorted(totals):
        row = totals[currency]
        row["difference"] = row["priority"] - row["economy"]
        comparisons.append({k: format(v, "f") if isinstance(v, Decimal) else v for k, v in row.items()})
    eligible = len(families) - sum(excluded.values())
    paired = sum(2 * r["pairs"] for r in comparisons)
    return {"coverage": {"total": len(families), "eligible": eligible,
                         "paired": paired, "unpaired": eligible - paired,
                         "exclusions": dict(sorted(excluded.items())), "legacy_calls": legacy},
            "comparisons": comparisons}

