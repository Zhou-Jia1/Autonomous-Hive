"""Independent checks for the synthetic business probe's two SQLite files."""
from __future__ import annotations

from base64 import b64decode
from decimal import Decimal
import hashlib
import json

from cryptography.exceptions import InvalidSignature

if __package__:
    from .verify_delivery_evidence import verify
else:
    from verify_delivery_evidence import verify


def delivery_proofs(c, peer, expected, fingerprint=None):
    """Match both signed copies to the actual platform event and final peer index."""
    receivers = c.execute("SELECT tenant_id,id,public_key,entity FROM platform_receivers").fetchall()
    if len(receivers) != 1:
        return False
    tenant, receiver, key, entity = receivers[0]
    actual = hashlib.sha256(b64decode(key, validate=True)).hexdigest()
    if fingerprint is not None and fingerprint != actual:
        return False
    source = {}
    for row in c.execute("""
        SELECT e.event_id,e.company_id,e.dept_id,e.created_at,e.topic,e.resource_id,e.source_version,
               a.receipt_id,a.statement,a.signature,r.statement,r.signature,r.result_id,d.challenge
        FROM platform_dispatch d
        JOIN platform_events e ON e.tenant_id=d.tenant_id AND e.event_id=d.event_id
        JOIN platform_receiver_acks a ON d.tenant_id=a.tenant_id AND d.receiver_id=a.receiver_id
            AND d.event_id=a.event_id AND a.result_state='confirmed'
        JOIN platform_receiver_results r ON d.tenant_id=r.tenant_id AND d.receiver_id=r.receiver_id
            AND d.event_id=r.event_id AND a.receipt_id=r.receipt_id AND r.observed_version=e.source_version
        WHERE d.tenant_id=? AND d.receiver_id=? AND d.state='confirmed' AND d.attempts=1
            AND r.outcome='applied' AND r.effect='metadata_index'
    """, (tenant, receiver)):
        source[row[0]] = row
    if len(source) != 2 * expected:
        return False
    indexes = {}
    for key_id, ref, digest, raw, first, second in peer.execute("""
        SELECT i.id,i.receipt_id,i.digest,i.event,f.ack,f.result
        FROM inbox i JOIN feedback f ON i.id=f.id WHERE f.state='done' AND f.project=1
    """):
        event = json.loads(raw)
        row = source.pop(event["event_id"], None)
        if not row:
            return False
        eid, company, dept, stamp, topic, resource, version, receipt, ack, signature, result, proof, rid, challenge = row
        if event != {"schema": "hive.document.v1", "tenant_id": tenant, "company_id": company, "dept_id": dept,
                     "receiver_id": receiver, "entity": entity, "event_id": eid, "created_at": stamp,
                     "topic": topic, "resource_id": resource, "source_version": version}:
            return False
        bundle = {"public_key": key, "algorithm": "Ed25519", "event": event,
                  "acceptance": {"statement": ack, "signature": signature},
                  "application": {"statement": result, "signature": proof}}
        verified = verify(bundle, fingerprint or actual, event_id=eid)
        if (not key_id or verified["receipt_id"] != ref or ref != receipt or verified["application"]["result_id"] != rid
                or verified["application"]["effect"] != "metadata_index"
                or verified["application"]["outcome"] != "applied"
                # Acknowledgement consumes the live challenge. The signed
                # original is retained in both copies checked below.
                or challenge is not None or json.loads(ack)["digest"] != digest):
            return False
        for original, sig, local in ((ack, signature, first), (result, proof, second)):
            statement = json.loads(original)
            copy = {k: v for k, v in statement.items() if k not in {"schema", "event_id", "receiver_id"}}
            if json.loads(local) != {**copy, "signature": sig}:
                return False
        revisions = indexes.setdefault(resource, {})
        if version in revisions:
            return False
        revisions[version] = {"tenant_id": tenant, "receiver_id": receiver, "entity": entity,
                              "resource_id": resource, "source_version": version, "topic": topic,
                              "event_id": eid, "deleted": False}
    if source or len(indexes) != expected or any(set(r) != {1, 2} for r in indexes.values()):
        return False
    for t, r, kind, resource, version, entry in peer.execute(
            "SELECT tenant_id,receiver_id,entity,resource_id,version,entry FROM document_index"):
        if (t, r, kind, version) != (tenant, receiver, entity, 2) or resource not in indexes:
            return False
        if json.loads(entry) != indexes.pop(resource)[2]:
            return False
    return not indexes


