"""Immutable local acceptance, receivables and manual collection reconciliation.

Business parent rows serialize aggregate decisions. A source head separately serializes
manual evidence identity across keys, actors and receivables. No external bank or
accounting operation is implied by any of these local facts.
"""

from decimal import Decimal

from fastapi import Depends, Query

from hive.enterprise.procurement import exact_sum, number, rendered
from hive.enterprise.records import lock_key, stable_id
from hive.enterprise.revenue_base import (
    ACCEPTANCES,
    BOUNDARY,
    CHAIN,
    COMMANDS,
    KINDS,
    MATCHES,
    RECEIPTS,
    RECOGNITIONS,
    RECORDS,
    REVERSALS,
    SOURCES,
    ReadProjection,
    RevenueBase,
)
from hive.enterprise.revenue_models import (
    AcceptDelivery,
    EntryType,
    Recognize,
    Reconcile,
    RecordCollection,
    Reverse,
    strict_amount,
)
from hive.store import AccessError, ConflictError


class RevenueService(RevenueBase):
    @staticmethod
    def _body(model, request):
        return request if isinstance(request, model) else model.model_validate(request)

    @staticmethod
    def _refs(entry):
        return {field: entry[field] for field in (*CHAIN, "payer_customer_id") if entry.get(field)}

    def _require_chain(self, connection, user, entry, records):
        """Recheck immutable references after acquiring every business row in ID order."""
        if (records[entry["deliverable_id"]]["values"].get("project_id") != entry["project_id"]
                or records[entry["obligation_id"]]["values"].get("contract_id") != entry["contract_id"]):
            raise ConflictError("交付与项目、履约与合同的关联不一致。")
        customer = records[entry["customer_id"]]
        self._customer(customer)
        if entry.get("customer_snapshot") and any(customer["values"].get(field) != entry["customer_snapshot"].get(field)
                                                  for field in ("company_name", "customer_code")):
            raise ConflictError("绑定客户的公司名称或客户编码已变化。")
        if records[entry["contract_id"]]["values"].get("counterparty") != customer["values"]["company_name"]:
            raise ValueError("合同对方主体与绑定客户公司名称须明确一致。")
        self._material(connection, user, entry)

    def accept_deliverable(self, user, deliverable_id, request):
        body = self._body(AcceptDelivery, request)
        fingerprint = stable_id("acceptance", deliverable_id, body.model_dump())
        # Physical bytes are checked before business row locks. Replays reauthorize
        # current metadata without relying on old authorization or rereading the file.
        with self.store._read_snapshot() as connection:
            user = self._admit(connection, user)
            command_id = stable_id(user.tenant_id, "revenue-command", "acceptance", body.idempotency_key)
            replay = self._command(connection, user, command_id, fingerprint)
        verified = None
        if not replay:
            if self.materials is None:
                raise ValueError("需要业务实文件材料服务才能核实验收成果。")
            verified = self.materials.verify(user, body.material_id)
        with self.store._transaction() as connection:
            user = self._admit(connection, user)
            command_id = self._command_id(connection, user, "acceptance", body.idempotency_key)
            refs = {"deliverable_id": deliverable_id, "contract_id": body.contract_id,
                    "obligation_id": body.obligation_id, "project_id": body.project_id,
                    "customer_id": body.customer_id}
            records = self._locked(connection, user, refs)
            command = self._command(connection, user, command_id, fingerprint)
            if command:
                entry = self._ledger(connection, user, ACCEPTANCES, command["result_id"])
                self._require_chain(connection, user, entry, records)
                return self._result(connection, user, "acceptance", entry, records, True)
            for field, expected in (("deliverable_id", body.version), ("contract_id", body.contract_version),
                                    ("obligation_id", body.obligation_version), ("project_id", body.project_version),
                                    ("customer_id", body.customer_version)):
                self._version(records[refs[field]], expected)
            self._approved(records.values())
            if self._rows(connection, ACCEPTANCES, user, "deliverable_id", deliverable_id):
                raise ConflictError("此交付已经验收，不能重复登记；冲销不覆盖原事实。")
            previous = self._rows(connection, ACCEPTANCES, user, "project_id", body.project_id)
            if any(e["contract_id"] != body.contract_id or e["customer_id"] != body.customer_id for e in previous):
                raise ConflictError("项目已绑定其他合同或客户，不得混合绑定。")
            material = self._material(connection, user, {**refs, "material_id": body.material_id})
            if not isinstance(material.get("bytes"), int) or isinstance(material["bytes"], bool) or material["bytes"] <= 0:
                raise ValueError("验收成果必须为非空实文件。")
            if verified is None or any(material.get(f) != verified.get(f)
                                       for f in ("id", "record_id", "sha256", "bytes", "version", "scope", "owner_id")):
                raise ConflictError("核实后的材料元数据已变化，请重新核实。")
            deliverable = records[deliverable_id]
            if material["scope"] != deliverable["scope"] or (material["scope"] == "private"
                                                                           and material["owner_id"] != deliverable["owner_id"]):
                raise AccessError("验收材料与交付须具有相同可见范围和私有所有者。")
            data = {**refs, "material_id": material["id"], "material_name": material["name"],
                    "material_sha256": material["sha256"], "material_bytes": material["bytes"],
                    "material_version": material["version"], "accepted_date": body.accepted_date,
                    "confirmed_by": body.confirmed_by, "evidence": body.evidence, "status": "accepted",
                    "customer_snapshot": {k: records[body.customer_id]["values"][k]
                                          for k in ("company_name", "customer_code")},
                    "versions": {field: records[record_id]["version"] for field, record_id in refs.items()}}
            self._require_chain(connection, user, data, records)
            entry = self._create(connection, user, deliverable, ACCEPTANCES,
                                 stable_id(user.tenant_id, "revenue-acceptance", deliverable_id), data)
            self._touch(connection, user, records, "acceptance", entry["id"])
            self._save_command(connection, user, deliverable, command_id, fingerprint, "acceptance", entry)
            return self._result(connection, user, "acceptance", entry, records, False)

    def recognize_receivable(self, user, receivable_id, request):
        body = self._body(Recognize, request)
        fingerprint = stable_id("recognition", receivable_id, body.model_dump())
        with self.store._transaction() as connection:
            user = self._admit(connection, user)
            command_id = self._command_id(connection, user, "recognition", body.idempotency_key)
            acceptance = self._ledger(connection, user, ACCEPTANCES, body.acceptance_id)
            records = self._locked(connection, user, {**self._refs(acceptance), "receivable_id": receivable_id})
            self._require_chain(connection, user, acceptance, records)
            command = self._command(connection, user, command_id, fingerprint)
            if command:
                return self._result(connection, user, "recognition", self._ledger(
                    connection, user, RECOGNITIONS, command["result_id"]), records, True)
            receivable, contract = records[receivable_id], records[acceptance["contract_id"]]
            self._version(receivable, body.version)
            self._approved(records.values())
            if not self._active(connection, user, "acceptance", acceptance):
                raise ConflictError("验收已冲销，不能确认应收。")
            if self._rows(connection, RECOGNITIONS, user, "receivable_id", receivable_id):
                raise ConflictError("此应收已经确认，不能重复登记；冲销不覆盖原事实。")
            currency = self._currency(contract)
            if currency != self._currency(receivable):
                raise ValueError("应收与合同币种须一致，不允许隐式换汇。")
            if receivable["values"].get("counterparty") != records[acceptance["customer_id"]]["values"]["company_name"]:
                raise ValueError("应收付款方与绑定客户公司名称须明确一致。")
            amount = number(receivable["values"].get("amount"), "应收金额", currency=currency, positive=True)
            limit = number(contract["values"].get("amount"), "合同金额", currency=currency, positive=True)
            used = exact_sum(Decimal(e["amount"]) for e in self._active_rows(
                connection, user, RECOGNITIONS, "contract_id", contract["id"]))
            if exact_sum([used, amount]) > limit:
                raise ConflictError("累计确认应收不能超过合同金额。")
            data = {**{k: acceptance[k] for k in (*CHAIN, "material_id", "material_name", "material_sha256",
                                                "material_bytes", "material_version", "customer_snapshot") if k in acceptance},
                    "receivable_id": receivable_id, "acceptance_id": acceptance["id"],
                    "amount": rendered(amount), "currency": currency, "recognized_date": body.recognized_date,
                    "due_date": receivable["values"].get("due_date"), "evidence": body.evidence,
                    "versions": {r["id"]: r["version"] for r in records.values()}, "status": "recognized"}
            entry = self._create(connection, user, receivable, RECOGNITIONS,
                                 stable_id(user.tenant_id, "revenue-recognition", receivable_id), data)
            self._touch(connection, user, records, "recognition", entry["id"])
            self._save_command(connection, user, receivable, command_id, fingerprint, "recognition", entry)
            return self._result(connection, user, "recognition", entry, records, False)

    def _observe_reconciliation(self, connection, user, entry_type, entry):
        from hive.enterprise.reconciliation import ReconciliationService
        ReconciliationService(self.store, self.materials, revenue=self).observe(connection, user, entry_type, entry)

    def record_collection(self, user, request):
        body = self._body(RecordCollection, request)
        with self.store._transaction() as connection:
            user = self._admit(connection, user)
            return self._record_collection(connection, user, body)

    def _record_collection(self, connection, user, body):
        """Reusable transaction-bound entry; caller owns admission and commit."""
        fingerprint = stable_id("receipt", body.model_dump())
        amount = strict_amount(body.amount, body.currency)
        command_id = self._command_id(connection, user, "receipt", body.idempotency_key)
        source_id = stable_id(user.tenant_id, "revenue-source", body.source_system, body.source_reference)
        lock_key(self.store, connection, source_id)
        recognition = self._ledger(connection, user, RECOGNITIONS, body.recognition_id)
        refs = {**self._refs(recognition), "payer_customer_id": body.customer_id}
        # Source replacement also authorizes the old immutable chain, even if it
        # differs from the new receivable, without acquiring rows out of order.
        old = self._ledger(connection, user, RECEIPTS, body.replaces_receipt_id) if body.replaces_receipt_id else None
        records = self._locked(connection, user, refs if old is None else self._merge_refs(refs, old))
        self._require_chain(connection, user, recognition, records)
        if old:
            self._require_chain(connection, user, old, records)
        command = self._command(connection, user, command_id, fingerprint)
        if command:
            return self._result(connection, user, "receipt", self._ledger(
                connection, user, RECEIPTS, command["result_id"]), records, True)
        main = records[recognition["receivable_id"]]
        self._version(main, body.version)
        self._approved(records.values())
        if not self._active(connection, user, "recognition", recognition):
            raise ConflictError("应收确认已冲销，不能登记收款凭据。")
        sources = self._rows(connection, SOURCES, user, "source_id", source_id)
        source = sources[0] if sources else None
        if source:
            if not old or source["receipt_id"] != old["id"]:
                raise ConflictError("同来源凭据已登记；须显式作废并指定原凭据后才能修正。")
            if (old["source_system"], old["source_reference"]) != (body.source_system, body.source_reference):
                raise ConflictError("修正凭据须保留相同来源系统与编号。")
            if self._active(connection, user, "receipt", old) or self._active_rows(
                    connection, user, MATCHES, "receipt_id", old["id"]):
                raise ConflictError("原凭据须先撤销匹配并显式作废。")
        elif old:
            raise ConflictError("指定原凭据不属于此来源。")
        data = {**{k: recognition[k] for k in (*CHAIN, "material_id", "material_name", "material_sha256",
                                              "material_bytes", "material_version", "acceptance_id", "customer_snapshot") if k in recognition},
                "recognition_id": recognition["id"], "payer_customer_id": body.customer_id,
                "payer_snapshot": {k: records[body.customer_id]["values"][k]
                                   for k in ("company_name", "customer_code")},
                "source_system": body.source_system, "source_reference": body.source_reference,
                "amount": rendered(amount), "currency": body.currency, "received_date": body.received_date,
                "evidence": body.evidence, "status": "recorded_local", "replaces_receipt_id": body.replaces_receipt_id}
        data["differences"] = self._differences(connection, user, data, recognition)
        entry = self._create(connection, user, main, RECEIPTS,
                             stable_id(user.tenant_id, "revenue-receipt", command_id), data)
        if source:
            self.store._update(connection, source, user, {"receipt_id": entry["id"]}, source["version"])
        else:
            self._create(connection, user, main, SOURCES, source_id,
                         {"source_id": source_id, "source_system": body.source_system,
                          "source_reference": body.source_reference, "receipt_id": entry["id"]})
        current_records = {identifier: records[identifier] for identifier in set(refs.values())}
        self._touch(connection, user, current_records, "receipt", entry["id"])
        records.update(current_records)
        self._save_command(connection, user, main, command_id, fingerprint, "receipt", entry)
        self._observe_reconciliation(connection, user, "receipt", entry)
        return self._result(connection, user, "receipt", entry, records, False)

    def _merge_refs(self, refs, old):
        # Retain each old chain under explicit additional read/write lock targets.
        return {**refs, "_extra_ids": list(set(self._refs(old).values()))}

    def reconcile_collection(self, user, receipt_id, request):
        body = self._body(Reconcile, request)
        fingerprint = stable_id("match", receipt_id, body.model_dump())
        with self.store._transaction() as connection:
            user = self._admit(connection, user)
            command_id = self._command_id(connection, user, "match", body.idempotency_key)
            receipt = self._ledger(connection, user, RECEIPTS, receipt_id)
            records = self._locked(connection, user, self._refs(receipt))
            self._require_chain(connection, user, receipt, records)
            command = self._command(connection, user, command_id, fingerprint)
            if command:
                return self._result(connection, user, "match", self._ledger(
                    connection, user, MATCHES, command["result_id"]), records, True)
            main = records[receipt["receivable_id"]]
            self._version(main, body.version)
            self._approved(records.values())
            recognition = self._ledger(connection, user, RECOGNITIONS, receipt["recognition_id"])
            if not self._active(connection, user, "receipt", receipt) or not self._active(connection, user, "recognition", recognition):
                raise ConflictError("凭据或应收确认已冲销。")
            if self._active_rows(connection, user, MATCHES, "receipt_id", receipt_id):
                raise ConflictError("此凭据已经匹配，不能重复计入。")
            if self._differences(connection, user, receipt, recognition):
                raise ConflictError("凭据存在付款主体、币种或超额差异，不能匹配。")
            data = {**{k: v for k, v in receipt.items() if k in (*CHAIN, "payer_customer_id", "material_id", "material_name",
                      "material_sha256", "material_bytes", "material_version", "acceptance_id", "recognition_id", "customer_snapshot",
                      "amount", "currency")}, "receipt_id": receipt_id, "status": "matched_local"}
            entry = self._create(connection, user, main, MATCHES,
                                 stable_id(user.tenant_id, "revenue-match", command_id), data)
            self._touch(connection, user, records, "match", entry["id"])
            self._save_command(connection, user, main, command_id, fingerprint, "match", entry)
            self._observe_reconciliation(connection, user, "match", entry)
            return self._result(connection, user, "match", entry, records, False)

    def reverse(self, user, entry_type, entry_id, request):
        if entry_type not in KINDS:
            raise ValueError("未知收入账项类型。")
        body = self._body(Reverse, request)
        fingerprint = stable_id("reverse", entry_type, entry_id, body.model_dump())
        with self.store._transaction() as connection:
            user = self._admit(connection, user)
            command_id = self._command_id(connection, user, "reverse", body.idempotency_key)
            entry = self._ledger(connection, user, KINDS[entry_type], entry_id)
            records = self._locked(connection, user, self._refs(entry))
            self._require_chain(connection, user, entry, records)
            command = self._command(connection, user, command_id, fingerprint)
            if command:
                reversal = self._ledger(connection, user, REVERSALS, command["result_id"])
                return self._result(connection, user, "reversal", reversal, records, True)
            main = records[entry.get("receivable_id") or entry["deliverable_id"]]
            self._version(main, body.version)
            if any(r.get("active_process_id") for r in records.values()):
                raise ConflictError("存在活动流程时不能冲销业务事实。")
            if any(any(not key.startswith("revenue_") and not (key in {"fulfillment", "project_controls"} and value is True)
                       for key, value in r.get("domain_locks", {}).items()) for r in records.values()):
                raise ConflictError("存在其他领域锁时不能冲销业务事实。")
            if not self._active(connection, user, entry_type, entry):
                raise ConflictError("此账项已显式冲销，不能重复冲销。")
            dependencies = {"acceptance": [(RECOGNITIONS, "acceptance_id")],
                            "recognition": [(RECEIPTS, "recognition_id"), (MATCHES, "recognition_id")],
                            "receipt": [(MATCHES, "receipt_id")], "match": []}
            if any(self._active_rows(connection, user, kind, field, entry_id)
                   for kind, field in dependencies[entry_type]):
                raise ConflictError("须先冲销下游匹配、作废凭据或撤销应收确认。")
            data = {**{k: entry[k] for k in (*CHAIN, "payer_customer_id", "material_id", "material_name",
                                           "material_sha256", "material_bytes", "material_version", "customer_snapshot") if k in entry},
                    "entry_type": entry_type, "entry_id": entry_id, "reason": body.reason,
                    "status": "reversed_local"}
            reversal = self._create(connection, user, main, REVERSALS,
                                    stable_id(user.tenant_id, "revenue-reversal", entry_type, entry_id), data)
            self._touch(connection, user, records, entry_type, entry_id, remove=True)
            self._save_command(connection, user, main, command_id, fingerprint, "reverse", reversal)
            self._observe_reconciliation(connection, user, "reversal", reversal)
            return self._result(connection, user, "reversal", reversal, records, False)

    def _summary(self, connection, user, record):
        connection = ReadProjection(connection)
        field = {"contract": "contract_id", "contract_obligation": "obligation_id", "project": "project_id",
                 "deliverable": "deliverable_id", "receivable": "receivable_id"}.get(record["object_key"])
        if field is None:
            raise ValueError("此业务对象没有收入汇总。")
        grouped = {t: self._rows(connection, k, user, field, record["id"]) for t, k in KINDS.items()}
        if field == "receivable_id":
            acceptance_ids = {e["acceptance_id"] for e in grouped["recognition"]}
            grouped["acceptance"] = [self._ledger(connection, user, ACCEPTANCES, e) for e in acceptance_ids]
        reversals = self._rows(connection, REVERSALS, user, field, record["id"])
        if field == "receivable_id":
            # Acceptance reversals are visible through their recognized chain too.
            ids = {e["id"] for e in grouped["acceptance"]}
            reversals += [r for r in self._rows(connection, REVERSALS, user)
                          if r["entry_type"] == "acceptance" and r["entry_id"] in ids]
        cache = {record["id"]: record}
        full = self._can_aggregate(connection, user, record)
        result = {}
        for entry_type, entries in {**grouped, "reversal": reversals}.items():
            visible = []
            for entry in entries:
                if self._visible(connection, user, entry, cache):
                    visible.append(self._view(connection, user, entry_type, entry))
                else:
                    full = False
            result[{"acceptance": "acceptances", "recognition": "recognitions", "receipt": "receipts",
                    "match": "matches", "reversal": "reversals"}[entry_type]] = visible
        contracts = {e["contract_id"] for entries in grouped.values() for e in entries}
        if field == "contract_id":
            contracts.add(record["id"])
        contract_records = [self._ledger(connection, user, RECORDS, identifier) for identifier in contracts]
        currencies = {self._currency(c) for c in contract_records}
        currency = (next(iter(currencies)) if full and len(currencies) == 1
                    else record.get("values", {}).get("currency"))
        active = {t: [e for e in es if self._active(connection, user, t, e)] for t, es in grouped.items()}
        recognized = exact_sum(Decimal(e["amount"]) for e in active["recognition"])
        matched = exact_sum(Decimal(e["amount"]) for e in active["match"])
        receipts = active["receipt"]
        received = exact_sum(Decimal(e["amount"]) for e in receipts if e["currency"] == currency)
        matched_receipts = {e["receipt_id"] for e in active["match"]}
        differences = {}
        for receipt in receipts:
            recognition = self._ledger(connection, user, RECOGNITIONS, receipt["recognition_id"])
            if receipt["id"] not in matched_receipts and self._differences(connection, user, receipt, recognition):
                differences.setdefault(receipt["currency"], []).append(Decimal(receipt["amount"]))
        totals = {"contract_amount": rendered(exact_sum(number(c["values"].get("amount"), "合同金额",
                                                                             currency=self._currency(c)) for c in contract_records)),
                  "recognized_amount": rendered(recognized), "received_amount": rendered(received),
                  "matched_amount": rendered(matched), "unmatched_amount": rendered(exact_sum(
                      Decimal(e["amount"]) for e in receipts if e["id"] not in matched_receipts and e["currency"] == currency)),
                  "balance_amount": rendered(exact_sum([recognized, matched.copy_negate()])),
                  "difference_amount": rendered(exact_sum(differences.get(currency, [])))}
        if len(currencies) > 1:
            totals = {key: None for key in totals}
        elif any(e["currency"] != currency for e in receipts):
            for key in ("received_amount", "unmatched_amount", "difference_amount"):
                totals[key] = None
        if not full:
            totals = {key: None for key in totals}
        return {"record_id": record["id"], "record_version": record["version"], "object_key": record["object_key"],
                "totals_visibility": "full" if full else "restricted", "currency": currency,
                "totals": totals, "differences_by_currency": {c: rendered(exact_sum(v)) for c, v in differences.items()} if full else {},
                **result, "boundary": BOUNDARY}

    def summary(self, user, record_id):
        with self.store._read_snapshot() as connection:
            user = self._admit(connection, user)
            record = self.store._get(connection, RECORDS, record_id, user)
            self.records.policy.require(connection, user, record, "read", full=True)
            return self._summary(connection, user, record)

    def entries(self, user, entry_type="acceptance", search="", offset=0, limit=20):
        if entry_type not in KINDS or offset < 0 or not 1 <= limit <= 200:
            raise ValueError("无效账项分页查询。")
        with self.store._read_snapshot() as connection:
            user = self._admit(connection, user)
            visible, cache = [], {}
            for entry in self._rows(connection, KINDS[entry_type], user):
                if not self._active(connection, user, entry_type, entry) or not self._visible(connection, user, entry, cache):
                    continue
                if search and search.casefold() not in " ".join(str(value) for value in entry.values()).casefold():
                    continue
                visible.append(self._view(connection, user, entry_type, entry))
            return {"items": visible[offset:offset + limit], "total": len(visible)}

    def command_status(self, user, record_id, action, idempotency_key):
        actions = {"accept": "acceptance", "recognize": "recognition", "collection": "receipt",
                   "reconcile": "match", "reverse": "reverse"}
        if action not in actions or not isinstance(idempotency_key, str) or not idempotency_key.strip() or len(idempotency_key) > 160:
            raise ValueError("无效命令查询。")
        with self.store._read_snapshot() as connection:
            user = self._admit(connection, user)
            record = self.store._get(connection, RECORDS, record_id, user)
            self.records.policy.require(connection, user, record, "read", full=True)
            command_id = stable_id(user.tenant_id, "revenue-command", actions[action], idempotency_key)
            commands = self._rows(connection, COMMANDS, user, "command_id", command_id)
            if not commands:
                return {"found": False, "action": action}
            command = commands[0]
            if command["main_record_id"] != record_id:
                raise ConflictError("该命令标识属于其他业务记录。")
            entry_type = "reversal" if action == "reverse" else actions[action]
            kind = REVERSALS if entry_type == "reversal" else KINDS[entry_type]
            entry = self._ledger(connection, user, kind, command["result_id"])
            records = self._locked(connection, user, self._refs(entry))
            self._require_chain(connection, user, entry, records)
            return {"found": True, "action": action, "result_id": entry["id"], "entry_type": entry_type,
                    "entry": self._view(connection, user, entry_type, entry)}


