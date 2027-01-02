"""Durable, audited local reconciliation work and explicit receivable aging.

Sources, business rows, cases and commands commit together. Immutable discoveries
are kept separately from current facts; closing a work item cannot change money.
"""

from __future__ import annotations

import logging
from datetime import UTC, date, datetime
from zoneinfo import ZoneInfo

from fastapi import Depends, Query

from hive.enterprise.procurement import rendered
from hive.enterprise.reconciliation_models import CaseAction, Scan
from hive.enterprise.records import lock_key, stable_id
from hive.enterprise.revenue import RevenueService
from hive.enterprise.revenue_base import (
    ACCEPTANCES,
    BOUNDARY,
    CHAIN,
    COLUMNS,
    MATCHES,
    RECEIPTS,
    RECOGNITIONS,
    RECORDS,
    SOURCES,
    ReadProjection,
)
from hive.enterprise.revenue_models import RecordCollection, strict_amount
from hive.identity import active_principal, membership_guard
from hive.store import AccessError, ConflictError, NotFoundError, Principal, utc_now

CASES = "enterprise_reconciliation_cases"
COMMANDS = "enterprise_reconciliation_commands"
WATCHES = "enterprise_reconciliation_watches"
KINDS = {"duplicate_source", "receipt_difference", "overdue"}
STATES = {"open", "in_progress", "resolved"}
log = logging.getLogger(__name__)


