// Unified master data. Each record type has exactly one authoritative owner;
// business modules reference these records instead of keeping copies.
import { CURRENCIES, entity, F, masterLifecycle } from "../meta.ts";

const UOM = "PCS:件|SET:套|KG:千克|M:米|BOX:箱|L:升|H:小时";

export const MASTER = [
  entity({
    key: "mdm.currency", system: "mdm", module: "master", name: "币种", icon: "Coins", path: "/mdm/currencies", master: true, scope: "tenant", owners: ["FIN-GL"],
    titleField: "name", codeField: "code", features: ["FIN-05", "FIN-01"], seed: 0,
    fields: [F.text("code", "币种代码", { required: true, unique: true, list: true, pattern: "^[A-Z]{3}$", patternMsg: "使用 ISO 4217 三位大写代码" }), F.text("name", "名称", { required: true, list: true }), F.text("symbol", "符号", { list: true }), F.int("precision", "金额精度", { min: 0, max: 4, default: 2, list: true })],
    lifecycle: masterLifecycle(),
  }),
  entity({
    key: "mdm.fx_rate", system: "mdm", module: "master", name: "汇率", icon: "ArrowLeftRight", path: "/mdm/fx-rates", master: true, scope: "tenant", owners: ["FIN-GL"],
    titleField: "pair", features: ["FIN-05", "FIN-10"], seed: 0,
    fields: [F.text("pair", "币种对", { system: true, list: true }), F.enum("from", "源币种", CURRENCIES, { required: true, list: true }), F.enum("to", "目标币种", CURRENCIES, { required: true, default: "CNY", list: true }), F.rate("rate", "汇率", { required: true, min: 0, list: true }), F.date("date", "生效日期", { required: true, list: true }), F.enum("source", "来源", "manual:手工维护|pboc:中国人民银行中间价|bank:合作银行", { list: true })],
    dedupe: [["from", "to", "date"]],
  }),
  entity({
    key: "mdm.uom", system: "mdm", module: "master", name: "计量单位", icon: "Ruler", path: "/mdm/uoms", master: true, scope: "tenant", owners: ["IT"],
    titleField: "name", codeField: "code", features: ["CORE-04"], seed: 0,
    fields: [F.text("code", "代码", { required: true, unique: true, list: true }), F.text("name", "名称", { required: true, list: true }), F.enum("category", "类别", "count:数量|weight:重量|length:长度|volume:体积|time:时间", { list: true }), F.rate("ratio", "与基准换算", { default: "1", list: true })],
  }),
  entity({
    key: "mdm.item", system: "mdm", module: "master", name: "物料与产品", icon: "Package", path: "/mdm/items", master: true, scope: "tenant", owners: ["RD", "PUR"],
    titleField: "name", codeField: "code", numbering: "ITM", features: ["CRM-08", "EC-01", "ERP-03", "MES-03"], seed: 36, importable: true, views: ["table", "cards"],
    fields: [
      F.code("code", "物料编码"), F.text("name", "名称", { required: true, list: true, maxLength: 80 }), F.text("spec", "规格型号", { list: true }),
      F.enum("type", "物料类型", "finished:成品|semi:半成品|raw:原材料|spare:备件|service:服务", { required: true, list: true, filter: true }),
      F.enum("uom", "单位", UOM, { required: true, default: "PCS", list: true }), F.text("category", "分类", { filter: true }),
      F.money("price", "标准售价", { list: true, showIf: "type == 'finished' || type == 'spare' || type == 'service'" }), F.money("cost", "标准成本", { sensitive: "financial" }),
      F.qty("safety_stock", "安全库存"), F.int("lead_time_days", "采购/生产提前期（天）", { min: 0, default: 7 }),
      F.bool("lot_tracked", "批次管理", { default: true }), F.bool("inspect_on_receipt", "来料需检验", { default: true, showIf: "type == 'raw' || type == 'spare'" }),
      F.int("warranty_months", "保修期（月）", { min: 0, showIf: "type == 'finished'" }), F.text("barcode", "条码", { unique: true }), F.ref("default_supplier", "默认供应商", "mdm.supplier"),
    ],
    lifecycle: masterLifecycle(), dedupe: [["name", "spec"], ["barcode"]],
  }),
  entity({
    key: "mdm.warehouse", system: "mdm", module: "master", name: "仓库", icon: "Warehouse", path: "/mdm/warehouses", master: true, scope: "company", owners: ["WMS"],
    titleField: "name", codeField: "code", features: ["ERP-03", "MO-11"], seed: 0, views: ["table", "map"],
    fields: [F.text("code", "仓库编码", { required: true, unique: true, list: true }), F.text("name", "名称", { required: true, list: true }), F.enum("type", "仓库类型", "raw:原料仓|finished:成品仓|spare:备件仓|transit:在途仓|quarantine:待检仓", { required: true, list: true }), F.user("manager", "负责人", { list: true }), F.text("address", "地址", { span: 2 }), F.geo("geo", "坐标")],
    lifecycle: masterLifecycle(),
  }),
  entity({
    key: "mdm.customer", system: "mdm", module: "master", name: "客户", icon: "Building", path: "/mdm/customers", master: true, scope: "company", owners: ["SALES", "FIN-ARAP"],
    titleField: "name", codeField: "code", numbering: "CUS", features: ["CRM-01", "CRM-11", "MO-10"], seed: 18, importable: true, views: ["table", "cards", "map"],
    relations: [{ entity: "crm.opportunity", field: "customer", label: "商机" }, { entity: "crm.contract", field: "customer", label: "合同" }, { entity: "erp.sales_order", field: "customer", label: "销售订单" }, { entity: "fin.ar_invoice", field: "customer", label: "应收发票" }, { entity: "svc.ticket", field: "customer", label: "服务工单" }, { entity: "crm.followup", field: "customer", label: "跟进记录" }],
    fields: [
      F.code("code", "客户编码"), F.text("name", "客户名称", { required: true, list: true, maxLength: 100 }), F.text("tax_id", "统一社会信用代码", { unique: true, pattern: "^[0-9A-Z]{18}$", patternMsg: "应为 18 位统一社会信用代码" }),
      F.enum("type", "客户类型", "enterprise:企业|distributor:经销商|government:政企|individual:个人", { required: true, list: true, filter: true }),
      F.enum("industry", "行业", "manufacturing:制造业|energy:能源|retail:零售|healthcare:医疗|education:教育|logistics:物流", { list: true, filter: true }),
      F.enum("level", "客户等级", "A:A 战略|B:B 重点|C:C 普通|D:D 潜在", { list: true, filter: true, default: "C" }),
      F.enum("region", "区域", "east:华东|south:华南|north:华北|west:西部|overseas:海外", { list: true, filter: true }),
      F.money("credit_limit", "信用额度", { sensitive: "financial", list: true }), F.money("credit_used", "已用信用", { system: true, sensitive: "financial" }),
      F.enum("currency", "结算币种", CURRENCIES, { default: "CNY" }), F.enum("payment_terms", "付款条件", "prepaid:预付|net30:月结30天|net60:月结60天|net90:月结90天", { default: "net30" }),
      F.text("contact", "联系人"), F.phone("phone", "联系电话"), F.email("email", "邮箱", { sensitive: "pii" }), F.text("address", "地址", { span: 2 }), F.geo("geo", "坐标"),
      F.user("sales_owner", "客户负责人", { list: true }), F.tags("tags", "标签"),
    ],
    lifecycle: masterLifecycle(), dedupe: [["tax_id"], ["name"]],
  }),
  entity({
    key: "mdm.supplier", system: "mdm", module: "master", name: "供应商", icon: "Truck", path: "/mdm/suppliers", master: true, scope: "company", owners: ["PUR"],
    titleField: "name", codeField: "code", numbering: "SUP", features: ["ERP-01"], seed: 10, importable: true,
    relations: [{ entity: "erp.purchase_order", field: "supplier", label: "采购订单" }, { entity: "fin.ap_invoice", field: "supplier", label: "应付发票" }, { entity: "erp.subcontract", field: "supplier", label: "委外订单" }],
    fields: [
      F.code("code", "供应商编码"), F.text("name", "供应商名称", { required: true, list: true }), F.text("tax_id", "统一社会信用代码", { unique: true, pattern: "^[0-9A-Z]{18}$", patternMsg: "应为 18 位统一社会信用代码" }),
      F.enum("category", "供应类别", "raw:原材料|part:零部件|service:服务|logistics:物流|subcontract:委外加工", { required: true, list: true, filter: true }),
      F.rating("rating", "绩效评级", { list: true }), F.enum("payment_terms", "付款条件", "prepaid:预付|net30:月结30天|net60:月结60天", { default: "net30", list: true }),
      F.int("lead_time_days", "交货周期（天）", { min: 0, default: 10 }), F.date("qualified_until", "资质有效期", { list: true }),
      F.text("bank_name", "开户行"), F.text("bank_account", "银行账号", { sensitive: "credential" }), F.text("contact", "联系人"), F.phone("phone", "联系电话"),
    ],
    lifecycle: masterLifecycle({ workflow: "supplier_admission" }), dedupe: [["tax_id"], ["name"]],
  }),
  entity({
    key: "mdm.equipment", system: "mdm", module: "master", name: "设备", icon: "Cog", path: "/mdm/equipment", master: true, scope: "company", owners: ["EQP"],
    titleField: "name", codeField: "code", numbering: "EQ", features: ["MES-05", "ERP-07", "SVC-09"], seed: 10, views: ["table", "cards", "map"],
    fields: [
      F.code("code", "设备编号"), F.text("name", "设备名称", { required: true, list: true }), F.text("model", "型号", { list: true }), F.dept("workshop", "所属车间", { list: true, filter: true }),
      F.enum("status", "运行状态", "running:运行:success|idle:待机:neutral|maintenance:保养:warning|fault:故障:danger", { list: true, filter: true, default: "idle" }),
      F.num("capacity_per_hour", "额定产能（件/小时）", { min: 0 }), F.date("purchase_date", "购置日期"), F.date("warranty_until", "保修截止"),
      F.date("next_maintenance", "下次保养", { list: true }), F.pct("oee", "OEE", { system: true, list: true }), F.geo("geo", "坐标"),
    ],
    lifecycle: masterLifecycle(),
  }),
];
