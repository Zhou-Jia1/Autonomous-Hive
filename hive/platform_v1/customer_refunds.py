"""Customer refunds are records of money already sent outside Hive.

A request encumbers a receipt but never moves cash. The corresponding bank
debit, reviewed by someone else, is the only path to a settlement. Undoing
a bank match never undoes a real cash movement.
"""
from __future__ import annotations

from collections import defaultdict
from copy import deepcopy
from uuid import uuid4

from fastapi import Request

from .ar_adjustments import CREDIT, REFUND, history_rule, original_revision, readable, require, verify_entry
from .authorization import ReadPermissions
from .bank import MATCHES, RECEIPT, STATEMENT, _facts, _ref
from .contracts import PlatformError, now_iso, require_version
from .finance import JOURNALS, VOUCHER, cents
from .finance_ledger import _money, company_fields, verify_journal
from .fulfillment import conflict, link
from .payables import normalized
from .persistence import stable_id
from .supplier_payments import INSTRUCTIONS
from .validation import issue

REQUESTS = "ar_customer_refunds"
ROUTES = "ar_refund_references"
SETTLEMENTS = "ar_refund_settlements"
PAID = frozenset({"matched", "paid"})
RECEIPT_FIELDS = {"code", "method", "currency", "customer", "amount", "unapplied", "refunded", "bank_ref",
                  "applied_amount", "received_date"}
BANK_FIELDS = {"ref", "amount", "date", "direction", "counterparty", "matched_ref"}


def _txn(company, reference):
    return stable_id(company, normalized(reference))


def _receipt_basis(receipt):
    return stable_id("refund-source", *(receipt.get(k) for k in (
        "company_id", "id", "code", "amount", "method", "bank_ref", "received_date",
        "applied_amount", "unapplied", "currency", "customer", "lines")))


def _request_basis(row):
    return stable_id("refund-request", *(row[k] for k in (
        "id", "code", "receipt_id", "receipt_hash", "amount", "payee_hash", "reference",
        "revision", "requested_by", "requested_on", "reason")))


def _receipt_amounts(receipt, requests, applications):
    from .advance_book import position
    allocated = position(applications)
    released = cents(receipt.get("released_amount") or "0", "released_amount")
    advance = cents(receipt["unapplied"], "unapplied")
    applied = cents(receipt["applied_amount"], "applied_amount")
    require(advance + applied == cents(receipt["amount"], "amount") and released <= applied + allocated.used)
    held = sum(cents(r["amount"], "amount") for r in requests if r["state"] == "pending")
    returned = sum(cents(r["amount"], "amount") for r in requests if r["state"] in PAID)
    free = advance + released - held - returned - allocated.used - allocated.held
    require(free >= 0 and returned == cents(receipt.get("refunded") or "0", "refunded"))
    return {"advance": _money(advance), "released": _money(released), "held": _money(held),
            "refunded": _money(returned), "available": _money(free),
            "allocated_later": _money(allocated.used), "allocation_held": _money(allocated.held),
            "correction_held": _money(allocated.reversing)}


def _chronological(receipt, releases, payouts):
    # A backdated debit must never draw on a credit that did not exist yet.
    movements = defaultdict(int)
    movements[receipt["received_date"]] += cents(receipt["unapplied"], "unapplied")
    for day, amount in releases:
        movements[day] += amount
    for day, amount in payouts:
        movements[day] -= amount
    available = 0
    for day in sorted(movements):
        available += movements[day]
        if available < 0:
            conflict("REFUND_DATE", "支出日期早于可退余额形成日期，请核对退货结算和银行凭据")


