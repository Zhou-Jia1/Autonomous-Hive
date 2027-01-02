// Generates the backend handoff artifacts from the executable contract kernel (same source the UI uses).
// Use Node 22.14+ with TypeScript transformations enabled for parameter properties.
//   node --experimental-transform-types scripts/export-platform-contract.ts <output-dir> [published-openapi.json]
import { mkdirSync, readFileSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import { buildOpenApi, validateAgainst } from "../src/platform/core/contract.ts";
import { buildMatrix, CATEGORIES, FEATURE_COUNT } from "../src/platform/core/matrix.ts";
import { BASELINE, BASELINE_STATUS_LABEL } from "../src/platform/core/baseline.ts";
import { FLOWS } from "../src/platform/core/flows.ts";
import { POLICIES, ROLES, SOD_RULES } from "../src/platform/core/roles.ts";
import { ENTITIES } from "../src/platform/core/registry.ts";
import { SCOPE_LABEL } from "../src/platform/core/access.ts";

const out = process.argv[2] ?? "output/platform-handoff";
const published = process.argv[3];
mkdirSync(out, { recursive: true });
const csv = (rows: unknown[][]) => "﻿" + rows.map((r) => r.map((x) => `"${String(x ?? "").replace(/"/g, '""')}"`).join(",")).join("\n") + "\n";
const write = (name: string, content: string) => { writeFileSync(join(out, name), content, "utf8"); console.log(`wrote ${name} (${content.length} chars)`); };

// 1. OpenAPI contract (all operations marked x-contract-status: pending).
const spec = buildOpenApi() as { paths: Record<string, Record<string, unknown>>; components: { schemas: Record<string, unknown> }; info: Record<string, unknown> };
write("接口契约-平台-v1-openapi.json", JSON.stringify(spec, null, 2));
const ops = Object.values(spec.paths).reduce((n, m) => n + Object.keys(m).length, 0);

// 2. Only count path + verb matches. Do not infer business support from a router.
let comparison: unknown = null;
if (published) {
  const pub = JSON.parse(readFileSync(published, "utf8")) as { paths: Record<string, Record<string, unknown>> };
  const routes = Object.entries(pub.paths)
    .filter(([url]) => url.startsWith("/api/platform/v1/"))
    .map(([url, verbs]) => ({ url, verbs, parts: url.split("/") }));
  const checks: Array<{method: string; requested: string; match: string; handler: string | null}> = [];
  for (const [url, verbs] of Object.entries(spec.paths)) {
    const requested = "/api/platform/v1" + url;
    const parts = requested.split("/");
    for (const method of Object.keys(verbs)) {
      const match = routes.find(route => Object.hasOwn(route.verbs,method) && route.parts.length === parts.length &&
        route.parts.every((token, i) => token === parts[i] || /^\{[^{}]+\}$/.test(token)));
      const handler = match?.url ?? null;
      const kind = !handler ? "unmatched" : handler === requested ? "exact" :
        handler.replace(/\{[^{}]+\}/g,"{}") === requested.replace(/\{[^{}]+\}/g,"{}") ? "renamed" : "wildcard";
      checks.push({method:method.toUpperCase(), requested, match:kind, handler});
    }
  }
  comparison = {
    platform_paths: routes.length,
    planned_operations: checks.length,
    by_match: Object.fromEntries(["exact","renamed","wildcard","unmatched"].map(kind =>
      [kind, checks.filter(item => item.match === kind).length])),
    note: "Only HTTP verbs and paths are compared. A wildcard may reject an action. Check schemas, permissions, state transitions and side effects independently.",
  };
  write("route-comparison.json", JSON.stringify({ summary: comparison, checks }, null, 2));
}

// 3. Feature status matrix with the original baseline column.
const matrix = buildMatrix(new Set(["erp.sales_order", "fin.account", "fin.payment", "fin.voucher"]));
const flowEntities = new Set(FLOWS.flatMap((f) => f.steps.map((s) => s.entity)));
let k = 0;
const rows = CATEGORIES.flatMap((c, ci) => c.features.map((_, fi) => { const r = matrix[k++]; const b = BASELINE[ci]?.items[fi]; return { ...r, baseline: b?.[1] ?? "unverified", baseline_refs: b?.[2] ?? [], seed_flow_tested: r.entities.some((e) => flowEntities.has(e)), python_backend: "not_implemented" }; }));
write("功能状态矩阵-平台.json", JSON.stringify({ generated_at: new Date().toISOString(), feature_count: FEATURE_COUNT, legend: { frontend: { complete: "专用页面", generic: "元数据通用工作区（列表/详情/表单/流程/附件/共享/历史/导入导出）", partial: "部分（见 note/external）", none: "无" }, backend: { contract_reference: "浏览器内契约参考实现（可执行规格），Python 后端未实现", "contract_reference+existing": "契约参考实现 + 现有已发布接口（live）" }, integration: { contract_mock: "契约模拟", "contract_mock+existing_live": "契约模拟 + 调用现有已发布接口", external_required: "需要外部服务/账号/证书/硬件" }, baseline: BASELINE_STATUS_LABEL }, rows }, null, 2));
write("功能状态矩阵-平台.csv", csv([["编号", "类别", "功能", "English", "原系统基线", "前端", "后端（契约）", "Python 后端", "集成", "测试", "外部依赖", "待决策", "页面", "对象", "接口", "角色", "验收标准"], ...rows.map((r) => [r.id, r.category, r.zh, r.en, BASELINE_STATUS_LABEL[r.baseline], r.frontend, r.backend, "未实现", r.integration, [...r.testing, r.seed_flow_tested ? "seed-flow" : ""].filter(Boolean).join("/"), r.external, r.decision, r.pages.join(" "), r.entities.join(" "), r.apis.join(" "), r.roles.join(" "), r.acceptance.join("；")])]));

// 4. Permission matrix: roles × permissions, data scopes, sensitive fields, systems; policies and SoD.
write("权限矩阵-角色.csv", csv([["角色ID", "角色", "说明", "继承", "默认数据范围", "范围覆盖", "敏感字段", "系统", "高权限", "可委托", "权限码"], ...ROLES.map((r) => [r.id, r.name, r.description, (r.inherits ?? []).join(" "), SCOPE_LABEL[r.scope], Object.entries(r.scopes ?? {}).map(([p, s]) => `${p}=${SCOPE_LABEL[s]}`).join(" "), Object.entries(r.fields ?? {}).map(([c, a]) => `${c}=${a}`).join(" "), r.systems.join(" "), r.privileged ? "是" : "", r.delegable === false ? "否" : "是", r.perms.join(" ")])]));
write("权限策略与职责分离.json", JSON.stringify({ policies: POLICIES, sod: SOD_RULES, scopes: SCOPE_LABEL }, null, 2));

// 5. Entity catalogue: fields, sensitivity, lifecycle, transitions with permissions/guards/effects/workflows.
write("业务对象目录.json", JSON.stringify(ENTITIES.map((d) => ({ key: d.key, name: d.name, system: d.system, path: `/api/platform/v1${d.path}`, scope: d.scope, master: !!d.master, owners: d.owners, numbering: d.numbering ?? null, fields: d.fields.map((f) => ({ key: f.key, label: f.label, type: f.type, required: !!f.required, sensitive: f.sensitive ?? null, ref: f.ref ?? null, formula: f.formula ?? null, unique: !!f.unique })), lines: d.lines ? { key: d.lines.key, fields: d.lines.fields.map((f) => ({ key: f.key, label: f.label, type: f.type, formula: f.formula ?? null })) } : null, lifecycle: d.lifecycle ? { initial: d.lifecycle.initial, states: Object.fromEntries(Object.entries(d.lifecycle.states).map(([k2, s]) => [k2, s.label])), transitions: d.lifecycle.transitions.map((t) => ({ action: t.action, label: t.label, from: t.from, to: t.to, permission: t.permission ?? `${d.key}:${t.action}`, guard: t.guard ?? null, reason: !!t.reason, sensitive: !!t.sensitive, sod: !!t.sod, workflow: t.workflow ?? null, effect: t.effect ?? null, internal: !!t.internal })) } : null, dedupe: d.dedupe ?? null, features: d.features })), null, 2));

// 6. Cross-system flows.
write("跨系统业务链路.json", JSON.stringify(FLOWS, null, 2));

// 7. A small validator smoke test. Entity behavior requires separate checks.
const problems = validateAgainst({ type: "object" }, {}, spec as never);
write("生成摘要.json", JSON.stringify({ generated_at: new Date().toISOString(), openapi: { title: spec.info.title, version: spec.info.version, paths: Object.keys(spec.paths).length, operations: ops, schemas: Object.keys(spec.components.schemas).length, status: "design contract, see route-comparison.json for structural matches" }, route_comparison: comparison, entities: ENTITIES.length, roles: ROLES.length, policies: POLICIES.length, sod_rules: SOD_RULES.length, features: FEATURE_COUNT, flows: FLOWS.length, schema_self_check: problems.length ? problems : "ok" }, null, 2));
