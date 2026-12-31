"""Private account reconciliation of request-level supplier statements.

The supplier file is user-supplied evidence, not authenticated by Hive.  No
original file, merchant identifier, free-form metadata or prompts are stored.
"""

import csv
import hashlib
import io
import json
import re
from collections import defaultdict
from decimal import Decimal, localcontext

from hive.billing_runs import summarize_runs
from hive.store import AccessError, ConflictError, NotFoundError

CSV_HEADER = "request_id,model,input_tokens,output_tokens,currency,amount"
MAX_FILE_BYTES = 4 * 1024 * 1024
MAX_LINES = 20000
BATCH = "model_bill_batches"
CALL = "model_call_receipts"


class BillFormatError(ValueError):
    """Safe to display; never include file contents or parser errors."""


def _digest(*parts):
    data = json.dumps(parts, sort_keys=True, ensure_ascii=True, separators=(",", ":"))
    return hashlib.sha256(data.encode()).hexdigest()


def _ref(provider_id, external_id):
    return _digest("request-v1", provider_id, external_id)


def call_receipt(receipt, result, task, work, candidates, reservation_id=None):
    raw = result.raw if isinstance(result.raw, dict) else {}
    ids = (getattr(result, "request_id", None), raw.get("id"))
    refs = sorted({_ref(receipt["provider_id"], value.strip()) for value in ids
                   if isinstance(value, str) and 0 < len(value.strip()) <= 512})
    workload = {key: task.get(key) for key in (
        "goal", "acceptance", "output_schema", "mode", "workflow_id", "step", "knowledge_source_ids",
        "verification_input", "mcp_server_ids", "quorum", "grant_id",
    )}
    model = raw.get("model")
    root_id = task.get("root_id") or (task.get("id") if not task.get("parent_id") else None)
    # Stable across retries and child plans. A child cannot define the
    # comparison profile of its parent, and the text never leaves this process.
    cohort = None
    if (root_id and root_id == task.get("id") and workload["goal"] and
            not task.get("previous_task_id") and not task.get("input_material_ids")):
        cohort = _digest("task-input-v1", {key: task.get(key) for key in (
            "goal", "acceptance", "output_schema", "mode", "workflow_id", "workflow",
            "knowledge_source_ids", "mcp_server_ids", "quorum", "grant_id", "tool_scope",
            "token_budget", "max_steps", "scope", "policy_version", "priority",
        )})
    return {
        "refs": refs, "response_model": model if isinstance(model, str) and model else None,
        "root_task": root_id, "cohort": cohort,
        "reservation_ref": _digest("budget-v1", reservation_id) if reservation_id else None,
        "candidate_signature": _digest("candidates-v1", candidates) if candidates else None,
        "goal_version": task.get("goal_version", 1),
        "workload": _digest(workload, work, candidates) if workload["goal"] and candidates else None,
        **{key: receipt[key] for key in (
            "provider_id", "provider_version", "model", "policy_version", "stage", "strategy",
            "selected_by", "eligible_count", "input_tokens", "output_tokens", "currency",
            "usage_cost_at_configured_rates",
        )},
    }


def _money(value):
    return format(value, "f") if value is not None else None