def install_revenue_routes(app, store, principal, materials=None):
    service = RevenueService(store, materials)

    @app.post("/api/enterprise/revenue/deliverables/{deliverable_id}/accept")
    def accept(deliverable_id: str, body: AcceptDelivery, user=Depends(principal)):
        return service.accept_deliverable(user, deliverable_id, body)

    @app.post("/api/enterprise/revenue/receivables/{receivable_id}/recognize")
    def recognize(receivable_id: str, body: Recognize, user=Depends(principal)):
        return service.recognize_receivable(user, receivable_id, body)

    @app.post("/api/enterprise/revenue/collections")
    def collection(body: RecordCollection, user=Depends(principal)):
        return service.record_collection(user, body)

    @app.post("/api/enterprise/revenue/collections/{receipt_id}/reconcile")
    def reconcile(receipt_id: str, body: Reconcile, user=Depends(principal)):
        return service.reconcile_collection(user, receipt_id, body)

    @app.post("/api/enterprise/revenue/entries/{entry_type}/{entry_id}/reverse")
    def reverse(entry_type: EntryType, entry_id: str, body: Reverse, user=Depends(principal)):
        return service.reverse(user, entry_type, entry_id, body)

    @app.get("/api/enterprise/revenue/summary")
    def summary(record_id: str = Query(min_length=1, max_length=100), user=Depends(principal)):
        return service.summary(user, record_id)

    @app.get("/api/enterprise/revenue/entries")
    def entries(entry_type: EntryType = "acceptance", search: str = Query(default="", max_length=200),
                offset: int = Query(default=0, ge=0), limit: int = Query(default=20, ge=1, le=200), user=Depends(principal)):
        return service.entries(user, entry_type, search, offset, limit)

    @app.get("/api/enterprise/revenue/command-status")
    def command_status(record_id: str = Query(min_length=1, max_length=100),
                       action: str = Query(min_length=1, max_length=20),
                       idempotency_key: str = Query(min_length=1, max_length=160), user=Depends(principal)):
        return service.command_status(user, record_id, action, idempotency_key)

    return service
