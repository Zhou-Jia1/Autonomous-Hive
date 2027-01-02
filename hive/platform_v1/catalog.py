"""Versioned server-owned business contracts, exported from the reviewed registry.

Presence in this catalogue is a schema contract, never a claim that a domain's
stock, financial, personnel or external integration effects have been delivered.
"""
from __future__ import annotations

import copy
import hashlib
import json
from functools import lru_cache
from pathlib import Path

from .contracts import PlatformError

CATALOG_VERSION = 1
CATALOG_PATH = Path(__file__).with_name("catalog.json")
IMPLEMENTED_EFFECTS = frozenset({
    "so.create_invoice", "ar.issue", "ar.reverse", "collection.confirm", "collection.reverse",
    "voucher.post", "voucher.reverse", "period.check", "period.close",
    "master.activate", "opportunity.advance", "opportunity.lose",
    "pr.to_po", "po.approve", "po.cancel", "po.create_receipt", "receipt.post", "receipt.reverse",
    "po.create_invoice", "ap.check", "ap.post", "ap.reverse", "ap.create_payment",
    "quote.accept", "contract.to_order",
    "so.credit_check", "so.approve", "so.cancel", "so.create_delivery", "so.hold", "so.short_close",
    "so.close", "delivery.pick", "delivery.cancel",
})
# Conditional effects must still appear in gaps() when some sources are unsupported.
PARTIAL_EFFECTS = frozenset({"qc.complete", "quote.send", "contract.sign", "contract.terminate",
                             "collection.refund",
                             "payment.execute", "payment.settle", "payment.fail",
                             "delivery.ship", "delivery.deliver", "return.receive", "bank.match", "bank.unmatch"})
DOMAIN_GAPS = {
    "fin.account": "部门、人员辅助核算和多币种折算尚未验证。",
    "fin.period": "本账套结账检查不涵盖外部子账对账。",
    "fin.bank_statement": "支持本币流水预览导入、收款与供应商支出核对、取消匹配。未从银行自动下载。",
    "fin.ap_invoice": "采购订单、合格收货与发票三单匹配，支持价差审批和本币制证。未联网验票。",
    "fin.payment": "人民币供应商线下转账登记，独立复核支出或退回凭证。不会发起银行转账，暂不处理报销和预付。",
    "fin.voucher": "支持本币凭证过账、冲销。业务子账自动制证尚未全部接入。",
    "crm.quote": "支持报价审批、人工送达登记及接受转合同。未接外部发送渠道。",
    "crm.contract": "支持合同审核、人工签署凭据登记及转销售订单。未接电子用印与履约结算。",
    "erp.sales_order": "支持审批、预留、签收转应收及核销回写。限人民币含税订单，未接外部税控。",
    "fin.ar_invoice": "本币内部应收、发货追踪、自动制证与冲销。项目、服务工单与税控平台未联调。",
    "fin.receipt": "收款确认后可核对银行流水。已过账的人民币银行预收可分次核销、撤回或更正，保留原收款明细。退款仅登记和复核，不会发起转账。",
    "erp.delivery": "出库及人工登记签收，按已过账采购成本分月结转。未与物流承运商联调。",
    "erp.sales_return": "支持按批次退货和财务复核释放信用。部分退货须先冲销原收款和应收，未对接自动退款。",
    "erp.purchase_request": "已支持申请审批、按供应商拆单和撤销释放。MRP 自动补料尚未打通。",
    "erp.purchase_order": "支持申请转单、分批收货、开票、应付及实付回写。外币结算暂未接入。",
    "erp.receipt": "已支持分批收货、批次库存、待检及未检冲销。总账暂估凭证与采购退货尚未打通。",
    "mes.inspection": "已支持收货派生的来料检验。生产、退货检验及不合格品处置尚未打通。",
}
SCHEMA_CONFLICTS = frozenset({"erp.bom", "erp.routing"})


@lru_cache(maxsize=1)
def _catalog() -> dict[str, dict]:
    data = json.loads(CATALOG_PATH.read_text(encoding="utf-8"))
    if len(data) != 107 or len({d["key"] for d in data}) != 107:
        raise RuntimeError("Invalid platform business catalogue")
    return {d["key"]: d for d in data}


def definitions() -> list[dict]:
    return copy.deepcopy(list(_catalog().values()))


def definition(key: str) -> dict:
    item = _catalog().get(key)
    if item is None:
        raise PlatformError(404, "ENTITY_NOT_FOUND", "业务对象不存在")
    return copy.deepcopy(item)


def entity_by_path(path: str) -> dict | None:
    clean = path.removeprefix("/api/platform/v1").rstrip("/")
    return next((copy.deepcopy(d) for d in _catalog().values() if d["path"] == clean), None)


def state_editable(defn: dict, state: str) -> bool:
    lifecycle = defn.get("lifecycle")
    return not lifecycle or bool(lifecycle.get("states", {}).get(state, {}).get("editable"))


def transition_for(defn: dict, action: str, state: str) -> dict:
    match = next((t for t in defn.get("lifecycle", {}).get("transitions", [])
                  if t["action"] == action and state in t["from"]), None)
    if match is None:
        raise PlatformError(409, "INVALID_TRANSITION", "当前状态不允许此操作",
                            details={"action": action, "state": state})
    return copy.deepcopy(match)


def catalog_digest() -> str:
    return hashlib.sha256(CATALOG_PATH.read_bytes()).hexdigest()


def gaps() -> list[dict]:
    result = []
    for defn in _catalog().values():
        missing = sorted({t["effect"] for t in defn.get("lifecycle", {}).get("transitions", [])
                          if t.get("effect") and t["effect"] not in IMPLEMENTED_EFFECTS})
        issue = ["业务版本字段与并发版本字段冲突，需合同迁移"] if defn["key"] in SCHEMA_CONFLICTS else []
        # State-only completion is deliberately closed for these domains even if
        # the original browser contract omitted the mandatory economic effect.
        if defn["key"] in DOMAIN_GAPS:
            issue.append(DOMAIN_GAPS[defn["key"]])
        elif defn["system"] not in {"mdm", "crm"}:
            issue.append("领域执行、外部凭据及闭环验收未完成；仅提供草稿与审批基础设施")
        if missing or issue:
            result.append({"entity": defn["key"], "missing_effects": missing, "gaps": issue,
                           "business_complete": False})
    return result


def install_catalog(repo) -> dict:
    """Idempotently persist immutable definitions; no users or business data seeded."""
    digest = catalog_digest()
    with repo.transaction() as c:
        current = repo.get(c, "catalog_manifests", "__platform__", str(CATALOG_VERSION), missing_ok=True)
        if current:
            if current.get("digest") != digest:
                raise PlatformError(409, "CATALOG_DRIFT", "已发布目录内容发生变化，需要新版本迁移")
            return current
        for defn in definitions():
            repo.insert(c, "catalog_definitions", "__platform__", {"definition": defn, "catalog_version": CATALOG_VERSION},
                        document_id=f"{CATALOG_VERSION}.{defn['key']}")
        return repo.insert(c, "catalog_manifests", "__platform__", {"digest": digest, "count": 107},
                           document_id=str(CATALOG_VERSION))
