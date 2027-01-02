"""Build a conservative, evidence-linked checklist from the deployed platform catalog."""
import argparse
import csv
from pathlib import Path
import sys
import xml.etree.ElementTree as ET

BUY = ("test_purchase_to_release_and_nonconformance", "test_pg_purchase_stock_and_conflict")
SELL = ("test_quote_accept_to_signed_order_and_release", "test_pg_contract_and_order")
CHECKS = {
    "erp.purchase_request": ("采购申请按供应商拆单及作废释放", ("test_request_split_company_order_cancellation_and_reorder", BUY[1])),
    "erp.purchase_order": ("审批、收货及待检时拦截关闭", BUY),
    "erp.receipt": ("收货过账、分批冲销、库存流水", ("test_split_sku_partial_receipts_reverse_original_allocations", BUY[1])),
    "mes.inspection": ("来料验收、合格放行及不合格隔离", BUY),
    "mes.ncr": ("来料检验生成不合格单", BUY),
    "mdm.supplier": ("采购链供应商准入审批", BUY),
    "mdm.warehouse": ("仓库启用与收货引用", BUY),
    "mdm.item": ("物料启用与收货引用", BUY),
    "mdm.customer": ("客户启用与销售单据引用", SELL),
    "crm.opportunity": ("商机推进和报价接受联动", SELL),
    "crm.quote": ("报价审批、送达登记和客户确认", SELL),
    "crm.contract": ("合同审批、签署登记、生成销售单与终止", SELL),
    "erp.sales_order": ("草稿占用及撤销释放合同额度", SELL),
    "oa.notice": ("审批动态、原单权限及撤权后拒绝",
                  ("test_activity_enforces_current_access_and_never_returns_raw_content",)),
}


def passed(report):
    cases = list(ET.parse(report).iter("testcase"))
    if not cases or any(t.find("failure") is not None or t.find("error") is not None for t in cases):
        raise ValueError("Require a passing test run")
    return {t.get("name") for t in cases if t.find("skipped") is None}


def main():
    cli = argparse.ArgumentParser()
    cli.add_argument("--release", required=True, type=Path)
    cli.add_argument("--sqlite", required=True, type=Path)
    cli.add_argument("--postgres", required=True, type=Path)
    cli.add_argument("--output", required=True, type=Path)
    args = cli.parse_args()
    sys.path.insert(0, str(args.release.resolve()))
    from hive.platform_v1 import catalog
    if Path(catalog.__file__).resolve().parent != args.release.resolve() / "hive/platform_v1":
        raise RuntimeError("Expected the pinned catalog")
    sqlite, pg = passed(args.sqlite), passed(args.postgres)
    gaps = {item["entity"]: item for item in catalog.gaps()}
    count = 0
    with args.output.open("w", newline="", encoding="utf-8-sig") as out:
        writer = csv.writer(out)
        writer.writerow(["系统", "对象", "标识", "接口相对路径", "本轮验证范围", "证据库", "测试名",
                         "已实现的领域动作", "仅部分实现的领域动作", "其余待实现的领域动作", "其他缺口与验收边界"])
        for row in catalog.definitions():
            key = row["key"]
            scope, checks = CHECKS.get(key, ("本轮未单独验收", ()))
            verified = bool(checks) and checks[0] in sqlite and all(t in pg for t in checks[1:])
            count += int(verified)
            effects = {t["effect"] for t in row.get("lifecycle", {}).get("transitions", []) if t.get("effect")}
            full = effects & catalog.IMPLEMENTED_EFFECTS
            partial = effects & catalog.PARTIAL_EFFECTS
            notes = gaps.get(key, {}).get("gaps", [])
            if key == "mes.ncr":
                notes = ["生成后处置与供应商退货未验收"]
            if key == "oa.notice":
                notes = ["覆盖审批与事件读取，未验收公告发布"]
            join = lambda values: "、".join(sorted(values))
            writer.writerow([row["system"], row["name"], key, row["path"],
                             scope if verified else "本轮未单独验收",
                             ("SQLite / PostgreSQL" if len(checks) == 2 else "SQLite") if verified else "",
                             join(checks) if verified else "", join(full), join(partial), join(effects - full - partial),
                             "。".join(notes) or "目录未明确标出其他缺口，仍须逐场景验收"])
    print({"entities": len(catalog.definitions()), "evidence_linked": count, "catalog_flags": len(gaps)})


if __name__ == "__main__":
    main()
