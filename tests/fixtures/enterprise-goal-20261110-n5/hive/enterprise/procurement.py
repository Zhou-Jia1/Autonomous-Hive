"""Procurement budget reservations and posted receipts, without external accounting.

All changes use the existing durable document adapter. The approved budget or purchase
row serializes aggregate checks; explicit column projections avoid locking unrelated
rows when computing totals on PostgreSQL. Domain locks prevent later editing of facts
that have already participated in these ledgers.
"""

from __future__ import annotations

import math
from datetime import date
from decimal import Decimal, InvalidOperation, localcontext

from fastapi import Depends, Query
from pydantic import Field, field_validator

from hive.enterprise.decimal_values import decimal_value
from hive.enterprise.records import Contract, RecordService, current_user, lock_key, stable_id
from hive.store import AccessError, ConflictError, NotFoundError, utc_now

RECORDS = "enterprise_records"
RESERVATIONS = "enterprise_budget_reservations"
POSTINGS = "enterprise_receipt_postings"
COMMANDS = "enterprise_procurement_commands"
COLUMNS = "kind,id,tenant_id,owner_id,scope,task_id,data,version,created_at,updated_at"


class Reserve(Contract):
    version: int = Field(ge=1)
    budget_record_id: str = Field(min_length=1, max_length=100)
    idempotency_key: str = Field(min_length=1, max_length=160)


class Release(Contract):
    version: int = Field(ge=1)
    idempotency_key: str = Field(min_length=1, max_length=160)
    reason: str = Field(min_length=1, max_length=2000)

    @field_validator("reason")
    @classmethod
    def meaningful(cls, value):
        if not value.strip():
            raise ValueError("释放原因不能为空白。")
        return value.strip()


class PostReceipt(Contract):
    version: int = Field(ge=1)
    idempotency_key: str = Field(min_length=1, max_length=160)


def number(value, label, *, currency=None, positive=False):
    try:
        if isinstance(value, str):
            result = decimal_value(value)
        elif isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
            raise ValueError()
        else:
            # Historical number snapshots remain readable at their original
            # JSON value; converting a rounded float cannot recover lost digits.
            result = Decimal(str(value))
    except (ValueError, OverflowError, InvalidOperation) as error:
        raise ValueError(f"{label}须为有限数字。") from error
    if result < 0 or (positive and result <= 0):
        raise ValueError(f"{label}须为{'正数' if positive else '非负数'}。")
    scale = 0 if currency == "JPY" else 2
    if currency is not None and result.as_tuple().exponent < -scale:
        raise ValueError(f"{label}在{currency}下最多允许{scale}位小数。")
    return result


def exact_sum(values):
    values = list(values)
    if not values:
        return Decimal(0)
    lowest = min(value.as_tuple().exponent for value in values)
    highest = max(value.adjusted() for value in values)
    with localcontext() as context:
        context.prec = max(28, highest - lowest + len(str(len(values))) + 4)
        return sum(values, Decimal(0))


def rendered(value):
    text = format(value, "f")
    return (text.rstrip("0").rstrip(".") if "." in text else text) or "0"