class ReconciliationService:
    def __init__(self, store, materials=None, revenue=None):
        self.store = store
        self.revenue = revenue or RevenueService(store, materials)
        self.records = self.revenue.records
        self._cursor = {CASES: None, WATCHES: None}

    def _raw(self, connection, user, kind, identifier, *, lock=False):
        columns = "*" if lock else COLUMNS
        row = connection.execute(f"SELECT {columns} FROM documents WHERE kind=? AND id=? AND tenant_id=?",
                                 (kind, identifier, user.tenant_id)).fetchone()
        if row is None:
            raise NotFoundError("对账工作或关联资料不存在。")
        return self.store._document(row)

    def _rows(self, connection, user, kind, field=None, value=None):
        return self.revenue._rows(connection, kind, user, field, value)

    def _command_id(self, connection, user, key):
        identifier = stable_id(user.tenant_id, "reconciliation-command", key)
        lock_key(self.store, connection, identifier)
        return identifier

    def _command(self, connection, user, identifier, fingerprint):
        rows = self._rows(connection, user, COMMANDS, "command_id", identifier)
        if not rows:
            return None
        if rows[0]["fingerprint"] != fingerprint:
            raise ConflictError("幂等键已用于不同的对账请求。")
        return rows[0]

    def _save(self, connection, user, main, identifier, fingerprint, action, result):
        return self.store._create(connection, COMMANDS, {
            "command_id": identifier, "fingerprint": fingerprint, "action": action,
            "result": result, "record_id": main["id"],
        }, user, main["scope"], None, identifier)

    def _entry(self, connection, user, kind, identifier):
        return self.revenue._ledger(connection, user, kind, identifier)

    def _entries(self, connection, user, case):
        origin = case["origin"]
        entries = [origin["candidate"]]
        if origin.get("receipt_id"):
            entries.append(self._entry(connection, user, RECEIPTS, origin["receipt_id"]))
        entries.append(self._entry(connection, user, RECOGNITIONS, origin["recognition_id"]))
        # Remaining balance depends on every active local match, including its
        # immutable receipt/replacement history. No hidden historical chain may
        # silently contribute to an otherwise visible amount or finding.
        entries.extend(self.revenue._active_rows(connection, user, MATCHES, "recognition_id", origin["recognition_id"]))
        # Source heads can move only while the same source advisory lock is held.
        # Authorize the replacement chain too, not only the original discovery.
        if case["case_kind"] == "duplicate_source":
            heads = self._rows(connection, user, SOURCES, "source_id", origin["source_id"])
            if heads:
                entries.append(self._entry(connection, user, RECEIPTS, heads[0]["receipt_id"]))
        return entries

    def _chain(self, connection, user, entries, *, lock=False, domain=False):
        identifiers = {entry[field] for entry in entries for field in (*CHAIN, "payer_customer_id") if entry.get(field)}
        records = {}
        projected = ReadProjection(connection)
        for identifier in sorted(identifiers):
            record = self._raw(connection, user, RECORDS, identifier, lock=lock)
            self.records.policy.require(projected, user, record,
                "domain" if domain and record.get("object_key") != "customer" else "read", full=True)
            records[identifier] = record
        self.revenue._reference(records.values())
        for entry in entries:
            if not self.revenue._visible(projected, user, entry, dict(records)):
                raise AccessError("当前无权完整读取对账来源链和固定材料。")
        return records

    def _authorize(self, connection, user, case, *, lock=False):
        if not self.store._readable(case, user):
            raise AccessError("当前无权读取此私有对账工作。")
        return self._chain(connection, user, self._entries(connection, user, case), lock=lock)

    @staticmethod
    def _history(case, action, user, evidence="", **extra):
        return [*case.get("history", []), {"action": action, "actor_id": user.user_id if user else None,
                "at": utc_now(), "evidence": evidence, **extra}]

    @staticmethod
    def _candidate(body, recognition):
        return {**{field: recognition[field] for field in (*CHAIN, "material_id", "material_sha256",
                "material_bytes", "material_version", "acceptance_id") if field in recognition},
                "recognition_id": recognition["id"], "payer_customer_id": body.customer_id,
                **{field: getattr(body, field) for field in ("source_system", "source_reference", "amount",
                    "currency", "received_date", "evidence", "replaces_receipt_id")},
                "amount": rendered(strict_amount(body.amount, body.currency))}

    def _new_case(self, connection, user, main, kind, identifier, origin, *, changes=None):
        # Callers already hold source locks, then every sorted business row.
        lock_key(self.store, connection, identifier)
        rows = self._rows(connection, user, CASES, "case_key", identifier)
        if rows:
            case = self._raw(connection, user, CASES, identifier, lock=True)
            self._authorize(ReadProjection(connection), user, case)
            updated = self._refresh(connection, user, case)
            if changes is not None and updated["version"] != case["version"]:
                changes.append(identifier)
            return updated
        prototype = {"case_kind": kind, "origin": origin, "scope": main["scope"], "owner_id": user.user_id,
                     "tenant_id": user.tenant_id, "id": identifier}
        current = self._facts(connection, user, prototype)
        created = self.store._create(connection, CASES, {
            "case_key": identifier, "case_kind": kind, "record_id": main["id"], "origin": origin,
            "state": "open", "assignee_id": user.user_id, "current": current, "disposition": None,
            "resolution": None, "history": self._history({}, "discovered", user),
            "identity_version": user.identity_version,
            "assignee_identity_version": user.identity_version,
        }, user, main["scope"], None, identifier)
        if changes is not None:
            changes.append(identifier)
        return created

    def _facts(self, connection, user, case, *, as_of=None):
        facts = self._local_facts(connection, user, case, as_of=as_of)
        entries = self._entries(ReadProjection(connection), user, case)
        recognition_ids = {case["origin"]["recognition_id"]}
        visited, pending = set(), list(entries)
        while pending:
            entry = pending.pop()
            if entry.get("recognition_id"):
                recognition_ids.add(entry["recognition_id"])
            for field in ("receipt_id", "replaces_receipt_id"):
                identifier = entry.get(field)
                if identifier and identifier not in visited:
                    visited.add(identifier)
                    pending.append(self._entry(connection, user, RECEIPTS, identifier))
        source_ledger = {}
        for identifier in sorted(recognition_ids):
            recognition = self._entry(connection, user, RECOGNITIONS, identifier)
            acceptance = self._entry(connection, user, ACCEPTANCES, recognition["acceptance_id"])
            source_ledger[identifier] = {
                "recognition_active": self.revenue._active(connection, user, "recognition", recognition),
                "acceptance_id": acceptance["id"],
                "acceptance_active": self.revenue._active(connection, user, "acceptance", acceptance),
            }
        facts["source_ledger"] = source_ledger
        identifiers = {entry[field] for entry in entries for field in (*CHAIN, "payer_customer_id") if entry.get(field)}
        # Revenue versions/locks change for every local match. Only the actual
        # source content, identity and approval state invalidate an earlier
        # review, so unrelated version bumps do not reopen closed work.
        facts["source_fingerprint"] = stable_id({identifier: {
            field: record.get(field) for field in ("values", "schema_snapshot", "status", "active_process_id", "scope", "owner_id")
        } for identifier in sorted(identifiers)
            for record in [self._raw(ReadProjection(connection), user, RECORDS, identifier)]})
        return facts

    def _local_facts(self, connection, user, case, *, as_of=None):
        origin = case["origin"]
        recognition = self._entry(connection, user, RECOGNITIONS, origin["recognition_id"])
        recognition_active = self.revenue._active(connection, user, "recognition", recognition)
        if case["case_kind"] == "overdue":
            zone = origin["timezone"]
            as_of = as_of or max(origin["as_of"], datetime.now(ZoneInfo(zone)).date().isoformat())
            remaining = self.revenue._remaining(connection, user, recognition)
            due = recognition.get("due_date")
            recognized = recognition["recognized_date"]
            findings = ["overdue"] if recognition_active and recognized <= as_of and due and due < as_of and remaining > 0 else []
            return {"findings": findings, "recognition_active": recognition_active, "due_date": due,
                    "as_of": as_of, "timezone": zone, "balance_amount": rendered(remaining) if recognition_active else "0",
                    "currency": recognition["currency"], "recognized_date": recognized,
                    "balance_basis": "current_local_matches"}
        receipt = self._entry(connection, user, RECEIPTS, origin["receipt_id"])
        active = self.revenue._active(connection, user, "receipt", receipt)
        matches = self.revenue._active_rows(connection, user, MATCHES, "receipt_id", receipt["id"])
        if case["case_kind"] == "receipt_difference":
            findings = self.revenue._differences(connection, user, receipt, recognition) if active and recognition_active and not matches else []
            return {"findings": findings, "receipt_active": active, "recognition_active": recognition_active,
                    "matched": bool(matches), "match_ids": [entry["id"] for entry in matches],
                    "balance_amount": rendered(self.revenue._remaining(connection, user, recognition)) if recognition_active else "0",
                    "currency": recognition["currency"]}
        heads = self._rows(connection, user, SOURCES, "source_id", origin["source_id"])
        head_id = heads[0]["receipt_id"] if heads else None
        # Original source reservation persists after voiding; this is evidence of
        # the attempted duplicate, not an additional receipt or a financial entry.
        findings = ["duplicate_source"] if head_id == receipt["id"] and active else []
        head = self._entry(connection, user, RECEIPTS, head_id) if head_id else None
        return {"findings": findings, "original_receipt_active": active, "original_receipt_id": receipt["id"],
                "source_receipt_id": head_id, "source_receipt_active": bool(head and self.revenue._active(connection, user, "receipt", head)),
                "recognition_active": recognition_active, "original_match_ids": [entry["id"] for entry in matches]}

    @staticmethod
    def _signature(facts):
        ignored = {"as_of"}
        if "receipt_active" in facts and (not facts["receipt_active"] or facts.get("matched")):
            ignored.add("balance_amount")
        return stable_id({key: value for key, value in facts.items() if key not in ignored})

    def _refresh(self, connection, user, case, *, as_of=None):
        facts = self._facts(ReadProjection(connection), user, case, as_of=as_of)
        changes = {}
        if self._signature(facts) != self._signature(case["current"]):
            changes = {"current": facts, "history": self._history(case, "facts_changed", user,
                       before=case["current"], after=facts)}
            if case["state"] == "resolved":
                changes.update(state="open", disposition=None, resolution=None)
                changes["history"].append({"action": "reopened_by_facts", "actor_id": None, "at": utc_now(), "evidence": "已关闭工作对应的当前事实发生变化，须重新复核。"})
        # Advancing an unchanged aging date is not a new observation/event every
        # scheduler pass. The read projection includes the evaluated local date.
        return self.store._update(connection, case, user, changes, case["version"]) if changes else case

    def _public(self, connection, user, case):
        self._authorize(ReadProjection(connection), user, case)
        hidden = {"kind", "tenant_id", "task_id", "case_key", "identity_version", "assignee_identity_version"}
        result = {key: value for key, value in case.items() if key not in hidden}
        result["kind"] = case["case_kind"]
        result["current"] = self._facts(ReadProjection(connection), user, case)
        result["resolution_valid"] = (case["state"] == "resolved"
            and self._signature(result["current"]) == self._signature(case["current"]))
        result["pending_fact_refresh"] = self._signature(result["current"]) != self._signature(case["current"])
        if case["state"] == "resolved" and not result["resolution_valid"]:
            result["stored_state"] = "resolved"
            result["state"] = "open"
        result["can_manage"] = self._can_manage(user, case)
        result["boundary"] = BOUNDARY
        return result

    @staticmethod
    def _can_manage(user, case):
        return user.user_id in {case["owner_id"], case["assignee_id"]} or case["scope"] == "team" and user.role == "admin"

    def observe(self, connection, user, entry_type, entry):
        """Revenue hook, called in the original transaction after sorted row locks."""
        connection_read = ReadProjection(connection)
        # A match can make an older, still-unmatched local receipt exceed the
        # remaining balance. Its parent receivable is already serialized; read
        # other payer metadata explicitly without adding unsorted business locks.
        if entry.get("receivable_id"):
            for pending in self._rows(connection_read, user, RECEIPTS, "receivable_id", entry["receivable_id"]):
                recognition = self._entry(connection_read, user, RECOGNITIONS, pending["recognition_id"])
                differences = self.revenue._differences(connection_read, user, pending, recognition)
                if (not differences or not self.revenue._active(connection_read, user, "receipt", pending)
                        or not self.revenue._active(connection_read, user, "recognition", recognition)
                        or self.revenue._active_rows(connection_read, user, MATCHES, "receipt_id", pending["id"])):
                    continue
                try:
                    self._chain(connection_read, user, [pending])
                except (AccessError, NotFoundError, ConflictError, ValueError):
                    continue
                main = self._raw(connection_read, user, RECORDS, pending["receivable_id"])
                identifier = stable_id(user.tenant_id, "reconciliation-receipt", pending["id"])
                self._new_case(connection, user, main, "receipt_difference", identifier, {
                    "recognition_id": recognition["id"], "receipt_id": pending["id"],
                    "candidate": dict(pending), "detected_at": utc_now(), "findings": differences,
                })
        # Refresh only cases whose entire immutable chain is already locked by
        # this revenue command. Broader historical chains are handled by tick.
        available = set(self.revenue._refs(entry).values())
        for case in self._rows(connection_read, user, CASES, "record_id", entry.get("receivable_id")):
            if case["case_kind"] == "duplicate_source":
                continue  # source head changes are fenced and rechecked by the worker
            entries = self._entries(connection_read, user, case)
            needed = {value for item in entries for field, value in item.items() if field in (*CHAIN, "payer_customer_id") and value}
            if not needed <= available:
                continue
            try:
                self._authorize(connection_read, user, case)
            except (AccessError, ConflictError, NotFoundError):
                continue
            lock_key(self.store, connection, case["id"])
            current = self._raw(connection, user, CASES, case["id"], lock=True)
            self._refresh(connection, user, current)

    def submit_receipt(self, user, request):
        body = request if isinstance(request, RecordCollection) else RecordCollection.model_validate(request)
        strict_amount(body.amount, body.currency)
        fingerprint = stable_id("submit", body.model_dump())
        with self.store._transaction() as connection:
            user = self.revenue._admit(connection, user)
            command_id = self._command_id(connection, user, body.idempotency_key)
            # Legacy receipt commands acquire their command lock before source.
            # Follow that same ordering even when a submission becomes a case.
            revenue_command_id = self.revenue._command_id(connection, user, "receipt", body.idempotency_key)
            source_id = stable_id(user.tenant_id, "revenue-source", body.source_system, body.source_reference)
            lock_key(self.store, connection, source_id)
            replay = self._command(connection, user, command_id, fingerprint)
            if replay:
                return self._recover(connection, user, replay, replayed=True)
            recognition = self._entry(connection, user, RECOGNITIONS, body.recognition_id)
            sources = self._rows(connection, user, SOURCES, "source_id", source_id)
            source_receipt = self._entry(connection, user, RECEIPTS, sources[0]["receipt_id"]) if sources else None
            revenue_replay = self.revenue._command(connection, user, revenue_command_id,
                                                   stable_id("receipt", body.model_dump()))
            if source_receipt and body.replaces_receipt_id != source_receipt["id"] and not revenue_replay:
                candidate = self._candidate(body, recognition)
                records = self._chain(connection, user, [recognition, candidate, source_receipt], lock=True)
                candidate_ids = set(self.revenue._refs(recognition).values()) | {body.customer_id}
                for identifier in sorted(candidate_ids):
                    record = records[identifier]
                    self.records.policy.require(ReadProjection(connection), user, record,
                        "read" if record.get("object_key") == "customer" else "domain", full=True)
                self.revenue._require_chain(ReadProjection(connection), user, recognition, records)
                self.revenue._require_chain(ReadProjection(connection), user, source_receipt, records)
                main = records[recognition["receivable_id"]]
                self.revenue._approved(records[identifier] for identifier in candidate_ids)
                if not self.revenue._active(connection, user, "recognition", recognition):
                    raise ConflictError("应收确认已冲销，不能提交凭据。")
                self.revenue._customer(records[body.customer_id])
                identifier = stable_id(user.tenant_id, "reconciliation-duplicate", source_id, candidate)
                case = self._new_case(connection, user, main, "duplicate_source", identifier, {
                    "recognition_id": recognition["id"], "receipt_id": source_receipt["id"], "source_id": source_id,
                    "candidate": candidate, "detected_at": utc_now(), "findings": ["duplicate_source"],
                    "submitted_record_version": body.version,
                })
                result = {"outcome": "needs_review", "case_id": case["id"], "receipt_id": source_receipt["id"]}
            else:
                result_receipt = self.revenue._record_collection(connection, user, body)
                receipt = result_receipt["receipt"]
                if revenue_replay:
                    self.observe(connection, user, "receipt", self._entry(connection, user, RECEIPTS, receipt["id"]))
                case_id = stable_id(user.tenant_id, "reconciliation-receipt", receipt["id"])
                case_rows = self._rows(connection, user, CASES, "case_key", case_id)
                main = self._raw(ReadProjection(connection), user, RECORDS, receipt["receivable_id"])
                result = {"outcome": "needs_review" if case_rows else "recorded", "receipt_id": receipt["id"],
                          "case_id": case_id if case_rows else None}
            command = self._save(connection, user, main, command_id, fingerprint, "submit", result)
            return self._recover(connection, user, command, replayed=False)

    def _recover(self, connection, user, command, *, replayed):
        result = command["result"]
        if command["action"] == "scan":
            record = self._raw(ReadProjection(connection), user, RECORDS, command["record_id"])
            self.records.policy.require(ReadProjection(connection), user, record, "read", full=True)
            cases = [self._public(connection, user, self._raw(connection, user, CASES, identifier)) for identifier in result["case_ids"]]
            return {"cases": cases, "summary": self.revenue._summary(connection, user, record), "replayed": replayed}
        case = self._public(connection, user, self._raw(connection, user, CASES, result["case_id"])) if result.get("case_id") else None
        if command["action"] == "action":
            return {"case": case, "replayed": replayed}
        receipt = self.revenue._view(connection, user, "receipt", self._entry(connection, user, RECEIPTS, result["receipt_id"]))
        return {"outcome": result["outcome"], "receipt": receipt, "case": case, "replayed": replayed, "boundary": BOUNDARY}

    def cases(self, user, status="", kind="", search="", record_id="", offset=0, limit=20, assignee_id=""):
        if status and status not in STATES or kind and kind not in KINDS or offset < 0 or not 1 <= limit <= 200:
            raise ValueError("无效对账查询。")
        with self.store._read_snapshot() as connection:
            user = self.revenue._admit(connection, user)
            visible = []
            for case in self._rows(connection, user, CASES):
                try:
                    view = self._public(connection, user, case)
                except (AccessError, NotFoundError, ConflictError, ValueError):
                    continue
                if status and view["state"] != status or kind and case["case_kind"] != kind:
                    continue
                if assignee_id and case["assignee_id"] != assignee_id:
                    continue
                if record_id and record_id not in {entry.get(field) for entry in self._entries(connection, user, case) for field in CHAIN}:
                    continue
                if search and search.casefold() not in str(view).casefold():
                    continue
                visible.append(view)
            return {"items": visible[offset:offset + limit], "total": len(visible), "boundary": BOUNDARY}

    def get(self, user, identifier):
        with self.store._read_snapshot() as connection:
            user = self.revenue._admit(connection, user)
            return {"case": self._public(connection, user, self._raw(connection, user, CASES, identifier))}

    def _assignee(self, connection, user, identifier, case):
        target = active_principal(self.store, ReadProjection(connection), Principal(identifier, user.tenant_id, "", ""))
        self._authorize(connection, target, case)
        return target

    def action(self, user, identifier, request):
        body = request if isinstance(request, CaseAction) else CaseAction.model_validate(request)
        fingerprint = stable_id("action", identifier, body.model_dump())
        with self.store._transaction() as connection:
            user = self.revenue._admit(connection, user)
            command_id = self._command_id(connection, user, body.idempotency_key)
            snapshot = self._raw(connection, user, CASES, identifier)
            if snapshot["origin"].get("source_id"):
                lock_key(self.store, connection, snapshot["origin"]["source_id"])
            records = self._authorize(connection, user, snapshot, lock=True)
            lock_key(self.store, connection, identifier)
            case = self._raw(connection, user, CASES, identifier, lock=True)
            replay = self._command(connection, user, command_id, fingerprint)
            if replay:
                return self._recover(connection, user, replay, replayed=True)
            if not self._can_manage(user, case):
                raise AccessError("仅当前负责人、工作所有者或团队管理员可处理。")
            if body.version != case["version"]:
                raise ConflictError("对账工作版本已变化，请刷新后重试。")
            was_resolved = case["state"] == "resolved"
            case = self._refresh(connection, user, case)
            changes = {"history": self._history(case, body.action, user, body.evidence)}
            if user.user_id == case["owner_id"]:
                changes["identity_version"] = user.identity_version
            if user.user_id == case["assignee_id"]:
                changes["assignee_identity_version"] = user.identity_version
            if body.action == "start":
                if case["state"] == "resolved":
                    raise ConflictError("已解决工作须先显式重开。")
                changes["state"] = "in_progress"
            elif body.action == "assign":
                if not body.assignee_id:
                    raise ValueError("转交须指定有效负责人。")
                target = self._assignee(connection, user, body.assignee_id, case)
                changes["assignee_id"] = target.user_id
                changes["assignee_identity_version"] = target.identity_version
                changes["history"][-1]["assignee_id"] = target.user_id
                changes["history"][-1]["previous_assignee_id"] = case["assignee_id"]
            elif body.action == "reopen":
                if case["state"] != "resolved" and not was_resolved:
                    raise ConflictError("仅已解决工作可以重开。")
                changes.update(state="open", disposition=None, resolution=None)
            elif body.action == "resolve":
                if case["state"] == "resolved":
                    raise ConflictError("此工作已经解决。")
                disposition = body.disposition or "corrected"
                if disposition == "documented_not_duplicate":
                    if case["case_kind"] != "duplicate_source" or len(body.evidence.strip()) < 20:
                        raise ConflictError("仅重复来源可凭不少于20字的明确复核依据作非重复解释。")
                elif case["current"]["findings"]:
                    raise ConflictError("当前差异仍存在；说明文字不能替代匹配、作废或修正事实。")
                changes.update(state="resolved", disposition=disposition, resolution={
                    "evidence": body.evidence, "actor_id": user.user_id, "at": utc_now(),
                    "facts": case["current"], "disposition": disposition,
                })
                changes["history"][-1].update(disposition=disposition, facts=case["current"])
            changes["history"][-1].update(state_before=case["state"], state_after=changes.get("state", case["state"]),
                                          command_id=command_id)
            case = self.store._update(connection, case, user, changes, case["version"])
            self._save(connection, user, records[case["record_id"]], command_id, fingerprint, "action", {"case_id": identifier})
            return {"case": self._public(connection, user, case), "replayed": False}

    def _scan_locked(self, connection, user, record, as_of, timezone, *, changes=None):
        field = {"contract": "contract_id", "contract_obligation": "obligation_id", "project": "project_id",
                 "deliverable": "deliverable_id", "receivable": "receivable_id"}.get(record["object_key"])
        if field is None:
            raise ValueError("此业务对象不支持应收核对。")
        # A root may include hidden sibling chains. Visibility is evaluated before
        # collecting work; summary's prior audience bound protects empty ledgers.
        entries = self._rows(connection, user, RECOGNITIONS, field, record["id"])
        result = []
        for receipt in self._rows(connection, user, RECEIPTS, field, record["id"]):
            try:
                self._chain(ReadProjection(connection), user, [receipt])
            except (AccessError, NotFoundError, ConflictError, ValueError):
                continue
            recognition = self._entry(connection, user, RECOGNITIONS, receipt["recognition_id"])
            differences = self.revenue._differences(connection, user, receipt, recognition)
            if (not differences or not self.revenue._active(connection, user, "receipt", receipt)
                    or not self.revenue._active(connection, user, "recognition", recognition)
                    or self.revenue._active_rows(connection, user, MATCHES, "receipt_id", receipt["id"])):
                continue
            main = self._raw(ReadProjection(connection), user, RECORDS, receipt["receivable_id"])
            identifier = stable_id(user.tenant_id, "reconciliation-receipt", receipt["id"])
            result.append(self._new_case(connection, user, main, "receipt_difference", identifier, {
                "recognition_id": recognition["id"], "receipt_id": receipt["id"], "candidate": dict(receipt),
                "detected_at": utc_now(), "findings": differences,
            }, changes=changes))
        for recognition in entries:
            try:
                self._chain(ReadProjection(connection), user, [recognition])
            except (AccessError, NotFoundError, ConflictError, ValueError):
                continue
            due = recognition.get("due_date")
            try:
                valid_due = bool(due and date.fromisoformat(due).isoformat() == due)
            except (ValueError, TypeError):
                valid_due = False
            if (not valid_due or due >= as_of or recognition["recognized_date"] > as_of
                    or not self.revenue._active(connection, user, "recognition", recognition)):
                continue
            if self.revenue._remaining(connection, user, recognition) <= 0:
                continue
            identifier = stable_id(user.tenant_id, "reconciliation-overdue", recognition["id"])
            main = self._raw(ReadProjection(connection), user, RECORDS, recognition["receivable_id"])
            # A private case is created only by its actual private owner.
            if main["scope"] == "private" and main["owner_id"] != user.user_id:
                continue
            case = self._new_case(connection, user, main, "overdue", identifier, {
                "recognition_id": recognition["id"], "candidate": dict(recognition),
                "as_of": as_of, "timezone": timezone, "due_date": due,
                "detected_at": utc_now(), "findings": ["overdue"],
            }, changes=changes)
            result.append(case)
        return result

    def scan(self, user, request):
        body = request if isinstance(request, Scan) else Scan.model_validate(request)
        if body.as_of > datetime.now(ZoneInfo(body.timezone)).date().isoformat():
            raise ValueError("核对日期不能晚于所选时区的当前日期。")
        fingerprint = stable_id("scan", body.model_dump())
        with self.store._transaction() as connection:
            user = self.revenue._admit(connection, user)
            command_id = self._command_id(connection, user, body.idempotency_key)
            record = self._raw(ReadProjection(connection), user, RECORDS, body.record_id)
            self.records.policy.require(ReadProjection(connection), user, record, "read", full=True)
            replay = self._command(connection, user, command_id, fingerprint)
            if replay:
                return self._recover(connection, user, replay, replayed=True)
            # Lock the complete set in one sorted pass before taking any case.
            related = []
            for kind in (RECOGNITIONS, RECEIPTS):
                for entry in self._rows(connection, user, kind):
                    if body.record_id in self.revenue._refs(entry).values() and self.revenue._visible(ReadProjection(connection), user, entry, {}):
                        related.append(entry)
            self._chain(connection, user, [*related, {"receivable_id": record["id"]}], lock=True) if related else self._raw(connection, user, RECORDS, record["id"], lock=True)
            cases = self._scan_locked(connection, user, record, body.as_of, body.timezone)
            watch_id = stable_id(user.tenant_id, "reconciliation-watch", record["id"], user.user_id)
            lock_key(self.store, connection, watch_id)
            watches = self._rows(connection, user, WATCHES, "watch_id", watch_id)
            watch_data = {"watch_id": watch_id, "record_id": record["id"], "timezone": body.timezone,
                          "as_of": body.as_of, "identity_version": user.identity_version}
            if watches:
                self.store._update(connection, watches[0], user, watch_data, watches[0]["version"])
            else:
                self.store._create(connection, WATCHES, watch_data, user, record["scope"], None, watch_id)
            command = self._save(connection, user, record, command_id, fingerprint, "scan", {"case_ids": [case["id"] for case in cases]})
            return self._recover(connection, user, command, replayed=False)

    def command_status(self, user, idempotency_key):
        if not isinstance(idempotency_key, str) or not idempotency_key.strip() or len(idempotency_key) > 160:
            raise ValueError("无效幂等键。")
        with self.store._read_snapshot() as connection:
            user = self.revenue._admit(connection, user)
            identifier = stable_id(user.tenant_id, "reconciliation-command", idempotency_key)
            commands = self._rows(connection, user, COMMANDS, "command_id", identifier)
            if not commands:
                return {"found": False}
            command = commands[0]
            record = self._raw(ReadProjection(connection), user, RECORDS, command["record_id"])
            self.records.policy.require(ReadProjection(connection), user, record, "read", full=True)
            return {"found": True, "action": command["action"], "result": self._recover(connection, user, command, replayed=True)}

    def _batch(self, kind, limit):
        # Keyset rotation bounds each worker batch without starving rows behind
        # an unchanged first page. No API invocation count is a scale metric.
        with self.store._read_snapshot() as connection:
            cursor = self._cursor[kind]
            args = [kind]
            suffix = ""
            if cursor:
                suffix = " AND (tenant_id>? OR (tenant_id=? AND id>?))"
                args += [cursor[0], cursor[0], cursor[1]]
            rows = list(connection.execute(f"SELECT {COLUMNS} FROM documents WHERE kind=?{suffix} ORDER BY tenant_id,id LIMIT ?", [*args, limit]))
            if not rows and cursor:
                self._cursor[kind] = None
                return self._batch(kind, limit)
            documents = [self.store._document(row) for row in rows]
            if documents:
                self._cursor[kind] = (documents[-1]["tenant_id"], documents[-1]["id"])
            return documents

    def _maintainer(self, connection, snapshot):
        for identifier, generation in ((snapshot["owner_id"], snapshot.get("identity_version")),
                (snapshot["assignee_id"], snapshot.get("assignee_identity_version"))):
            try:
                candidate = active_principal(self.store, ReadProjection(connection), Principal(
                    identifier, snapshot["tenant_id"], "", "", identity_version=generation))
                self._authorize(ReadProjection(connection), candidate, snapshot)
                return candidate
            except (AccessError, NotFoundError, ConflictError, ValueError):
                continue
        raise AccessError("对账所有者与受派负责人均无当前完整核对权限。")

    def tick(self, now=None, limit=100):
        if not 1 <= limit <= 500:
            raise ValueError("维护批量须为1至500。")
        now = now or datetime.now(UTC)
        if isinstance(now, str):
            now = datetime.fromisoformat(now)
        if not isinstance(now, datetime) or now.tzinfo is None:
            raise ValueError("维护时间须带时区。")
        result = {"processed": 0, "changed": 0, "errors": 0}
        for kind in (CASES, WATCHES):
            for snapshot in self._batch(kind, limit):
                try:
                    with self.store._transaction() as connection:
                        membership_guard(self.store, connection, snapshot["tenant_id"])
                        if kind == CASES:
                            if snapshot["origin"].get("source_id"):
                                lock_key(self.store, connection, snapshot["origin"]["source_id"])
                            owner = self._maintainer(connection, snapshot)
                            self._authorize(connection, owner, snapshot, lock=True)
                            lock_key(self.store, connection, snapshot["id"])
                            case = self._raw(connection, owner, CASES, snapshot["id"], lock=True)
                            owner = self._maintainer(connection, case)
                            as_of = now.astimezone(ZoneInfo(case["origin"].get("timezone", "UTC"))).date().isoformat()
                            current = self._refresh(connection, owner, case, as_of=as_of)
                            result["changed"] += current["version"] != case["version"]
                        else:
                            owner = active_principal(self.store, connection, Principal(
                                snapshot["owner_id"], snapshot["tenant_id"], "", "",
                                identity_version=snapshot.get("identity_version")))
                            record = self._raw(ReadProjection(connection), owner, RECORDS, snapshot["record_id"])
                            self.records.policy.require(ReadProjection(connection), owner, record, "read", full=True)
                            related = [entry for kind in (RECOGNITIONS, RECEIPTS) for entry in self._rows(connection, owner, kind)
                                if record["id"] in self.revenue._refs(entry).values()
                                and self.revenue._visible(ReadProjection(connection), owner, entry, {})]
                            if related:
                                self._chain(connection, owner, related, lock=True)
                            as_of = now.astimezone(ZoneInfo(snapshot["timezone"])).date().isoformat()
                            changes = []
                            self._scan_locked(connection, owner, record, as_of, snapshot["timezone"], changes=changes)
                            result["changed"] += len(changes)
                        result["processed"] += 1
                except (AccessError, NotFoundError, ConflictError, ValueError):
                    result["errors"] += 1
                except Exception:
                    result["errors"] += 1
                    log.exception("Reconciliation maintenance failed for a bounded work item")
        return result