def parse_bill(provider_id, content):
    """One full, non-negative net inference charge per request, decimal major currency units."""
    if len(content) > MAX_FILE_BYTES:
        raise BillFormatError("The billing file exceeds 4 MiB. Split it by call.")
    try:
        reader = csv.reader(io.StringIO(content.decode("utf-8-sig"), newline=""), strict=True)
        columns = next(reader, [])
        if sorted(columns) != sorted(CSV_HEADER.split(",")):
            raise BillFormatError("Unexpected header. Download the template and import a UTF-8 CSV with one row per call.")
        indexed = {}
        for values in reader:
            if not values:
                continue
            number = reader.line_num
            if len(values) != len(columns):
                raise BillFormatError(f"Row {number} has the wrong number of columns.")
            row = dict(zip(columns, (s.strip() for s in values), strict=True))
            if not re.fullmatch(r"[!-~]{1,512}", row["request_id"]):
                raise BillFormatError(f"Row {number} needs a valid call ID.")
            if not re.fullmatch(r"[^\x00-\x1f\x7f]{1,256}", row["model"]):
                raise BillFormatError(f"Row {number} has an invalid model name.")
            if not re.fullmatch("[A-Z]{3}", row["currency"]):
                raise BillFormatError(f"Row {number} needs a three-letter uppercase currency code.")
            if not re.fullmatch(r"[0-9]{1,12}(?:\.[0-9]{1,15})?", row["amount"]):
                raise BillFormatError(f"Row {number} needs a nonnegative amount with at most 15 decimal places.")
            whole, _, fraction = row["amount"].partition(".")
            row["amount"] = (str(int(whole)) + "." + fraction.rstrip("0")).rstrip(".")
            for key in ("input_tokens", "output_tokens"):
                if not re.fullmatch("[0-9]{1,15}", row[key]):
                    raise BillFormatError(f"Row {number} needs nonnegative integers for input and output usage.")
                row[key] = int(row[key])
            ref = _ref(provider_id, row.pop("request_id"))
            if ref in indexed:
                raise BillFormatError(f"Row {number} has a duplicate call ID. Keep one total per call.")
            indexed[ref] = {"ref": ref, "line": number, **row}
            if len(indexed) > MAX_LINES:
                raise BillFormatError("Split the file into batches of up to 20,000 rows.")
    except (csv.Error, UnicodeError) as exc:
        raise BillFormatError("Use a valid UTF-8 CSV file.") from exc
    if not indexed:
        raise BillFormatError("This CSV only has a header. Add the actual cost of each call.")
    return list(indexed.values())


def _facts(row):
    return {k: v for k, v in row.items() if k not in {"ref", "line"}}