class ProcurementService:
    def __init__(self, store):
        self.store = store
        self.records = RecordService(store)

    def _effects(self):
        from hive.enterprise.procurement_effects import ProcurementEffects
        return ProcurementEffects(self.store)

    def _rows(self, connection, kind, tenant_id, field, value):
        rows = connection.execute(
            f"SELECT {COLUMNS} FROM documents WHERE kind=? AND tenant_id=? AND "
            + self.store._json_field(field) + "=? ORDER BY created_at,id",
            (kind, tenant_id, self.store._query_argument(value, True)),
        )
        return [self.store._document(row) for row in rows]

    def _snapshot(self, user, record_id):
        with self.store._connect() as connection:
            return self.store._get(connection, RECORDS, record_id, user)

    def _locked_records(self, connection, user, ids, write_id, also_write=()):
        writable = {write_id, *also_write}
        records = {
            record_id: self.store._get(connection, RECORDS, record_id, user, write=record_id in writable)
            for record_id in sorted(set(ids))
        }
        for record_id, record in records.items():
            self.records.policy.require(connection, user, record, "domain" if record_id in writable else "read", full=True)
        return records

    def _lock_command(self, connection, user, action, key):
        command_id = stable_id(user.tenant_id, "procurement-command", action, key)
        lock_key(self.store, connection, command_id)
        return command_id

    def _command(self, connection, command_id, user, fingerprint):
        row = connection.execute(
            f"SELECT {COLUMNS} FROM documents WHERE kind=? AND id=? AND tenant_id=?",
            (COMMANDS, command_id, user.tenant_id),
        ).fetchone()
        if row is None:
            return None
        command = self.store._document(row)
        if command["fingerprint"] != fingerprint:
            raise ConflictError("幂等键已用于不同的采购操作请求。")
        return command

    def _save_command(self, connection, user, record, command_id, fingerprint, action, result_id):
        return self.store._create(connection, COMMANDS, {
            "fingerprint": fingerprint, "action": action, "record_id": record["id"], "result_id": result_id,
        }, user, record["scope"], None, command_id)

    @staticmethod
    def _kind(record, expected):
        if record.get("object_key") != expected:
            raise ValueError("此操作不适用于当前业务对象。")

    @staticmethod
    def _version(record, version):
        if record["version"] != version:
            raise ConflictError("业务记录版本已变化，请刷新后再操作。")

    @staticmethod
    def _currency(record):
        currency = record.get("values", {}).get("currency")
        if currency not in {"CNY", "USD", "EUR", "HKD", "JPY"}:
            raise ValueError("需要明确有效币种，不能自动猜测或转换。")
        return currency

    @staticmethod
    def _reference(source, target, *, same_scope=False):
        if source["scope"] == "team" and target["scope"] != "team":
            raise AccessError("团队业务记录不能引用私有业务资料。")
        if same_scope and source["scope"] != target["scope"]:
            raise AccessError("采购验收和采购申请须具有相同可见范围。")
        if source["scope"] == target["scope"] == "private" and source["owner_id"] != target["owner_id"]:
            raise AccessError("私有业务资料须属于同一记录所有者。")

    def _ledger(self, connection, kind, record_id, user):
        row = connection.execute(
            f"SELECT {COLUMNS} FROM documents WHERE kind=? AND id=? AND tenant_id=?",
            (kind, record_id, user.tenant_id),
        ).fetchone()
        if row is None:
            raise NotFoundError("采购占用或验收登记不存在。")
        return self.store._document(row)

    @staticmethod
    def _reservation_view(reservation):
        return {key: reservation.get(key) for key in (
            "id", "purchase_id", "budget_record_id", "amount", "currency", "status", "reserved_at",
            "released_at", "release_reason", "source_kind",
        ) if key in reservation}

    @staticmethod
    def _posting_view(posting):
        return {key: posting[key] for key in (
            "id", "receipt_id", "purchase_id", "accepted_quantity", "rejected_quantity", "received_date",
            "status", "posted_at",
        )}

    def _can_read(self, connection, user, record_id):
        row = connection.execute(
            f"SELECT {COLUMNS} FROM documents WHERE kind=? AND id=? AND tenant_id=?",
            (RECORDS, record_id, user.tenant_id),
        ).fetchone()
        if row is None:
            return None
        record = self.store._document(row)
        if not (self.store._readable(record, user) and self.store._parent_readable(connection, record, user)):
            return None
        try:
            self.records.policy.require(connection, user, record, "read", full=True)
        except AccessError:
            return None
        return record

    def _budget_state(self, connection, user, budget):
        """Internal aggregate only; never return this structure from an API."""
        currency = self._currency(budget)
        planned = number(budget.get("values", {}).get("planned_amount"), "预算金额", currency=currency)
        entries = [r for r in self._rows(connection, RESERVATIONS, user.tenant_id, "budget_record_id", budget["id"])
                   if r["status"] == "active"]
        # Project allocations already cover their explicitly assigned purchase
        # commitments. Their immutable original amounts remain in the ledger.
        projects = {r["purchase_id"] for r in entries if r.get("source_kind") == "project_allocation"}
        entries = [r for r in entries if r.get("source_kind") == "project_allocation" or r.get("parent_project_id") not in projects]
        total = exact_sum(Decimal(entry["amount"]) for entry in entries)
        return {"currency": currency, "planned": planned, "reserved": total,
                "available": exact_sum([planned, total.copy_negate()]), "entries": entries}

    def _budget_summary(self, connection, user, budget):
        state = self._budget_state(connection, user, budget)
        visible = []
        for entry in state["entries"]:
            if self._can_read(connection, user, entry["purchase_id"]) is None:
                continue
            if entry.get("source_kind") == "project_allocation":
                if self._can_read(connection, user, entry["baseline_record_id"]) is None:
                    continue
            else:
                try:
                    self._effects().effective_purchase(connection, user, self._can_read(connection, user, entry["purchase_id"]))
                    if any(self._can_read(connection, user, identifier) is None for identifier in
                           self._effects().operation_reference_ids(connection, user, entry["purchase_id"])):
                        continue
                except (AccessError, NotFoundError, ConflictError):
                    continue
            visible.append(self._reservation_view(entry))
        # Budget ownership grants aggregate control of this funding envelope;
        # it does not grant access to the individual private purchase details.
        full = budget["owner_id"] == user.user_id or user.role == "admin"
        visible_total = exact_sum(Decimal(entry["amount"]) for entry in visible)
        return {
            "kind": "budget", "record_id": budget["id"], "version": budget["version"],
            "currency": state["currency"], "planned_amount": rendered(state["planned"]),
            "balance_visibility": "full" if full else "visible_reservations",
            "reserved_amount": rendered(state["reserved"]) if full else None,
            "available_amount": rendered(state["available"]) if full else None,
            "visible_reserved_amount": rendered(visible_total),
            "visible_reservation_count": len(visible),
            "reservation_count": len(state["entries"]) if full else len(visible), "reservations": visible,
        }

    def _purchase_summary(self, connection, user, purchase):
        currency = self._currency(purchase)
        entries = self._rows(connection, POSTINGS, user.tenant_id, "purchase_id", purchase["id"])
        visible = [entry for entry in entries if self._can_read(connection, user, entry["receipt_id"]) is not None]
        full = len(visible) == len(entries)
        effects = self._effects()
        effective = None
        try:
            effective = effects.effective_purchase(connection, user, purchase)
            returned = effects.returned_quantity(connection, user, purchase["id"])
            full = full and all(self._can_read(connection, user, identifier) is not None
                                for identifier in effects.operation_reference_ids(connection, user, purchase["id"]))
        except (AccessError, NotFoundError, ConflictError):
            full, returned = False, None
        ordered = number(effective["quantity"], "生效采购数量") if effective else None
        accepted = exact_sum(Decimal(entry["accepted_quantity"]) for entry in entries) if full else None
        rejected = exact_sum(Decimal(entry["rejected_quantity"]) for entry in entries) if full else None
        net = exact_sum([accepted, returned.copy_negate()]) if full else None
        receipt_allowed = bool(full and effective and effective["state"] != "terminated")
        result = {
            "kind": "purchase", "record_id": purchase["id"], "version": purchase["version"], "currency": currency,
            "unit": purchase.get("values", {}).get("unit", ""), "ordered_quantity": rendered(ordered) if full else None,
            "original_ordered_quantity": rendered(number(purchase["values"].get("quantity"), "原采购数量", positive=True)),
            "original_budget": purchase["values"].get("budget"), "effective": effective if full else None,
            "accepted_quantity": rendered(accepted) if full else None,
            "gross_accepted_quantity": rendered(accepted) if full else None,
            "returned_quantity": rendered(returned) if full else None, "net_accepted_quantity": rendered(net) if full else None,
            "rejected_quantity": rendered(rejected) if full else None,
            "remaining_quantity": rendered(exact_sum([ordered, net.copy_negate()])) if receipt_allowed else "0" if full else None,
            "totals_visibility": "full" if full else "restricted", "receipt_allowed": receipt_allowed,
            "postings": [self._posting_view(entry) for entry in visible],
            "reservation": None,
        }
        from hive.enterprise.procurement_allocation_effects import AllocationEffects

        result["allocation_managed"] = AllocationEffects(self.store).head(connection, user, purchase["id"]) is not None
        if result["allocation_managed"]:
            result["receipt_route_reason"] = "原需求已纳入分配，请从执行批次统一办理收货。"
        reservation_id = purchase.get("domain_locks", {}).get("budget_reservation")
        if reservation_id and full:
            reservation = self._ledger(connection, RESERVATIONS, reservation_id, user)
            if reservation["purchase_id"] != purchase["id"]:
                raise ConflictError("采购记录和预算占用引用不一致。")
            result["reservation"] = self._reservation_view(reservation)
            budget = self._can_read(connection, user, reservation["budget_record_id"])
            if budget:
                result["budget_summary"] = self._budget_summary(connection, user, budget)
            else:
                result["reservation"].pop("budget_record_id", None)
        return result

    def summary(self, user, record_id):
        with self.store._read_snapshot() as connection:
            user = current_user(self.store, connection, user)
            record = self.store._get(connection, RECORDS, record_id, user)
            self.records.policy.require(connection, user, record, "read", full=True)
            self.records._require_procurement_operation_refs(connection, user, record)
            if record.get("object_key") == "budget_plan":
                return self._budget_summary(connection, user, record)
            if record.get("object_key") == "purchase_request":
                return self._purchase_summary(connection, user, record)
            if record.get("object_key") != "purchase_receipt":
                raise ValueError("此业务对象没有采购汇总。")
            result = {"kind": "receipt", "record_id": record["id"], "version": record["version"], "posting": None}
            posting_id = record.get("domain_locks", {}).get("receipt_posting")
            if posting_id:
                result["posting"] = self._posting_view(self._ledger(connection, POSTINGS, posting_id, user))
            purchase_id = record.get("values", {}).get("request_id")
            if purchase_id:
                purchase = self.store._get(connection, RECORDS, purchase_id, user)
                self.records.policy.require(connection, user, purchase, "read", full=True)
                self._kind(purchase, "purchase_request")
                self._reference(record, purchase, same_scope=True)
                result["purchase_id"] = purchase_id
                result["purchase_summary"] = self._purchase_summary(connection, user, purchase)
            return result

    def command_status(self, user, record_id, action, idempotency_key):
        action = "post-receipt" if action == "post" else action
        if action not in {"reserve", "release", "post-receipt"} or not idempotency_key.strip() or len(idempotency_key) > 160:
            raise ValueError("请选择有效采购命令和原请求标识。")
        with self.store._read_snapshot() as connection:
            user = current_user(self.store, connection, user)
            record = self.store._get(connection, RECORDS, record_id, user)
            self.records.policy.require(connection, user, record, "read", full=True)
            command_id = stable_id(user.tenant_id, "procurement-command", action, idempotency_key)
            try:
                command = self._ledger(connection, COMMANDS, command_id, user)
            except NotFoundError:
                return {"found": False}
            source = self.store._get(connection, RECORDS, command["record_id"], user)
            self.records.policy.require(connection, user, source, "read", full=True)
            purchase_id = source["values"].get("request_id") if action == "post-receipt" else source["id"]
            if record_id not in {source["id"], purchase_id}:
                raise ConflictError("原命令属于其他采购来源。")
            purchase = self.store._get(connection, RECORDS, purchase_id, user)
            self.records.policy.require(connection, user, purchase, "read", full=True)
            self._effects().operation_reference_ids(connection, user, purchase_id)
            if action == "post-receipt":
                entry = self._ledger(connection, POSTINGS, command["result_id"], user)
                result = {"posting": self._posting_view(entry), "receipt": source}
            else:
                entry = self._ledger(connection, RESERVATIONS, command["result_id"], user)
                budget = self.store._get(connection, RECORDS, entry["budget_record_id"], user)
                self.records.policy.require(connection, user, budget, "read", full=True)
                result = {"reservation": self._reservation_view(entry)}
            return {"found": True, **result, "purchase": purchase,
                    "summary": self._purchase_summary(connection, user, purchase), "replayed": True}

    def _update_lock(self, connection, user, record, name, ledger_id, action):
        locks = dict(record.get("domain_locks", {}))
        if ledger_id is None:
            locks.pop(name, None)
        else:
            locks[name] = ledger_id
        record = self.store._update(connection, record, user, {"domain_locks": locks}, record["version"])
        self.records._revision(connection, user, record, action)
        return record

    def reserve(self, user, purchase_id, request):
        body = request if isinstance(request, Reserve) else Reserve.model_validate(request)
        fingerprint = stable_id("reserve", purchase_id, body.model_dump())
        with self.store._transaction() as connection:
            from hive.enterprise.lifecycle import membership_guard

            membership_guard(self.store, connection, user.tenant_id)
            user = current_user(self.store, connection, user)
            command_id = self._lock_command(connection, user, "reserve", body.idempotency_key)
            records = self._locked_records(connection, user, [purchase_id, body.budget_record_id], purchase_id)
            purchase, budget = records[purchase_id], records[body.budget_record_id]
            self._kind(purchase, "purchase_request")
            self._kind(budget, "budget_plan")
            self._reference(purchase, budget)
            self._effects().operation_reference_ids(connection, user, purchase_id)
            command = self._command(connection, command_id, user, fingerprint)
            if command:
                entry = self._ledger(connection, RESERVATIONS, command["result_id"], user)
                return {"reservation": self._reservation_view(entry), "purchase": purchase,
                        "summary": self._purchase_summary(connection, user, purchase), "replayed": True}
            self._version(purchase, body.version)
            if budget.get("status") != "approved" or budget.get("active_process_id"):
                raise ConflictError("预算计划须完成审批后才能占用。")
            if purchase.get("active_process_id") or purchase.get("status") not in {"draft", "rejected", "approved"}:
                raise ConflictError("采购记录当前状态不能变更预算占用。")
            if purchase.get("domain_locks", {}).get("budget_reservation"):
                raise ConflictError("此采购已有预算占用，不能重复占用。")
            currency = self._currency(purchase)
            if currency != self._currency(budget):
                raise ValueError("采购与预算币种不同，不能自动换算占用。")
            effective = self._effects().effective_purchase(connection, user, purchase)
            amount = number(effective["budget"], "采购生效预算金额", currency=currency)
            state = self._budget_state(connection, user, budget)
            if amount > state["available"]:
                raise ConflictError("预算剩余额度不足。")
            entry_id = stable_id(user.tenant_id, "budget-reservation", command_id)
            entry = self.store._create(connection, RESERVATIONS, {
                "purchase_id": purchase_id, "budget_record_id": budget["id"], "amount": rendered(amount),
                "currency": currency, "status": "active", "reserved_at": utc_now(),
                "purchase_version": purchase["version"], "budget_version": budget["version"],
            }, user, purchase["scope"], None, entry_id)
            purchase = self._update_lock(connection, user, purchase, "budget_reservation", entry_id, "budget_reserved")
            budget_reservations = dict(budget.get("domain_locks", {}).get("budget_reservations", {}))
            budget_reservations[entry_id] = True
            self._update_lock(connection, user, budget, "budget_reservations", budget_reservations, "budget_reserved")
            self._save_command(connection, user, purchase, command_id, fingerprint, "reserve", entry_id)
            return {"reservation": self._reservation_view(entry), "purchase": purchase,
                    "summary": self._purchase_summary(connection, user, purchase), "replayed": False}

    def release(self, user, purchase_id, request):
        body = request if isinstance(request, Release) else Release.model_validate(request)
        snapshot = self._snapshot(user, purchase_id)
        fingerprint = stable_id("release", purchase_id, body.model_dump())
        with self.store._transaction() as connection:
            from hive.enterprise.lifecycle import membership_guard

            membership_guard(self.store, connection, user.tenant_id)
            user = current_user(self.store, connection, user)
            command_id = self._lock_command(connection, user, "release", body.idempotency_key)
            # Determine lock targets with an explicit read projection. Revalidate the
            # active pointer once all business rows have been acquired in ID order.
            reservation_id = snapshot.get("domain_locks", {}).get("budget_reservation")
            reference = self._ledger(connection, RESERVATIONS, reservation_id, user) if reservation_id else None
            record_ids = [purchase_id, reference["budget_record_id"]] if reference else [purchase_id]
            records = self._locked_records(connection, user, record_ids, purchase_id)
            purchase = records[purchase_id]
            self._kind(purchase, "purchase_request")
            self._effects().operation_reference_ids(connection, user, purchase_id)
            command = self._command(connection, command_id, user, fingerprint)
            if command:
                entry = self._ledger(connection, RESERVATIONS, command["result_id"], user)
                return {"reservation": self._reservation_view(entry), "purchase": purchase,
                        "summary": self._purchase_summary(connection, user, purchase), "replayed": True}
            self._version(purchase, body.version)
            if purchase.get("active_process_id") or purchase.get("status") not in {"draft", "rejected"}:
                raise ConflictError("只有无活动流程的草稿或驳回采购可释放预算。")
            if self._effects().effective_purchase(connection, user, purchase).get("change_id"):
                raise ConflictError("已有批准变更的采购须通过新的批准变更终止承诺。")
            if not reference or purchase.get("domain_locks", {}).get("budget_reservation") != reservation_id:
                raise ConflictError("采购预算占用不存在或已变化，请刷新。")
            entry = self._ledger(connection, RESERVATIONS, reservation_id, user)
            if entry["purchase_id"] != purchase_id or entry["status"] != "active":
                raise ConflictError("采购预算占用已释放或不匹配。")
            budget = records[entry["budget_record_id"]]
            self._kind(budget, "budget_plan")
            self._reference(purchase, budget)
            entry = self.store._update(connection, entry, user, {
                "status": "released", "released_at": utc_now(), "release_reason": body.reason,
            }, entry["version"])
            purchase = self._update_lock(connection, user, purchase, "budget_reservation", None, "budget_released")
            budget_reservations = dict(budget.get("domain_locks", {}).get("budget_reservations", {}))
            budget_reservations.pop(entry["id"], None)
            self._update_lock(
                connection, user, budget, "budget_reservations", budget_reservations or None, "budget_released"
            )
            self._save_command(connection, user, purchase, command_id, fingerprint, "release", entry["id"])
            return {"reservation": self._reservation_view(entry), "purchase": purchase,
                    "summary": self._purchase_summary(connection, user, purchase), "replayed": False}

    def _post_receipt_locked(self, connection, user, receipt, purchase, *, locked_records, allocation_context=None):
        """Post into the caller's transaction without opening another connection.

        The caller owns current membership, sorted project/record locks, version
        checks, command recovery and allocation coverage authorization. A batch
        caller must attest each original receipt's actual approval and file.
        This kernel maintains the shared original-demand quantity constraints.
        """
        receipt_id, purchase_id = receipt["id"], purchase["id"]
        self._kind(receipt, "purchase_receipt")
        self._kind(purchase, "purchase_request")
        self._reference(receipt, purchase, same_scope=True)
        if allocation_context is not None and (
                not isinstance(allocation_context, dict)
                or not all(isinstance(allocation_context.get(key), str) and allocation_context[key]
                           for key in ("batch_id", "allocation_id", "order_line_id"))):
            raise ValueError("批次收货必须提供明确的分配与订单行关联。")
        if receipt.get("values", {}).get("request_id") != purchase_id:
            raise ConflictError("验收关联采购已变化，请刷新后操作。")
        if any(record.get("status") != "approved" or record.get("active_process_id")
               for record in (receipt, purchase)):
            raise ConflictError("采购申请与验收记录均须完成审批后才能登记验收。")
        if receipt.get("domain_locks", {}).get("receipt_posting"):
            raise ConflictError("此验收已经登记，不能重复计数。")
        accepted = number(receipt["values"].get("accepted_quantity"), "合格数量")
        rejected = number(receipt["values"].get("rejected_quantity", 0), "不合格数量")
        if exact_sum([accepted, rejected]) <= 0:
            raise ValueError("合格与不合格数量不能全部为零。")
        received = receipt["values"].get("received_date")
        try:
            if not isinstance(received, str) or len(received) != 10:
                raise ValueError()
            date.fromisoformat(received)
        except ValueError as error:
            raise ValueError("验收日期须为有效日期（YYYY-MM-DD）。") from error
        evidence = receipt["values"].get("evidence")
        if not isinstance(evidence, str) or not evidence.strip():
            raise ValueError("验收登记须提供实际验收依据。")
        summary = self._purchase_summary(connection, user, purchase)
        if summary["totals_visibility"] != "full":
            raise AccessError("当前不能完整核对净验收及退货、变更来源。")
        if not summary["receipt_allowed"]:
            raise ConflictError("采购已批准终止，须先批准新的采购变更才能继续补验。")
        if not self._effects().operation_reference_ids(connection, user, purchase_id) <= set(locked_records):
            raise ConflictError("采购有效来源发生并发变化，请刷新后按原命令核对。")
        if accepted > Decimal(summary["remaining_quantity"]):
            raise ConflictError("累计合格验收数量不能超过采购数量。")
        posting_id = stable_id(user.tenant_id, "receipt-posting", receipt_id)
        posting = self.store._create(connection, POSTINGS, {
            "receipt_id": receipt_id, "purchase_id": purchase_id,
            "accepted_quantity": rendered(accepted), "rejected_quantity": rendered(rejected),
            "received_date": received, "evidence": evidence, "status": "posted", "posted_at": utc_now(),
            "receipt_version": receipt["version"], "purchase_version": purchase["version"],
            "unit": purchase.get("values", {}).get("unit", ""),
        }, user, receipt["scope"], None, posting_id)
        receipt = self._update_lock(connection, user, receipt, "receipt_posting", posting_id, "receipt_posted")
        locked_records[receipt_id] = receipt
        return posting

    def post_receipt(self, user, receipt_id, request):
        body = request if isinstance(request, PostReceipt) else PostReceipt.model_validate(request)
        snapshot = self._snapshot(user, receipt_id)
        purchase_id = snapshot.get("values", {}).get("request_id")
        if not isinstance(purchase_id, str) or not purchase_id:
            raise ValueError("验收记录需要明确关联采购申请。")
        fingerprint = stable_id("post-receipt", receipt_id, body.model_dump())
        with self.store._transaction() as connection:
            from hive.enterprise.lifecycle import membership_guard

            membership_guard(self.store, connection, user.tenant_id)
            user = current_user(self.store, connection, user)
            command_id = self._lock_command(connection, user, "post-receipt", body.idempotency_key)
            extra = self._effects().operation_reference_ids(connection, user, purchase_id)
            from hive.enterprise.procurement_allocation_effects import AllocationEffects

            allocation = AllocationEffects(self.store)
            existing = connection.execute("SELECT id FROM documents WHERE kind=? AND id=? AND tenant_id=?",
                                          (COMMANDS, command_id, user.tenant_id)).fetchone()
            bound = allocation.is_bound_receipt(connection, user, receipt_id)
            managed = allocation.head(connection, user, purchase_id) is not None
            if not existing and (managed or bound):
                extra |= allocation.context(connection, user, origin_ids=[purchase_id], source_ids=[receipt_id])
                records = allocation.lock(connection, user, {receipt_id, purchase_id, *extra},
                                          {receipt_id, purchase_id}, [purchase_id])
            else:
                records = self._locked_records(connection, user, {receipt_id, purchase_id, *extra}, receipt_id, [purchase_id])
            receipt, purchase = records[receipt_id], records[purchase_id]
            self._kind(receipt, "purchase_receipt")
            self._kind(purchase, "purchase_request")
            self._reference(receipt, purchase, same_scope=True)
            command = self._command(connection, command_id, user, fingerprint)
            if command:
                posting = self._ledger(connection, POSTINGS, command["result_id"], user)
                return {"posting": self._posting_view(posting), "receipt": receipt, "purchase": purchase,
                        "summary": self._purchase_summary(connection, user, purchase), "replayed": True}
            self._version(receipt, body.version)
            if bound:
                raise ConflictError("本验收属于实际采购批次，请从批次入口统一核对并原子登记全部行。")
            allocation.require_unmanaged(connection, user, purchase_id)
            posting = self._post_receipt_locked(connection, user, receipt, purchase, locked_records=records)
            posting_id = posting["id"]
            receipt = records[receipt_id]
            self._save_command(connection, user, receipt, command_id, fingerprint, "post-receipt", posting_id)
            return {"posting": self._posting_view(posting), "receipt": receipt, "purchase": purchase,
                    "summary": self._purchase_summary(connection, user, purchase), "replayed": False}


def install_procurement_routes(app, store, principal):
    service = ProcurementService(store)

    @app.get("/api/enterprise/procurement/summary")
    def summary(record_id: str = Query(min_length=1, max_length=100), user=Depends(principal)):
        return service.summary(user, record_id)

    @app.get("/api/enterprise/procurement/command-status")
    def command_status(record_id: str, action: str, idempotency_key: str = Query(min_length=1, max_length=160), user=Depends(principal)):
        return service.command_status(user, record_id, action, idempotency_key)

    @app.post("/api/enterprise/procurement/{purchase_id}/reserve")
    def reserve(purchase_id: str, body: Reserve, user=Depends(principal)):
        return service.reserve(user, purchase_id, body)

    @app.post("/api/enterprise/procurement/{purchase_id}/release")
    def release(purchase_id: str, body: Release, user=Depends(principal)):
        return service.release(user, purchase_id, body)

    @app.post("/api/enterprise/procurement/receipts/{receipt_id}/post")
    def post(receipt_id: str, body: PostReceipt, user=Depends(principal)):
        return service.post_receipt(user, receipt_id, body)

    return service