def install_reconciliation_routes(app, store, runtime, principal):
    from hive.enterprise.materials import RecordMaterials
    service = ReconciliationService(store, RecordMaterials(store))

    @app.get("/api/enterprise/reconciliation/cases")
    def cases(status: str = "", kind: str = "", search: str = Query(default="", max_length=200),
              record_id: str = "", offset: int = Query(default=0, ge=0),
              limit: int = Query(default=20, ge=1, le=200), assignee_id: str = "", user=Depends(principal)):
        return service.cases(user, status, kind, search, record_id, offset, limit, assignee_id)

    @app.get("/api/enterprise/reconciliation/cases/{identifier}")
    def get(identifier: str, user=Depends(principal)):
        return service.get(user, identifier)

    @app.post("/api/enterprise/reconciliation/receipts")
    def submit(body: RecordCollection, user=Depends(principal)):
        return service.submit_receipt(user, body)

    @app.post("/api/enterprise/reconciliation/scan")
    def scan(body: Scan, user=Depends(principal)):
        return service.scan(user, body)

    @app.post("/api/enterprise/reconciliation/cases/{identifier}/actions")
    def action(identifier: str, body: CaseAction, user=Depends(principal)):
        return service.action(user, identifier, body)

    @app.get("/api/enterprise/reconciliation/command-status")
    def status(idempotency_key: str = Query(min_length=1, max_length=160), user=Depends(principal)):
        return service.command_status(user, idempotency_key)

    return service