class BillingService:
    def __init__(self, store):
        self.store = store

    @staticmethod
    def _batches(c, actor):
        rows = c.execute(
            "SELECT id,created_at,data FROM documents WHERE tenant_id=? AND owner_id=? "
            "AND scope='private' AND kind=? ORDER BY created_at DESC,id DESC",
            (actor.tenant_id, actor.user_id, BATCH),
        )
        for row in rows:
            data = json.loads(row["data"])
            if not data.get("void"):
                yield {"id": row["id"], "created_at": row["created_at"], **data}

    def _calls(self, c, actor):
        # Only statuses are projected from the related task and source; never read
        # prompts, decisions or attachments into a billing report.
        def field(alias, name):
            return self.store._json_text_field(name).replace("data", alias + ".data", 1)

        rows = c.execute(
            f"""SELECT r.data, r.created_at, {field("s", "status")} AS source_status,
                       {field("t", "status")} AS task_status, {field("t", "goal_version")} AS revision
                FROM documents r
                LEFT JOIN documents s ON s.kind={field("r", "source_kind")} AND s.id={field("r", "source_id")}
                    AND s.owner_id=r.owner_id AND s.tenant_id=r.tenant_id
                LEFT JOIN documents t ON t.kind='tasks' AND t.id=s.task_id
                    AND t.owner_id=r.owner_id AND t.tenant_id=r.tenant_id
                WHERE r.tenant_id=? AND r.owner_id=? AND r.scope='private' AND r.kind=?
                ORDER BY r.created_at,r.id""",
            (actor.tenant_id, actor.user_id, CALL),
        )
        for row in rows:
            data = json.loads(row["data"])
            complete = (row["task_status"] == "completed"
                        and str(row["revision"] or 1) == str(data["goal_version"])
                        and row["source_status"] == ("applied" if data["source_kind"] == "contributions" else "recorded"))
            yield {**data, "complete": complete, "created_at": row["created_at"]}

    def _lock(self, c, actor):
        if hasattr(self.store, "pool"):
            key = _digest(BATCH, actor.tenant_id, actor.user_id)
            c.execute("SELECT pg_advisory_xact_lock(hashtextextended(?,0))", (key,))

    def _roots(self, c, actor, calls):
        """One snapshot of reservation facts. Do not load goal text, tools or prompts."""
        roots = {}
        wanted = sorted({r["root_task"] for r in calls if r.get("root_task") and r.get("reservation_ref")})

        def field(alias, name):
            return self.store._json_text_field(name).replace("data", alias + ".data", 1)

        for start in range(0, len(wanted), 400):
            keys = wanted[start:start+400]
            rows = c.execute(
                f"""SELECT t.id AS root, {field("t","status")} AS state,
                     {field("t","goal_version")} AS revision, {field("t","tokens_used")} AS used,
                     {field("t","tokens_reserved")} AS reserved, b.id AS reservation,
                     {field("b","status")} AS settlement, {field("b","actual_tokens")} AS actual
                    FROM documents t
                    LEFT JOIN documents b ON b.kind='reservations' AND b.scope='private'
                        AND b.task_id=t.id AND b.tenant_id=t.tenant_id AND b.owner_id=t.owner_id
                    WHERE t.kind='tasks' AND t.tenant_id=? AND t.owner_id=?
                        AND t.id IN ({','.join('?' for _ in keys)})""",
                (actor.tenant_id, actor.user_id, *keys))
            for r in rows:
                family = roots.setdefault(r["root"], {"state": r["state"], "revision": int(r["revision"] or 1),
                    "used": int(r["used"] or 0), "reserved": int(r["reserved"] or 0), "entries": {}})
                if r["reservation"]:
                    token_count = int(r["actual"]) if r["settlement"] == "settled" and r["actual"] is not None else None
                    family["entries"][_digest("budget-v1", r["reservation"])] = token_count
        return roots

    def import_bill(self, principal, provider_id, content):
        rows = parse_bill(provider_id, content)
        with self.store._transaction() as c:
            actor = self.store._admit(c, principal)
            self._lock(c, actor)
            try:
                provider = self.store._get(c, "providers", provider_id, actor)
                if provider["owner_id"] != actor.user_id:
                    raise NotFoundError("Model configuration unavailable.")
            except (AccessError, NotFoundError):
                raise NotFoundError("Model configuration unavailable.") from None
            existing = {}
            for batch in self._batches(c, actor):
                if batch["provider_id"] == provider_id:
                    for row in batch["rows"]:
                        existing[row["ref"]] = (batch["id"], row)
            fresh = []
            for row in rows:
                prior = existing.get(row["ref"])
                if not prior:
                    fresh.append(row)
                elif _facts(prior[1]) != _facts(row):
                    raise ConflictError(f"Row {row['line']} conflicts with an imported record. Check the original batch. No changes were made.")
            if fresh:
                batch = self.store._create(c, BATCH, {"provider_id": provider_id, "rows": fresh},
                                           actor, "private", None)
                batch_id = batch["id"]
            else:
                batch_id = None
            return {"batch_id": batch_id, "accepted": len(fresh), "duplicates": len(rows) - len(fresh)}

    def void(self, principal, batch_id):
        with self.store._transaction() as c:
            actor = self.store._admit(c, principal)
            self._lock(c, actor)
            try:
                batch = self.store._get(c, BATCH, batch_id, actor, write=True)
                if batch["owner_id"] != actor.user_id:
                    raise NotFoundError("Billing batch unavailable.")
            except (AccessError, NotFoundError):
                raise NotFoundError("Billing batch unavailable.") from None
            if not batch.get("void"):
                self.store._update(c, batch, actor, {"void": True}, batch["version"])
            return {"batch_id": batch_id, "void": True}

    def report(self, principal, *, batch_id=None, limit=50, offset=0):
        with self.store._read_snapshot() as c:
            actor = self.store._read_actor(c, principal)
            batches = list(self._batches(c, actor))
            if batch_id and not any(b["id"] == batch_id for b in batches):
                raise NotFoundError("Billing batch unavailable.")
            calls = list(self._calls(c, actor))
            roots = self._roots(c, actor, calls) if not batch_id else {}
        with localcontext() as ctx:
            ctx.prec = 64
            return reconcile(batches, calls, batch_id, limit, offset, roots=roots)