class CustomerRefunds:
    def __init__(self, records):
        self.records, self.repo, self.gl = records, records.repo, records.finance
        self.source = records.purchasing._source

    def _get(self, c, ctx, collection, key):
        result = self.repo.get(c, collection, ctx.tenant_id, key, missing_ok=True)
        if result and result["company_id"] != ctx.company_id:
            conflict("REFUND_SCOPE", "退款不属于当前公司")
        return result

    def _insert(self, c, ctx, collection, key, values):
        return self.repo.insert(c, collection, ctx.tenant_id, values, document_id=key,
                                owner_id=ctx.user_id, dept_id=ctx.dept_id, company_id=ctx.company_id)

    def _replace(self, c, ctx, collection, item, **changes):
        return self.repo.replace(c, collection, ctx.tenant_id, item["id"], {**item, **changes},
                                 expected_version=item["data_version"])

    def find(self, c, ctx, ref):
        route = self._get(c, ctx, ROUTES, _txn(ctx.company_id, ref))
        if not route:
            return None
        item = self._get(c, ctx, REQUESTS, route["request_id"])
        require(item and _ref(item["reference"]) == _ref(ref) and item["basis"] == _request_basis(item))
        return None if item["state"] == "withdrawn" else item

    def _rows(self, c, ctx, receipt):
        rows = self.repo.receipt_refunds(c, ctx.tenant_id, ctx.company_id, receipt["id"])
        require(all(r["state"] in PAID | {"pending", "withdrawn"} and r["requested_by"] == r["owner_id"]
                    and r["basis"] == _request_basis(r) and cents(r["amount"], "amount") > 0
                    and r["receipt_hash"] == _receipt_basis(receipt) for r in rows))
        return rows

    def _releases(self, c, ctx, receipt):
        """Rebuild advance credits from their sources. Only posted credits back cash."""
        posted, waiting, seen = [], 0, set()
        for fact in self.records.credits.credits(c, ctx, receipt):
            allocations = [a for a in fact["allocations"] if a["receipt_id"] == receipt["id"]]
            require(fact["customer"] == receipt["customer"] and fact["id"] not in seen and len(allocations) == 1)
            seen.add(fact["id"])
            amount = cents(allocations[0]["amount"], "amount")
            voucher = self._get(c, ctx, self.records.collection(VOUCHER), fact["voucher_id"])
            require(amount > 0 and voucher and not voucher.get("deleted_at")
                    and voucher["state"] not in {"cancelled", "reversed"})
            binding = self.records.receivables.posting.verify(c, ctx, voucher)
            require(binding["entity"] == CREDIT and binding["source_id"] == fact["id"]
                    and binding["rule_version"] == fact["revision"] and voucher["date"] == fact["settled_date"])
            if voucher["state"] == "posted":
                verify_journal(self._get(c, ctx, JOURNALS, voucher["id"]), voucher)
                posted.append((fact["settled_date"], amount))
            else:
                waiting += amount
        require(sum(n for _, n in posted) + waiting == cents(receipt.get("released_amount") or "0", "released_amount"))
        return posted, waiting

    def active(self, c, ctx, receipt):
        return any(r["state"] != "withdrawn" for r in self._rows(c, ctx, receipt))

    def protects_statement(self, c, ctx, row):
        return row["direction"] == "out" and self.find(c, ctx, row["ref"]) is not None

    def list(self, ctx, receipt_id):
        with self.repo.read() as c:
            row = self.records.get_in_transaction(c, ctx, RECEIPT, receipt_id)
            readable(self.records, c, ctx, row, RECEIPT_FIELDS)
            auth = self.records.authorization
            scope = ReadPermissions(auth, ctx, c)
            allowed = scope.visible(row, "refund")
            if not allowed and not scope.visible(row, "reverse"):
                raise PlatformError(403, "REFUND_SCOPE", "当前任职无客户退款登记或复核权限")
            references = company_fields(auth, scope.eff, STATEMENT, {"ref"})
            rows = self._rows(c, ctx, row)
            _, waiting = self._releases(c, ctx, row)
            result = []
            for item in rows:
                dto = {k: item[k] for k in ("id", "code", "amount", "state", "requested_on")}
                if references:
                    dto["reference"] = item["reference"]
                dto.update(version=item["data_version"],
                           can_withdraw=allowed and item["state"] == "pending" and item["owner_id"] == ctx.user_id)
                if item["state"] in PAID:
                    proof = self._get(c, ctx, SETTLEMENTS, item["id"])
                    require(proof and proof["data_version"] == 1)
                    dto["settled_date"] = proof["settled_date"]
                    voucher = self.repo.get(c, self.records.collection(VOUCHER), ctx.tenant_id,
                                            proof["voucher_id"], missing_ok=True)
                    if voucher and self.records._visible(c, ctx, voucher):
                        dto.update(voucher_id=voucher["id"], voucher_state=voucher["state"])
                result.append(dto)
            applications = self.records.advances.history(c, ctx, row)
            balances = _receipt_amounts(row, rows, applications)
            if not self._allocation_detail_allowed(c, scope, row, applications):
                # Refund staff still need the remaining refundable amount. The
                # detailed split belongs to the linked invoices' read scope.
                for key in ("allocated_later", "allocation_held", "correction_held"):
                    balances.pop(key)
            return {**balances, "unposted_credit": _money(waiting),
                    "version": row["data_version"], "items": result}

    def _allocation_detail_allowed(self, c, scope, receipt, applications):
        from .advances import INVOICE, can_read_balances
        definition = self.records._definition
        if not scope.visible(receipt, "allocate") or not can_read_balances(
                scope, definition(RECEIPT), definition(INVOICE)):
            return False
        ids = {app["invoice_id"] for app in applications}
        invoices = self.repo.get_many(c, self.records.collection(INVOICE), scope.ctx.tenant_id, ids)
        return all(key in invoices and invoices[key]["company_id"] == scope.ctx.company_id
                   and scope.visible(invoices[key]) for key in ids)

    def deposit_proof(self, c, ctx, row):
        require(row["state"] == "confirmed" and row["currency"] == "CNY")
        if row["method"] != "bank":
            conflict("REFUND_METHOD", "当前仅支持已核对银行到账的人民币收款单")
        statements = [x["id"] for x in row["links"] if x["entity"] == STATEMENT and x["relation"] == "derived"]
        if len(statements) != 1:
            conflict("DEPOSIT_UNVERIFIED", "请先完成原收款的银行到账核对")
        statement = self.repo.get(c, self.records.collection(STATEMENT), ctx.tenant_id, statements[0], missing_ok=True)
        require(statement and not statement.get("deleted_at") and statement["company_id"] == ctx.company_id)
        evidence = self._get(c, ctx, MATCHES, stable_id(STATEMENT, statement["id"]))
        require(statement["state"] == "matched" and statement["direction"] == "in"
                and statement["matched_ref"] == row["code"] and statement["links"] == [link(row, "source")]
                and statement["ref"] == row["bank_ref"] and statement["date"] == row["received_date"]
                and cents(statement["amount"], "amount") == cents(row["amount"], "amount")
                and evidence and evidence["active"] and evidence["source_id"] == row["id"]
                and evidence["statement_id"] == statement["id"]
                and evidence["proof"] == self.records.bank._proof(statement, row))

    def _payee(self, c, ctx, row):
        customer = self.source(c, ctx, "mdm.customer", row["customer"])
        name = _ref(customer.get("name") or "")
        require(name)
        return stable_id(row["customer"], name)

    def request(self, c, ctx, row, payload):
        readable(self.records, c, ctx, row, RECEIPT_FIELDS)
        self.deposit_proof(c, ctx, row)
        ref = payload.get("bank_ref")
        if not isinstance(ref, str) or not ref.strip() or len(ref) > 128 or not ref.isprintable():
            issue("bank_ref", "reference", "请填写待核对的银行支出流水号，最长 128 字")
        ref = ref.strip()
        amount = cents(payload.get("amount"), "amount")
        self._releases(c, ctx, row)
        applications = self.records.advances.history(c, ctx, row)
        free = _receipt_amounts(row, self._rows(c, ctx, row), applications)["available"]
        if amount <= 0 or amount > cents(free, "amount"):
            issue("amount", "refund_limit", "退款金额须大于零且不超过扣除在途申请后的可退余额")
        key = _txn(ctx.company_id, ref)
        if (self._get(c, ctx, INSTRUCTIONS, key) or self.find(c, ctx, ref)
                or _ref(ref) == _ref(row["bank_ref"])):
            conflict("REFUND_REFERENCE", "该交易号已有登记，请核对原记录")
        version = original_revision(self.records, c, ctx, row)
        if not history_rule(self.records, c, ctx, version).get("advance"):
            conflict("REFUND_RULE", "原记账规则缺少预收科目，暂不能登记退款")
        identifier = uuid4().hex
        request = {"entity": REFUND, "id": identifier, "code": "RF-" + identifier[:16].upper(),
                   "receipt_id": row["id"], "receipt_hash": _receipt_basis(row),
                   "amount": _money(amount), "reference": ref, "revision": version,
                   "payee_hash": self._payee(c, ctx, row), "requested_by": ctx.user_id,
                   "requested_on": self.gl.today(), "reason": payload["reason"].strip(), "state": "pending"}
        request["basis"] = _request_basis(request)
        self._insert(c, ctx, REQUESTS, identifier, request)
        route = self._get(c, ctx, ROUTES, key)
        if route:
            self._replace(c, ctx, ROUTES, route, request_id=identifier)
        else:
            self._insert(c, ctx, ROUTES, key, {"request_id": identifier})
        return self.records._save(c, ctx, self.records._definition(RECEIPT), deepcopy(row),
                                  "refund_pending", row, reason=request["code"])

    def withdraw(self, ctx, receipt_id, request_id, body, idem):
        if (set(body) != {"version", "request_version", "reason", "confirmed"}
                or body["confirmed"] is not True or not isinstance(body["reason"], str)
                or not 1 <= len(body["reason"].strip()) <= 500):
            issue("reason", "required", "请确认撤回尚未核对的退款登记并填写原因")
        version, revision = require_version(body["version"]), require_version(body["request_version"])

        def run(c, defn):
            row = self.records.get_in_transaction(c, ctx, RECEIPT, receipt_id, action="refund")
            self.records._check_version(row, version)
            readable(self.records, c, ctx, row, RECEIPT_FIELDS)
            item = self._get(c, ctx, REQUESTS, request_id)
            if not item or item["receipt_id"] != row["id"] or item["owner_id"] != ctx.user_id:
                raise PlatformError(404, "NOT_FOUND", "未找到本人的退款登记")
            if item["state"] != "pending" or item["data_version"] != revision:
                conflict("REFUND_STATE", "退款登记状态已变化，请重新核对")
            self._replace(c, ctx, REQUESTS, item, state="withdrawn", withdrawn_at=now_iso(),
                          withdrawn_reason=body["reason"].strip())
            return self.records._save(c, ctx, defn, deepcopy(row), "refund_withdrawn", row, reason=item["code"])

        return self.records._write(ctx, RECEIPT, "refund", {"id": receipt_id, "withdraw": request_id,
                                   "body": body}, idem, run)

    def _proof(self, c, ctx, item, row):
        proof = self._get(c, ctx, SETTLEMENTS, item["id"])
        require(proof and proof["data_version"] == 1 and item["basis"] == _request_basis(item)
                and proof["basis"] == item["basis"] and proof["statement_id"] == row["id"]
                and proof["reviewed_by"] == proof["owner_id"] and proof["receipt_id"] == item["receipt_id"]
                and proof["entity"] == REFUND and proof["code"] == item["code"]
                and item["payee_hash"] == stable_id(proof["customer"], _ref(row.get("counterparty") or ""))
                and proof["reviewed_by"] != item["requested_by"] and row["direction"] == "out"
                and proof["settled_date"] == row["date"] and row["ref"] == item["reference"]
                and proof["amount"] == item["amount"] and proof["revision"] == item["revision"]
                and cents(row["amount"], "amount") == cents(item["amount"], "amount")
                and proof["bank_hash"] == stable_id(row["id"], _facts(row), item["basis"]))
        return proof

    def _settle(self, c, ctx, item, receipt, bank):
        if (item["reference"] != bank["ref"] or bank["date"] < receipt["received_date"]
                or item["payee_hash"] != self._payee(c, ctx, receipt)
                or item["payee_hash"] != stable_id(receipt["customer"], _ref(bank.get("counterparty") or ""))
                or cents(bank["amount"], "amount") != cents(item["amount"], "amount")):
            conflict("REFUND_BANK_MISMATCH", "请核对退款的交易号、金额、日期和客户户名")
        require(item["receipt_hash"] == _receipt_basis(receipt) and item["data_version"] == 1
                and item["revision"] == original_revision(self.records, c, ctx, receipt))
        requests = self._rows(c, ctx, receipt)
        from .advance_book import movements
        applications = self.records.advances.history(c, ctx, receipt)
        amounts = _receipt_amounts(receipt, requests, applications)
        releases, waiting = self._releases(c, ctx, receipt)
        committed = cents(amounts["allocated_later"], "amount") + cents(amounts["allocation_held"], "amount")
        if waiting and (committed + cents(amounts["refunded"], "refunded") + cents(item["amount"], "amount")
                        > cents(amounts["advance"], "advance") + sum(n for _, n in releases)):
            conflict("CREDIT_NOT_POSTED", "请先完成对应退货抵减凭证的审核及过账，再核对银行退款")
        payouts = [(bank["date"], cents(item["amount"], "amount")), *movements(applications)]
        for previous in requests:
            if previous["state"] in PAID:
                result = self._get(c, ctx, SETTLEMENTS, previous["id"])
                require(result and result["data_version"] == 1)
                payouts.append((result["settled_date"], cents(previous["amount"], "amount")))
        _chronological(receipt, releases, payouts)
        proof = {"id": item["id"], "entity": REFUND, "code": item["code"], "customer": receipt["customer"],
                 "amount": item["amount"], "receipt_id": receipt["id"], "basis": item["basis"],
                 "settled_date": bank["date"], "revision": item["revision"], "statement_id": bank["id"],
                 "bank_hash": stable_id(bank["id"], _facts(bank), item["basis"]),
                 "reviewed_by": ctx.user_id, "reviewed_at": now_iso(), "links": []}
        voucher = self.records.receivables.posting.draft(c, ctx, proof, origin=receipt, revision=item["revision"])
        proof["voucher_id"] = voucher["id"]
        self._insert(c, ctx, SETTLEMENTS, item["id"], proof)
        revised = deepcopy(receipt)
        revised["refunded"] = _money(cents(amounts["refunded"], "refunded") + cents(item["amount"], "amount"))
        revised["links"].append(link(voucher, "refund"))
        self.records._save(c, ctx, self.records._definition(RECEIPT), revised, "refund_settled",
                           receipt, reason=item["code"])
        return proof

    def reconcile(self, c, ctx, item, row, action, confirmed):
        readable(self.records, c, ctx, row, BANK_FIELDS)
        receipt = self.source(c, ctx, RECEIPT, item["receipt_id"])
        readable(self.records, c, ctx, receipt, RECEIPT_FIELDS)
        self.records._authorize(c, ctx, RECEIPT + ":reverse", receipt)
        if ctx.user_id in {item["requested_by"], receipt["created_by"]}:
            raise PlatformError(403, "SOD_VIOLATION", "退款登记或原收款经办人不能复核、解除或重新关联该笔退款")
        self.deposit_proof(c, ctx, receipt)
        key = stable_id(STATEMENT, row["id"])
        prior = self._get(c, ctx, MATCHES, key)
        source = link(receipt, "source")
        if action == "match":
            if not confirmed:
                issue("confirm", "required", "请明确确认登记的客户退款支出")
            require(row["state"] == "unmatched" and not row["links"] and not row.get("matched_ref")
                    and not (prior and prior["active"]) and item["state"] in {"pending", "paid"})
            if item["state"] == "pending":
                proof = self._settle(c, ctx, item, receipt, row)
            else:
                proof = self._proof(c, ctx, item, row)
            row["matched_ref"] = item["code"]
            row["links"].append(source)
            state = "matched"
        else:
            proof = self._proof(c, ctx, item, row)
            require(row["state"] == item["state"] == "matched" and prior and prior["active"]
                    and prior.get("source_kind") == REFUND and prior["source_id"] == item["id"]
                    and prior["proof"] == proof["bank_hash"] and row["matched_ref"] == item["code"]
                    and row["links"] == [source])
            row.update(matched_ref=None, links=[])
            state = "paid"
        values = {"statement_id": row["id"], "source_kind": REFUND, "source_id": item["id"],
                  "proof": proof["bank_hash"], "active": action == "match", "actor_id": ctx.user_id}
        if prior:
            self._replace(c, ctx, MATCHES, prior, **values)
        else:
            self._insert(c, ctx, MATCHES, key, values)
        self._replace(c, ctx, REQUESTS, item, state=state)
        return True

    def bank_control(self, c, ctx, bank, match):
        item = self.find(c, ctx, bank["ref"])
        require(item and item["id"] == match["source_id"] and item["state"] == "matched"
                and bank["matched_ref"] == item["code"] and bank["links"] == [
                    {"entity": RECEIPT, "id": item["receipt_id"], "relation": "source"}])
        require(self._proof(c, ctx, item, bank)["bank_hash"] == match["proof"])

    def control(self, c, ctx, period, receipts, vouchers, releases, applications):
        """Rebuild refund totals from independent requests, bank matches and journals."""
        by_receipt, payouts = defaultdict(list), defaultdict(list)
        paid = held = pending = unmatched = 0
        results = {r["id"]: r for r in self.repo.scan(c, SETTLEMENTS, ctx.tenant_id)
                   if r["company_id"] == ctx.company_id}
        for item in self.repo.scan(c, REQUESTS, ctx.tenant_id):
            if item["company_id"] != ctx.company_id:
                continue
            receipt = receipts.get(item["receipt_id"])
            require(receipt and item["basis"] == _request_basis(item) and item["requested_by"] == item["owner_id"])
            if item["state"] == "withdrawn":
                continue
            require(receipt["state"] == "confirmed" and _receipt_basis(receipt) == item["receipt_hash"]
                    and self.find(c, ctx, item["reference"]) == item and _ref(item["reference"]) != _ref(receipt["bank_ref"]))
            self.deposit_proof(c, ctx, receipt)
            require(original_revision(self.records, c, ctx, receipt) == item["revision"])
            by_receipt[receipt["id"]].append(item)
            n = cents(item["amount"], "amount")
            require(n > 0)
            if item["state"] == "pending":
                if item["requested_on"][:7] == period:
                    held += n
                    pending += 1
                continue
            proof = results.pop(item["id"], None)
            require(item["state"] in PAID and proof and proof["receipt_id"] == receipt["id"]
                    and proof["customer"] == receipt["customer"] and proof["code"] == item["code"]
                    and proof["reviewed_by"] != receipt["created_by"])
            bank = self.source(c, ctx, STATEMENT, proof["statement_id"])
            self._proof(c, ctx, item, bank)
            payouts[receipt["id"]].append((proof["settled_date"], n))
            require((item["state"] == "matched") == (bank["state"] == "matched")
                    and link({"id": proof["voucher_id"], "entity": VOUCHER}, "refund") in receipt["links"])
            verify_entry(self.records, c, ctx, proof, receipt, vouchers,
                         [("advance", n, True), ("bank", n, False)])
            if proof["settled_date"][:7] == period:
                paid += n
                unmatched += int(item["state"] != "matched")
        require(not results)
        for row in receipts.values():
            if row["state"] == "confirmed":
                from .advance_book import movements
                history = applications.get(row["id"], ())
                _receipt_amounts(row, by_receipt[row["id"]], history)
                _chronological(row, releases.get(row["id"], ()), payouts[row["id"]] + movements(history))
        if not (paid or pending):
            return {}
        return {"refunds": _money(paid), "refund_held": _money(held),
                "pending_refunds": pending, "unmatched_refunds": unmatched}


def install_refunds(router, services, context):
    path = "/finance/receipts/{receipt_id}/refunds"

    @router.get(path)
    def customer_refunds(request: Request, receipt_id: str):
        return services.records.refunds.list(context(request), receipt_id)

    @router.post(path + "/{refund_id}/withdraw")
    def withdraw_refund(request: Request, receipt_id: str, refund_id: str, body: dict):
        return services.records.refunds.withdraw(context(request), receipt_id, refund_id, body,
                                                request.headers.get("Idempotency-Key"))


