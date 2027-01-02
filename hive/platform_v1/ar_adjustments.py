"""Binding checks for customer credits and recorded refunds, in integer cents."""
from .authorization import ReadPermissions
from .contracts import PlatformError
from .finance import JOURNALS, VOUCHER, cents
from .finance_ledger import verify_journal
from .fulfillment import conflict, link
from .persistence import stable_id
from .subledger import REVISIONS

CREDIT = "ar.return_credit"
REFUND = "ar.customer_refund"


def require(ok):
    if not ok:
        conflict("CUSTOMER_ADJUSTMENT_MISMATCH", "退款、预收核销、退货抵减或原始凭证不一致，请核对原单")


def readable(records, c, ctx, row, keys):
    scope = ReadPermissions(records.authorization, ctx, c)
    scope.require(row["entity"] + ":read")
    defn = records._definition(row["entity"])
    if row["company_id"] != ctx.company_id or not scope.visible(row) or any(
        scope.auth.field_access(ctx, defn, field, eff=scope.eff) not in {"read", "write"}
        for field in (*defn["fields"], *(defn.get("lines") or {}).get("fields", [])) if field["key"] in keys
    ):
        raise PlatformError(403, "ADJUSTMENT_FIELDS", "客户结算所需原单或字段受限")


def history_rule(records, c, ctx, version):
    rule = records.repo.get(c, REVISIONS, ctx.tenant_id, stable_id(ctx.company_id, version), missing_ok=True)
    require(rule and rule["company_id"] == ctx.company_id and rule["data_version"] == 1 and rule["enabled"])
    return rule["accounts"]


def original_revision(records, c, ctx, origin):
    ids = [x["id"] for x in origin["links"] if x["entity"] == VOUCHER and x["relation"] == "derived"]
    require(len(ids) == 1)
    voucher = records.repo.get(c, records.collection(VOUCHER), ctx.tenant_id, ids[0], missing_ok=True)
    require(voucher and not voucher.get("deleted_at") and voucher["company_id"] == ctx.company_id)
    if voucher["state"] != "posted":
        conflict("ORIGINAL_NOT_POSTED", "请先完成原单凭证审核和过账")
    binding = records.receivables.posting.verify(c, ctx, voucher)
    require(binding["entity"] == origin["entity"] and binding["source_id"] == origin["id"]
            and voucher["source_ref"] == origin["code"] and link(origin, "source") in voucher["links"])
    verify_journal(records.repo.get(c, JOURNALS, ctx.tenant_id, ids[0], missing_ok=True), voucher)
    return binding["rule_version"]


def verify_entry(records, c, ctx, evidence, origin, vouchers, amounts):
    voucher = vouchers.pop(evidence["voucher_id"], None)
    require(voucher and voucher["company_id"] == ctx.company_id and voucher["state"] not in {"cancelled", "reversed"}
            and voucher["source"] == ("receipt" if evidence["entity"] == REFUND else "ar")
            and voucher["source_ref"] == evidence["code"] and voucher["date"] == evidence["settled_date"]
            and voucher["links"] == [link(origin, "source")])
    binding = records.receivables.posting.verify(c, ctx, voucher)
    require(binding["entity"] == evidence["entity"] and binding["source_id"] == evidence["id"]
            and binding["rule_version"] == evidence["revision"])
    chart = history_rule(records, c, ctx, evidence["revision"])
    expected = [(chart.get(k), n if debit else 0, n if not debit else 0) for k, n, debit in amounts if n]
    actual = [(line["account"], cents(line["debit"], "debit"), cents(line["credit"], "credit"))
              for line in voucher["lines"]]
    require(expected == actual)