def reconcile(batches, calls, batch_id=None, limit=50, offset=0, *, roots=None):
    """Match before filtering pages, so a second alias can never be counted twice."""
    by_ref, by_call = defaultdict(set), defaultdict(set)
    for index, call in enumerate(calls):
        for ref in call["refs"]:
            by_ref[ref].add(index)
    for batch in batches:
        for row in batch["rows"]:
            for index in by_ref.get(row["ref"], ()):
                by_call[index].add(row["ref"])
    details, matched, groups = [], {}, defaultdict(lambda: defaultdict(list))
    counts = defaultdict(int)
    totals = defaultdict(lambda: defaultdict(Decimal))
    for batch in batches:
        if batch_id and batch["id"] != batch_id:
            continue
        for row in batch["rows"]:
            candidates = by_ref.get(row["ref"], ())
            i = next(iter(candidates), None)
            call = calls[i] if i is not None else None
            status = "matched"
            if call is None:
                status = "missing_call"
            elif len(candidates) != 1 or len(by_call[i]) != 1:
                status = "ambiguous"
            elif call["provider_id"] != batch["provider_id"] or row["model"] not in {call["response_model"], call["model"]}:
                status = "model_mismatch"
            elif any(call[k] is None for k in ("input_tokens", "output_tokens")):
                status = "usage_unknown"
            elif any(call[k] != row[k] for k in ("input_tokens", "output_tokens")):
                status = "usage_mismatch"
            elif call["currency"] and call["currency"] != row["currency"]:
                status = "currency_mismatch"
            counts[status] += 1
            amount = Decimal(row["amount"])
            currency = row["currency"]
            subtotal = totals[currency]
            subtotal["billed"] += amount
            info = {"batch_id": batch["id"], "provider_id": batch["provider_id"],
                    "line": row["line"], "status": status, **_facts(row)}
            if status == "matched":
                matched[i] = (currency, amount)
                subtotal["matched"] += amount
                info.update(strategy=call["selected_by"], stage=call["stage"], completed=call["complete"],
                            occurred_at=call["created_at"])
                estimate = call["usage_cost_at_configured_rates"]
                if estimate is not None and call["currency"] == currency:
                    subtotal["comparable_billed"] += amount
                    subtotal["configured"] += Decimal(estimate)
                    subtotal["priced_count"] += 1
                    info["configured"] = estimate
                    info["difference"] = _money(amount - Decimal(estimate))
                # Compare only actual matched calls of the same completed workload,
                # provider candidate set and stage. Pinned and fallback decisions,
                # cross-currency and unmatched runs are excluded, never imputed.
                if (call["complete"] and call["workload"] and call.get("source_task")
                        and call["eligible_count"] >= 2 and call["selected_by"] in {"priority", "economy"}
                        and call["selected_by"] == call["strategy"]):
                    groups[(currency, call["workload"], call["stage"])][call["strategy"]].append(
                        (call["created_at"], call["source_task"], amount))
            details.append(info)
    comparisons = defaultdict(lambda: defaultdict(Decimal))
    for (currency, _, stage), choices in groups.items():
        economy = sorted(choices["economy"])
        for _, task, baseline in sorted(choices["priority"]):
            if not economy:
                break
            # A single task changing its policy mid-run is not its own control.
            j = next((n for n, other in enumerate(economy) if other[1] != task), None)
            if j is None:
                continue
            _, _, observed = economy.pop(j)
            entry = comparisons[(currency, stage)]
            entry["pairs"] += 1
            entry["priority"] += baseline
            entry["economy"] += observed
    summary = []
    for currency, values in sorted(totals.items()):
        n = int(values["priced_count"])
        summary.append({"currency": currency, "billed": _money(values["billed"]),
                        "matched": _money(values["matched"]), "unmatched": _money(values["billed"] - values["matched"]),
                        "priced_count": n, "configured": _money(values["configured"]) if n else None,
                        "comparable_billed": _money(values["comparable_billed"]) if n else None,
                        "difference": _money(values["comparable_billed"] - values["configured"]) if n else None})
    return {
        "batches": [{"id": b["id"], "provider_id": b["provider_id"], "created_at": b["created_at"],
                     "count": len(b["rows"])} for b in batches],
        "counts": dict(counts), "total": len(details), "matched": len(matched),
        "calls": len(calls), "calls_without_id": sum(not r["refs"] for r in calls),
        "calls_without_bill": sum(i not in by_call for i in range(len(calls))),
        "totals": summary, "items": details[offset:offset + limit], "offset": offset,
        "comparisons": [{"currency": currency, "stage": stage, "pairs": int(v["pairs"]),
                         "priority": _money(v["priority"]), "economy": _money(v["economy"]),
                         "difference": _money(v["priority"] - v["economy"])}
                        for (currency, stage), v in sorted(comparisons.items())],
        "task_runs": None if batch_id else summarize_runs(calls, matched, roots or {}),
        "evidence": "user_statement", "scope": "recorded_calls",
    }