def verified_deliveries(c, peer, expected, fingerprint):
    try:
        return delivery_proofs(c, peer, expected, fingerprint)
    except (ValueError, KeyError, TypeError, InvalidSignature):
        return False


def one_journal(source, vouchers, kind):
    ids = [ref["id"] for ref in source["links"] if ref["entity"] == "fin.voucher" and ref["relation"] == "derived"]
    if len(ids) != 1 or source.get("voucher_id", ids[0]) != ids[0]:
        return False
    journal = vouchers.pop(ids[0], None)
    return bool(journal and journal["source"] == kind and journal["source_ref"] == source["code"])


def financial_chain(rows, expected, vouchers):
    """Prove every round's four postings, credit and two matching bank entries are unique."""
    cash = rows("records.fin.receipt")
    invoices = rows("records.fin.ar_invoice")
    refunds = rows("ar_customer_refunds")
    paid = rows("ar_refund_settlements")
    credits = rows("ar_return_credits")
    orders = rows("records.erp.sales_order")
    bank = rows("records.fin.bank_statement")
    periods = list(rows("records.fin.period").values())
    if (len(periods) != 1 or len(bank) != expected * 2 or set(refunds) != set(paid)
            or any(len(s) != expected for s in (cash, invoices, refunds, paid, credits, orders))):
        return False
    actual = dict(vouchers)
    transfers = {row["receipt_id"]: key for key, row in refunds.items()}
    refs = {row["ref"]: key for key, row in bank.items()}
    numbers = {str(i) for i in range(1, expected + 1)}
    for credit in credits.values():
        if len(credit["allocations"]) != 1:
            return False
        part = credit["allocations"][0]
        r, i = part["receipt_id"], credit["invoice_id"]
        payment, inv = cash.pop(r, None), invoices.pop(i, None)
        order = orders.pop(credit["order_id"], None)
        rid = transfers.get(r)
        if not payment or not inv or not order or rid is None:
            return False
        reference = payment["bank_ref"]
        seq = reference.removeprefix("IN-")
        if seq not in numbers or reference != "IN-" + seq:
            return False
        numbers.remove(seq)
        refund, settlement = refunds[rid], paid[rid]
        income = bank.pop(refs.get(reference), None)
        expense = bank.pop(settlement["statement_id"], None)
        if (not income or not expense or income["state"] != "matched" or expense["state"] != "matched"
                or income["direction"] != "in" or expense["direction"] != "out"
                or income["matched_ref"] != payment["code"] or expense["matched_ref"] != refund["code"]
                or expense["ref"] != "OUT-" + seq or refund["reference"] != expense["ref"]
                or payment["state"] != "confirmed" or inv["state"] != "paid"
                or settlement["receipt_id"] != r or settlement["code"] != refund["code"]
                or settlement["reviewed_by"] == refund["requested_by"]
                or inv["sales_order"] != credit["order_id"] or len(payment["lines"]) != 1
                or payment["lines"][0]["invoice"] != i
                or any(doc["customer"] != payment["customer"] for doc in (credit, inv, settlement, order))):
            return False
        if not (Decimal(income["amount"]) == Decimal(payment["amount"]) == Decimal(payment["applied_amount"])
                == Decimal(payment["lines"][0]["amount"]) == 12
                and Decimal(expense["amount"]) == Decimal(refund["amount"]) == Decimal(part["amount"])
                == Decimal(payment["refunded"]) == Decimal(payment["released_amount"])
                == Decimal(settlement["amount"]) == 3
                and Decimal(order["invoiced_amount"]) == Decimal(order["received_amount"]) == 9):
            return False
        if not all(one_journal(source, actual, kind) for source, kind in
                   ((inv, "ar"), (credit, "ar"), (payment, "receipt"), (settlement, "receipt"))):
            return False
    period, = periods
    checks = period["close_checks"]
    totals = checks["sales"]
    return bool(not numbers and not bank and not actual and period["state"] == "closed"
                and not checks["blocking"] and checks["posted_vouchers"] == 4 * expected
                and checks["unposted_vouchers"] == 0 and checks["debit"] == checks["credit"]
                and Decimal(totals["invoice_total"]) == 18 * expected
                and Decimal(totals["return_credit"]) == 9 * expected
                and Decimal(totals["cash_received"]) == Decimal(checks["bank"]["verified_income"]) == 12 * expected
                and Decimal(totals["refunds"]) == Decimal(checks["bank"]["verified_expense"]) == 3 * expected)


