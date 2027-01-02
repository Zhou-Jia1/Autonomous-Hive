// OpenAPI 3.1 generator for /api/platform/v1. Entity operations are derived
// from the same metadata the contract mock executes; platform operations
// (workflow, AI, testing, org/IAM, designs, integrations) are declared here.
// Every operation carries x-permission and x-contract-status: pending.
import { ENTITIES, API_PREFIX } from "./registry.ts";
import type { EntityDef, FieldDef } from "./types.ts";

type Json = Record<string, unknown>;
const ref = (name: string) => ({ $ref: `#/components/schemas/${name}` });
const pascal = (key: string) => key.split(/[._]/).map((p) => p[0].toUpperCase() + p.slice(1)).join("");

function fieldSchema(f: FieldDef): Json {
  const base: Json = { title: f.label };
  switch (f.type) {
    case "money": case "qty": case "rate": Object.assign(base, { type: "string", pattern: "^-?\\d+(\\.\\d+)?$", "x-decimal": { money: 2, qty: 4, rate: 6 }[f.type], description: "十进制字符串，避免浮点误差" }); break;
    case "int": Object.assign(base, { type: "integer" }); break;
    case "number": case "percent": case "rating": Object.assign(base, { type: "number" }); break;
    case "bool": Object.assign(base, { type: "boolean" }); break;
    case "date": Object.assign(base, { type: "string", format: "date", description: "业务日期（租户时区 Asia/Shanghai）" }); break;
    case "datetime": Object.assign(base, { type: "string", format: "date-time", description: "ISO 8601，存储为 UTC" }); break;
    case "time": Object.assign(base, { type: "string", pattern: "^\\d{2}:\\d{2}$" }); break;
    case "enum": Object.assign(base, { type: "string", enum: f.options?.map((o) => o.value), "x-enum-labels": Object.fromEntries((f.options ?? []).map((o) => [o.value, o.label])) }); break;
    case "multi": Object.assign(base, { type: "array", items: { type: "string", enum: f.options?.map((o) => o.value) } }); break;
    case "tags": Object.assign(base, { type: "array", items: { type: "string" } }); break;
    case "json": Object.assign(base, { type: "object", additionalProperties: true }); break;
    case "ref": Object.assign(base, { type: "string", "x-ref-entity": f.ref, description: `引用 ${f.ref} 的 id；主数据须为生效状态，且调用方须有权读取` }); break;
    case "user": case "dept": case "company": Object.assign(base, { type: "string", "x-ref-org": f.type }); break;
    case "email": Object.assign(base, { type: "string", format: "email" }); break;
    default: Object.assign(base, { type: "string" });
  }
  if (f.maxLength) base.maxLength = f.maxLength;
  if (f.pattern && !base.pattern) base.pattern = f.pattern;
  if (f.min !== undefined && base.type !== "string") base.minimum = Number(f.min);
  if (f.max !== undefined && base.type !== "string") base.maximum = Number(f.max);
  if (f.system || f.formula) base.readOnly = true;
  if (f.formula) base["x-formula"] = f.formula;
  if (f.sensitive) base["x-sensitivity"] = f.sensitive;
  if (f.showIf) base["x-show-if"] = f.showIf;
  if (f.requiredIf) base["x-required-if"] = f.requiredIf;
  if (f.unique) base["x-unique"] = "company";
  return base;
}

function entitySchemas(def: EntityDef): Record<string, Json> {
  const name = pascal(def.key);
  const props: Json = Object.fromEntries(def.fields.map((f) => [f.key, fieldSchema(f)]));
  if (def.lines) props.lines = { type: "array", minItems: def.lines.min ?? 0, items: { type: "object", properties: Object.fromEntries(def.lines.fields.map((f) => [f.key, fieldSchema(f)])), required: def.lines.fields.filter((f) => f.required && !f.formula && !f.system).map((f) => f.key) } };
  const required = def.fields.filter((f) => f.required && !f.system && !f.formula && !f.requiredIf).map((f) => f.key);
  return {
    [name]: { title: def.name, allOf: [ref("RecordMeta"), { type: "object", properties: { ...props, state: { type: "string", enum: def.lifecycle ? Object.keys(def.lifecycle.states) : ["active"], "x-enum-labels": def.lifecycle ? Object.fromEntries(Object.entries(def.lifecycle.states).map(([k, s]) => [k, s.label])) : undefined }, ext: { type: "object", additionalProperties: true, description: "无代码扩展属性，按已发布表单设计校验" } } }], "x-entity": def.key, "x-master-data": !!def.master, "x-owners": def.owners, "x-default-scope": def.scope },
    [`${name}Input`]: { type: "object", additionalProperties: false, properties: Object.fromEntries(Object.entries({ ...props, ext: { type: "object" }, scope: { type: "string", enum: ["private", "department", "company"] }, company_id: { type: "string", description: "共享服务中心可为下属法人公司代建" } }).filter(([k]) => { const f = def.fields.find((x) => x.key === k); return !f || (!f.system && !f.formula); })), required },
    [`${name}Page`]: { allOf: [ref("Page"), { type: "object", properties: { items: { type: "array", items: ref(name) } } }] },
  };
}

const errorResponses = { "400": { $ref: "#/components/responses/Error" }, "401": { $ref: "#/components/responses/Error" }, "403": { $ref: "#/components/responses/Error" }, "404": { $ref: "#/components/responses/Error" }, "409": { $ref: "#/components/responses/Error" }, "422": { $ref: "#/components/responses/Error" }, "429": { $ref: "#/components/responses/Error" } };
const ok = (schema: Json, status = "200", description = "成功") => ({ [status]: { description, content: { "application/json": { schema } } }, ...errorResponses });
const body = (schema: Json, required = true) => ({ required, content: { "application/json": { schema } } });
const idem = { $ref: "#/components/parameters/IdempotencyKey" };
const op = (summary: string, permission: string, extra: Json = {}) => ({ summary, "x-permission": permission, "x-contract-status": "pending", security: [{ oidc: [] }, { session: [] }], ...extra });

export function buildOpenApi(): Json {
  const paths: Record<string, Json> = {};
  const schemas: Record<string, Json> = {
    Error: { type: "object", required: ["error"], properties: { error: { type: "object", required: ["code", "message", "status", "request_id"], properties: { code: { type: "string", examples: ["VALIDATION_FAILED", "VERSION_CONFLICT", "FORBIDDEN", "POLICY_DENIED", "OUT_OF_SCOPE", "SOD_VIOLATION", "INVALID_TRANSITION", "GUARD_FAILED", "STOCK_INSUFFICIENT", "PERIOD_CLOSED", "BUDGET_EXCEEDED", "DUPLICATE", "IDEMPOTENCY_KEY_REUSED", "QUOTA_EXCEEDED"] }, message: { type: "string", description: "面向用户的中文说明" }, status: { type: "integer" }, request_id: { type: "string" }, fields: { type: "array", items: { type: "object", properties: { field: { type: "string", description: "如 lines[0].qty 或 ext.stock_code" }, code: { type: "string" }, message: { type: "string" } } } }, details: { type: "object", additionalProperties: true }, retryable: { type: "boolean" } } } } },
    Page: { type: "object", required: ["items", "total", "offset", "limit"], properties: { items: { type: "array", items: {} }, total: { type: "integer" }, offset: { type: "integer" }, limit: { type: "integer", maximum: 200 }, state_counts: { type: "object", additionalProperties: { type: "integer" } }, data_scope: { type: ["string", "null"], enum: ["self", "department", "department_tree", "company", "tenant", "custom", null] } } },
    RecordMeta: { type: "object", required: ["id", "entity", "tenant_id", "company_id", "dept_id", "owner_id", "scope", "state", "version", "created_at", "updated_at"], properties: { id: { type: "string" }, entity: { type: "string" }, tenant_id: { type: "string" }, company_id: { type: "string" }, dept_id: { type: "string" }, owner_id: { type: "string" }, scope: { type: "string", enum: ["private", "department", "company", "tenant", "shared"] }, state: { type: "string" }, version: { type: "integer", description: "乐观锁版本" }, created_at: { type: "string", format: "date-time" }, created_by: { type: "string" }, updated_at: { type: "string", format: "date-time" }, updated_by: { type: "string" }, links: { type: "array", items: ref("DocLink") }, shares: { type: "array", items: ref("Share") }, participants: { type: "array", items: { type: "string" } }, _access: { type: "object", additionalProperties: { type: "string", enum: ["none", "mask", "read", "write"] }, description: "字段访问级别（按调用方计算）" }, _actions: { type: "array", items: ref("ActionInfo") }, _editable: { type: "array", items: { type: "string" } }, _via: { type: "string", description: "调用方可见此记录的依据" } } },
    DocLink: { type: "object", properties: { entity: { type: "string" }, id: { type: "string" }, code: { type: "string" }, relation: { type: "string", enum: ["source", "derived", "related"] } } },
    Share: { type: "object", properties: { id: { type: "string" }, to: { type: "object", properties: { type: { type: "string", enum: ["user", "department", "role", "company"] }, id: { type: "string" } } }, access: { type: "string", enum: ["read", "comment", "edit"] }, reason: { type: "string" }, expires_at: { type: ["string", "null"], format: "date" }, revoked_at: { type: ["string", "null"] } } },
    ActionInfo: { type: "object", properties: { action: { type: "string" }, label: { type: "string" }, to: { type: "string" }, reason: { type: "boolean" }, sensitive: { type: "boolean" }, confirm: { type: ["string", "null"] }, allowed: { type: "boolean" }, blocked_reason: { type: ["string", "null"] } } },
    ActionRequest: { type: "object", properties: { version: { type: "integer" }, reason: { type: "string" }, payload: { type: "object", additionalProperties: true } } },
    ActionResult: { type: "object", properties: { record: { type: "object" }, result: { type: "object", properties: { created: {}, warning: { type: "string" }, async: { type: "object" }, workflow_instance_id: { type: "string" } } } } },
    Me: { type: "object", properties: { user: { type: "object" }, context: { type: "object", description: "当前任职上下文（公司/部门/岗位/任职类型）" }, contexts: { type: "array", items: { type: "object" } }, roles: { type: "array", items: { type: "object" } }, systems: { type: "array", items: { type: "string" } }, grants: { type: "array", items: { type: "string" } }, delegated_in: { type: "array", items: { type: "object" } } } },
    WorkflowTask: { type: "object", properties: { id: { type: "string" }, instance_id: { type: "string" }, node_name: { type: "string" }, entity: { type: "string" }, record_id: { type: "string" }, assignee_id: { type: "string" }, on_behalf_of: { type: ["string", "null"] }, state: { type: "string", enum: ["open", "waiting", "approved", "rejected", "reassigned", "cancelled"] }, due_at: { type: ["string", "null"], format: "date-time" } } },
    WorkflowDefinition: { type: "object", required: ["key", "name", "nodes", "edges"], properties: { key: { type: "string" }, name: { type: "string" }, entity: { type: ["string", "null"] }, version: { type: "integer" }, status: { type: "string", enum: ["draft", "published", "deprecated"] }, nodes: { type: "array", items: { type: "object", properties: { id: { type: "string" }, type: { type: "string", enum: ["start", "approval", "condition", "parallel", "join", "subprocess", "ai", "notify", "end"] }, assignee: { type: "object" }, mode: { type: "string", enum: ["any", "all", "sequential"] }, timeoutHours: { type: "number" }, escalateTo: { type: "object" }, rejectTo: { type: "string" }, subprocess: { type: "string" } } } }, edges: { type: "array", items: { type: "object", properties: { from: { type: "string" }, to: { type: "string" }, condition: { type: "string", description: "受控表达式" }, isDefault: { type: "boolean" } } } } } },
    Notification: { type: "object", properties: { id: { type: "string" }, kind: { type: "string" }, title: { type: "string" }, body: { type: "string" }, link: { type: "string" }, dedupe: { type: "string", description: "同一业务事件跨模块去重键" }, count: { type: "integer" }, read_at: { type: ["string", "null"] }, channels: { type: "object", additionalProperties: { type: "string", enum: ["delivered", "queued", "sent", "failed", "skipped"] } } } },
    KnowledgeBase: { type: "object", properties: { id: { type: "string" }, name: { type: "string" }, acl: { type: "object", properties: { companies: { type: "array", items: { type: "string" } }, depts: { type: "array", items: { type: "string" } }, roles: { type: "array", items: { type: "string" } }, users: { type: "array", items: { type: "string" } }, tenant_wide: { type: "boolean" } } }, embedding_model: { type: "string" }, chunking: { type: "object" }, retrieval: { type: "object" } } },
    RetrieveRequest: { type: "object", required: ["kb_ids", "query"], properties: { kb_ids: { type: "array", items: { type: "string" } }, query: { type: "string", maxLength: 2000 }, options: { type: "object", properties: { mode: { type: "string", enum: ["hybrid", "keyword", "vector"] }, top_k: { type: "integer", maximum: 20 }, rerank: { type: "boolean" }, min_score: { type: "number" } } } } },
    RetrieveResponse: { type: "object", properties: { hits: { type: "array", items: { type: "object", properties: { chunk_id: { type: "string" }, doc_id: { type: "string" }, doc_title: { type: "string" }, text: { type: "string" }, bm25: { type: "number" }, vector: { type: "number" }, fused: { type: "number" }, rerank: { type: "number" }, score: { type: "number" } } } }, trace: { type: "object", description: "分词、各阶段候选、授权文档数与被权限过滤数" }, denied_kbs: { type: "integer" } } },
    ChatTurn: { type: "object", properties: { user: { type: "object" }, assistant: { type: "object", properties: { kind: { type: "string", enum: ["answer", "draft", "recommendation", "action_result", "refusal", "handoff"] }, content: { type: "string" }, citations: { type: "array", items: { type: "object" } }, tool_calls: { type: "array", items: ref("ToolCall") }, usage: { type: "object" }, flags: { type: "object", properties: { simulated: { type: "boolean" }, injection: { type: "boolean" }, assumptions: { type: "array", items: { type: "string" } } } }, agents: { type: "array", items: { type: "object" } } } }, events: { type: "array", items: { type: "object" } } } },
    ToolCall: { type: "object", properties: { id: { type: "string" }, tool: { type: "string" }, args: { type: "object" }, status: { type: "string", enum: ["proposed", "awaiting_confirmation", "executed", "denied", "failed", "cancelled"] }, permission: { type: "string" }, reason: { type: ["string", "null"] }, executed_by: { type: ["string", "null"] } } },
    TestRun: { type: "object", properties: { id: { type: "string" }, status: { type: "string", enum: ["queued", "running", "passed", "failed", "cancelled", "error"] }, trigger: { type: "string", enum: ["manual", "schedule", "ci"] }, summary: { type: "object" }, results: { type: "array", items: { type: "object" } }, isolation: { type: "object" }, ci: { type: ["object", "null"] } } },
    Job: { type: "object", description: "异步作业：202 返回，轮询或订阅事件；支持取消与重试", properties: { id: { type: "string" }, kind: { type: "string" }, state: { type: "string", enum: ["queued", "running", "succeeded", "failed", "cancelled"] }, progress: { type: "number", minimum: 0, maximum: 100 }, steps: { type: "array", items: { type: "object" } }, attempts: { type: "integer" }, error: { type: ["string", "null"] }, result: {}, cancel_url: { type: "string" } } },
    WebhookEnvelope: { type: "object", required: ["event", "delivery_id", "occurred_at", "data"], properties: { event: { type: "string" }, delivery_id: { type: "string" }, occurred_at: { type: "string", format: "date-time" }, data: { type: "object" } }, description: "请求头：X-Signature: v1=HMAC-SHA256(secret, timestamp + '.' + body)；X-Timestamp；重复 delivery_id 不重复处理" },
  };
  for (const def of ENTITIES) {
    Object.assign(schemas, entitySchemas(def));
    const name = pascal(def.key);
    const base = def.path;
    const tag = def.system;
    paths[base] = {
      get: op(`查询${def.name}`, `${def.key}:read`, { tags: [tag], parameters: [{ $ref: "#/components/parameters/Search" }, { $ref: "#/components/parameters/State" }, { $ref: "#/components/parameters/Sort" }, { $ref: "#/components/parameters/Order" }, { $ref: "#/components/parameters/Offset" }, { $ref: "#/components/parameters/Limit" }, { name: "f.{field}", in: "query", description: "字段筛选：f.customer=id1,id2；日期/数值 f.date__gte=2026-01-01", schema: { type: "string" } }], responses: ok(ref(`${name}Page`)), "x-data-scope": "按角色数据范围 + 记录可见性（本人/范围/公司公开/显式共享/流程参与人/项目团队）过滤" }),
      post: op(`新建${def.name}`, `${def.key}:create`, { tags: [tag], parameters: [idem], requestBody: body(ref(`${name}Input`)), responses: ok(ref(name), "201", "已创建") }),
    };
    paths[`${base}/{id}`] = {
      get: op(`${def.name}详情`, `${def.key}:read`, { tags: [tag], parameters: [{ $ref: "#/components/parameters/Id" }], responses: ok(ref(name)), description: "不存在与无权访问都返回 404，避免探测" }),
      patch: op(`修改${def.name}`, `${def.key}:update`, { tags: [tag], parameters: [{ $ref: "#/components/parameters/Id" }, idem], requestBody: body({ type: "object", required: ["version", "values"], properties: { version: { type: "integer" }, values: ref(`${name}Input`) } }), responses: ok(ref(name)), description: "仅可编辑状态允许修改；字段写权限逐字段校验；版本不符返回 409 VERSION_CONFLICT" }),
      delete: op(`删除${def.name}草稿`, `${def.key}:delete`, { tags: [tag], parameters: [{ $ref: "#/components/parameters/Id" }, { name: "version", in: "query", required: true, schema: { type: "integer" } }], responses: ok({ type: "object" }), description: "只允许删除无下游引用的初始状态记录；其余请作废" }),
    };
    if (def.lifecycle) {
      for (const t of def.lifecycle.transitions.filter((x) => !x.internal)) {
        paths[`${base}/{id}/actions/${t.action}`] = { post: op(`${def.name}：${t.label}`, t.permission ?? `${def.key}:${t.action}`, { tags: [tag], parameters: [{ $ref: "#/components/parameters/Id" }, idem], requestBody: body(ref("ActionRequest"), false), responses: ok(ref("ActionResult")), "x-transition": { from: t.from, to: t.to || "(不变)", reason_required: !!t.reason, sensitive: !!t.sensitive, sod: t.sod ?? null, workflow: t.workflow ?? null, effect: t.effect ?? null, guard: t.guard ?? null } }) };
      }
    }
    paths[`${base}/{id}/history`] = { get: op(`${def.name}变更历史`, `${def.key}:read`, { tags: [tag], parameters: [{ $ref: "#/components/parameters/Id" }], responses: ok({ type: "array", items: { type: "object" } }) }) };
    paths[`${base}/{id}/shares`] = { post: op(`共享${def.name}`, `${def.key}:share`, { tags: [tag], parameters: [{ $ref: "#/components/parameters/Id" }, idem], requestBody: body(ref("Share")), responses: ok(ref("Share"), "201") }) };
    if (def.attachments !== false) paths[`${base}/{id}/attachments`] = { get: op(`${def.name}附件`, `${def.key}:read`, { tags: [tag], parameters: [{ $ref: "#/components/parameters/Id" }], responses: ok({ type: "array", items: { type: "object" } }) }), post: op(`上传${def.name}附件（或新版本）`, `${def.key}:attach`, { tags: [tag], parameters: [{ $ref: "#/components/parameters/Id" }, idem], requestBody: { required: true, content: { "multipart/form-data": { schema: { type: "object", properties: { file: { type: "string", format: "binary" }, classification: { type: "string", enum: ["internal", "confidential"] }, replaces: { type: "string" } } } } } }, responses: ok({ type: "object" }, "201"), description: "≤50MB；MIME 白名单；病毒扫描通过后可下载；下载使用短时签名 URL 并记审计" }) };
    paths[`${base}/export`] = { get: op(`导出${def.name}`, `${def.key}:export`, { tags: [tag], responses: ok({ type: "object", properties: { filename: { type: "string" }, content: { type: "string" }, rows: { type: "integer" }, masked: { type: "array", items: { type: "string" } } } }), description: "字段权限投影后导出（隐藏字段不导出、脱敏字段保持脱敏），写入导出日志；受策略约束（如移动端禁止）" }) };
    if (def.importable) paths[`${base}/import`] = { post: op(`导入${def.name}`, `${def.key}:import`, { tags: [tag], requestBody: body({ type: "object", required: ["rows", "mode"], properties: { rows: { type: "array", items: ref(`${name}Input`) }, mode: { type: "string", enum: ["preview", "commit"] }, on_duplicate: { type: "string", enum: ["skip", "error"] } } }), responses: ok({ type: "object" }), description: "先预览逐行校验；提交在单事务内完成，任一错误整体回滚" }) };
  }
  const P = (path: string, method: string, summary: string, perm: string, extra: Json = {}) => { (paths[path] ??= {})[method] = op(summary, perm, { tags: [String(extra.tag ?? "platform")], responses: extra.responses ?? ok({ type: "object" }), ...extra, tag: undefined }); };
  P("/me", "get", "当前用户与任职上下文、有效角色、系统访问与授权", "authenticated", { tag: "identity", responses: ok(ref("Me")), parameters: [{ $ref: "#/components/parameters/AssignmentId" }] });
  P("/inbox", "get", "待办：审批任务、跨部门交接、退回单据", "authenticated", { tag: "work" });
  P("/workflow/tasks", "get", "我的审批任务", "authenticated", { tag: "workflow", responses: ok({ type: "array", items: ref("WorkflowTask") }) });
  P("/workflow/tasks/{id}/decision", "post", "审批（批准/驳回）", "任务处理人或其被委托人", {
    tag: "workflow", parameters: [{ $ref: "#/components/parameters/Id" }, idem],
    requestBody: body({ type: "object", required: ["decision"], properties: {
      decision: { type: "string", enum: ["approve", "reject"] }, comment: { type: "string" },
      version: { type: "integer", minimum: 1, description: "审批任务版本" },
      record_version: { type: "integer", minimum: 1, description: "确认时实际查阅的单据版本" },
      delegation_id: { type: "string", description: "待办在展示时绑定的委托编号，仅用于校验" },
    } }),
  });
  P("/workflow/tasks/{id}/reassign", "post", "转交任务", "任务处理人或 core.workflow:update", { tag: "workflow", parameters: [{ $ref: "#/components/parameters/Id" }, idem] });
  P("/workflow/definitions", "get", "流程定义（全部版本）", "lc.workflow:read", { tag: "workflow", responses: ok({ type: "array", items: ref("WorkflowDefinition") }) });
  P("/workflow/definitions/{key}", "put", "保存流程草稿（返回校验结果）", "lc.workflow:update", { tag: "workflow", requestBody: body(ref("WorkflowDefinition")) });
  P("/workflow/definitions/{key}/validate", "post", "校验流程", "lc.workflow:read", { tag: "workflow" });
  P("/workflow/definitions/{key}/publish", "post", "发布新版本（运行中实例保持原版本）", "lc.workflow:publish", { tag: "workflow" });
  P("/workflow/definitions/{key}/rollback", "post", "回滚到历史版本（生成新版本）", "lc.workflow:publish", { tag: "workflow" });
  P("/workflow/instances/{id}", "get", "流程实例（历史、任务、定义快照）", "记录可见者", { tag: "workflow" });
  P("/workflow/instances/{id}/migrate", "post", "受控迁移运行中实例到新版本（需节点映射）", "core.workflow:update", { tag: "workflow" });
  P("/notifications", "get", "通知（去重合并、渠道状态）", "authenticated", { tag: "notify", responses: ok({ type: "object", properties: { items: { type: "array", items: ref("Notification") }, unread: { type: "integer" } } }) });
  P("/notifications/{id}/read", "post", "标记已读", "本人", { tag: "notify" });
  P("/notifications/preferences", "put", "通知偏好（静音类别、渠道、免打扰）", "本人", { tag: "notify" });
  P("/search", "get", "全局搜索（权限过滤、敏感字段不入索引、中英文分词）", "authenticated", { tag: "search", parameters: [{ name: "q", in: "query", required: true, schema: { type: "string" } }, { name: "entity", in: "query", schema: { type: "string" } }] });
  P("/audit", "get", "审计日志", "core.audit:read", { tag: "audit" });
  P("/inventory/stock", "get", "库存（可用/预留/在途/待检/不良）", "erp.stock:read", { tag: "erp" });
  P("/inventory/moves", "get", "库存流水", "erp.stock:read", { tag: "erp" });
  P("/inventory/trace", "get", "批次追溯（谱系、检验、发货去向）", "mes.lot:read", { tag: "mes" });
  P("/finance/trial-balance", "get", "科目余额表与报表", "fin.voucher:read", { tag: "fin" });
  P("/org", "get", "组织（公司、部门、岗位、人员、任职、团队、授权、委托、变更历史）", "authenticated", { tag: "org" });
  P("/org/departments", "post", "新建部门", "iam.org:create", { tag: "org" });
  P("/org/assignments", "post", "新增兼岗/借调/代理任职（SoD 检查）", "iam.org:update", { tag: "org" });
  P("/iam/roles", "get", "角色、策略、职责分离规则", "authenticated", { tag: "iam" });
  P("/iam/effective", "get", "有效权限预览（来源可追溯）", "本人或 iam.binding:read", { tag: "iam" });
  P("/iam/bindings", "post", "授予角色（有效期、原因、SoD 阻断、不可自授）", "iam.binding:create", { tag: "iam" });
  P("/iam/delegations", "post", "委托权限（≤90 天、仅可委托自身持有的可委托权限、不可再委托）", "authenticated", { tag: "iam" });
  P("/iam/field-rules", "put", "字段级权限规则", "iam.role:update", { tag: "iam" });
  P("/designs", "get", "低代码设计（表单/布局/打印/代码生成/报表）", "lc.design:read", { tag: "lowcode" });
  P("/designs/{id}/publish", "post", "发布设计（校验、版本、可回滚）", "lc.design:publish", { tag: "lowcode" });
  P("/numbering/rules/{key}", "put", "发布编码规则（新版本；已生成编码不变）", "lc.design:publish", { tag: "lowcode" });
  P("/numbering/preview", "post", "编码预览、校验与随机碰撞概率", "lc.design:read", { tag: "lowcode" });
  P("/integrations/{kind}/webhook", "post", "接收外部回调（验签、时间窗、按投递 ID 去重）", "integration signature", { tag: "integration", requestBody: body(ref("WebhookEnvelope")), security: [] });
  P("/integrations/deliveries/{id}/replay", "post", "重放失败投递", "ext.webhook:update", { tag: "integration" });
  P("/outbox", "get", "领域事件投递状态（事务性发件箱）", "ext.integration:read", { tag: "integration" });
  P("/events/stream", "get", "实时事件（SSE）：record.updated / task.created / notification / job.progress / chat.delta", "authenticated", { tag: "events", responses: { "200": { description: "text/event-stream；每个事件含 id，可用 Last-Event-ID 续传；服务端按调用方权限过滤" } } });
  P("/jobs/{id}", "get", "异步作业进度", "作业发起人", { tag: "jobs", responses: ok(ref("Job")) });
  P("/jobs/{id}/cancel", "post", "取消异步作业（尽力而为，返回最终状态）", "作业发起人", { tag: "jobs" });
  P("/ai/kbs", "get", "可访问的知识库", "ai:search", { tag: "ai-kb", responses: ok({ type: "array", items: ref("KnowledgeBase") }) });
  P("/ai/kbs/{id}/docs", "post", "上传文档（202 + 索引作业）", "知识库负责人 / core.kb:update", { tag: "ai-kb", requestBody: { content: { "multipart/form-data": { schema: { type: "object", properties: { file: { type: "string", format: "binary" }, confidential_users: { type: "array", items: { type: "string" } } } } } } }, responses: ok(ref("Job"), "202", "已受理") });
  P("/ai/docs/{id}/versions", "post", "上传新版本（内容摘要相同则不生成版本）", "知识库负责人", { tag: "ai-kb" });
  P("/ai/docs/{id}", "delete", "删除文档并同步删除分块/向量/引用", "知识库负责人", { tag: "ai-kb" });
  P("/ai/chunks/{id}", "patch", "编辑分块（重新嵌入）", "知识库负责人", { tag: "ai-kb" });
  P("/ai/kbs/{id}/connectors/records", "post", "数据源连接器同步（增量 + 删除同步）", "知识库负责人", { tag: "ai-kb" });
  P("/ai/retrieve", "post", "混合检索（仅返回调用方有权文档）", "ai:search", { tag: "ai-kb", requestBody: body(ref("RetrieveRequest")), responses: ok(ref("RetrieveResponse")) });
  P("/ai/embeddings", "post", "生成嵌入（模型网关，后端内部）", "service", { tag: "ai-gateway" });
  P("/ai/evals/{id}/run", "post", "运行问答评测", "ai:search", { tag: "ai-kb" });
  P("/ai/gateway", "get", "模型连接、路由、配额、工具注册表、执行记录、用量", "ai:assistant", { tag: "ai-gateway" });
  P("/ai/assistants/{id}/publish", "post", "发布助手到公司/部门/角色/系统", "lc.design:publish", { tag: "ai-chat" });
  P("/ai/sessions", "post", "创建会话（校验助手发布范围）", "ai:assistant", { tag: "ai-chat" });
  P("/ai/sessions/{id}/messages", "post", "发送消息（同步返回；流式见 /stream）", "会话所有人", { tag: "ai-chat", responses: ok(ref("ChatTurn")) });
  P("/ai/sessions/{id}/stream", "post", "发送消息（SSE 流式：status/agent/tool/delta/citations/done；断开即停止）", "会话所有人", { tag: "ai-chat", responses: { "200": { description: "text/event-stream" } } });
  P("/ai/sessions/{id}/retry", "post", "重新生成最后一条回复", "会话所有人", { tag: "ai-chat" });
  P("/ai/sessions/{id}/messages/{mid}/stop", "post", "停止生成", "会话所有人", { tag: "ai-chat" });
  P("/ai/sessions/{id}/messages/{mid}/tool-calls/{tid}/confirm", "post", "确认（可修改参数）执行工具调用；以用户身份执行并记审计", "会话所有人 + 工具权限码", { tag: "ai-chat", responses: ok(ref("ToolCall")) });
  P("/testing/cases/generate", "post", "需求生成草稿用例（附证据）", "lc.test:create", { tag: "testing" });
  P("/testing/cases/{id}/review", "post", "评审用例（AI 用例需他人评审，且无占位数据）", "lc.test:review", { tag: "testing" });
  P("/testing/runs", "post", "启动运行（默认隔离沙箱；CI 需 Idempotency-Key）", "lc.test:run", { tag: "testing", parameters: [idem], responses: ok(ref("TestRun"), "201") });
  P("/testing/runs/{id}", "get", "运行详情", "lc.test:read", { tag: "testing", responses: ok(ref("TestRun")) });
  P("/testing/runs/{id}/junit", "get", "JUnit XML 报告", "lc.test:read", { tag: "testing" });
  P("/testing/defects/{id}", "patch", "更新缺陷", "lc.test:update", { tag: "testing" });

  return {
    openapi: "3.1.0",
    info: {
      title: "衡远协同平台 API（/api/platform/v1 契约草案）",
      version: "1.0.0-draft",
      description: [
        "状态：契约草案（x-contract-status: pending）。前端通过浏览器内契约模拟服务实现并验证了这些接口的业务规则；后端尚未实现。现有已发布接口（/api/enterprise、/api/tasks、/api/knowledge 等）见随包《接口定义-openapi.json》，本契约不替代它们。",
        "认证：生产使用 SSO（OIDC/SAML）建立会话（HttpOnly Cookie）或 Bearer 令牌；前端不持有任何服务端密钥。",
        "任职上下文：请求头 X-Assignment-Id 选择当前公司/部门/岗位；未提供时使用主岗。服务端据此计算有效权限、数据范围与字段访问。",
        "授权：每个请求独立执行：租户硬隔离 → 部门系统访问上限 → 权限码（含继承、到期、委托）→ 上下文策略（ABAC，拒绝优先）→ 记录可见性 → 字段投影。界面隐藏按钮不构成控制。",
        "幂等：所有 POST/PATCH 需 Idempotency-Key（24 小时）；相同键相同内容返回首次结果并带 Idempotent-Replay: true；相同键不同内容返回 409 IDEMPOTENCY_KEY_REUSED。",
        "并发：更新与状态动作携带 version（乐观锁），不一致返回 409 VERSION_CONFLICT；库存、编号、预留等在事务内加行锁。",
        "分页/筛选/排序：offset + limit（≤200），返回 total 与 state_counts；f.<字段>=v1,v2 精确筛选，f.<字段>__gte/__lte 范围；sort/order。",
        "错误：统一 Error 包络，code 稳定、message 面向用户、fields 给出逐字段原因（含明细行与扩展属性路径）。",
        "数值与时间：金额/数量/汇率使用十进制字符串（金额 2 位、数量 4 位、汇率 6 位）；时间戳 ISO 8601 UTC；业务日期按租户时区（Asia/Shanghai）的 YYYY-MM-DD。",
        "文件：multipart 上传，MIME 白名单与大小限制，病毒扫描，下载使用短时签名 URL，附件有密级、版本与保留期限。",
        "异步：耗时操作返回 202 与 Job；GET /jobs/{id} 查询进度，POST /jobs/{id}/cancel 取消，失败可重试；同时通过 SSE 推送 job.progress。",
        "实时：GET /events/stream（SSE），按调用方权限过滤事件，支持 Last-Event-ID 续传。",
        "Webhook：出站与入站均使用 HMAC-SHA256 签名 + 时间戳（5 分钟窗口）+ delivery_id 去重；失败指数退避重试 5 次后进入死信，可重放。",
        "版本：URL 主版本 v1；v1 内只做向后兼容的新增；破坏性变更发布 v2，并通过 Deprecation/Sunset 响应头提前通知。",
      ].join("\n\n"),
    },
    servers: [{ url: API_PREFIX, description: "同源部署（后端 FastAPI 挂载）" }],
    tags: [...new Set(ENTITIES.map((e) => e.system))].map((t) => ({ name: t })),
    paths,
    components: {
      schemas,
      parameters: {
        Id: { name: "id", in: "path", required: true, schema: { type: "string" } },
        IdempotencyKey: { name: "Idempotency-Key", in: "header", required: true, schema: { type: "string", maxLength: 200 } },
        AssignmentId: { name: "X-Assignment-Id", in: "header", required: false, schema: { type: "string" } },
        Search: { name: "search", in: "query", schema: { type: "string" } },
        State: { name: "state", in: "query", schema: { type: "string" }, description: "逗号分隔多个状态" },
        Sort: { name: "sort", in: "query", schema: { type: "string" } },
        Order: { name: "order", in: "query", schema: { type: "string", enum: ["asc", "desc"] } },
        Offset: { name: "offset", in: "query", schema: { type: "integer", minimum: 0 } },
        Limit: { name: "limit", in: "query", schema: { type: "integer", minimum: 1, maximum: 200 } },
      },
      responses: { Error: { description: "错误", content: { "application/json": { schema: ref("Error") } } } },
      securitySchemes: { oidc: { type: "openIdConnect", openIdConnectUrl: "https://{idp}/.well-known/openid-configuration" }, session: { type: "apiKey", in: "cookie", name: "hive_session" } },
    },
  };
}

/** Light structural validator used by contract tests (subset of JSON Schema). */
export function validateAgainst(schema: Json, value: unknown, root: Json, path = "$"): string[] {
  const resolve = (s: Json): Json => (s.$ref ? resolve((root.components as Json & { schemas: Record<string, Json> }).schemas[String(s.$ref).split("/").pop()!]) : s);
  const s = resolve(schema);
  const problems: string[] = [];
  if (s.allOf) for (const part of s.allOf as Json[]) problems.push(...validateAgainst(part, value, root, path));
  const type = s.type as string | string[] | undefined;
  if (type && value !== undefined && value !== null) {
    const types = Array.isArray(type) ? type : [type];
    const actual = Array.isArray(value) ? "array" : typeof value === "number" ? (Number.isInteger(value) ? "integer" : "number") : typeof value;
    if (!types.includes(actual) && !(actual === "integer" && types.includes("number"))) problems.push(`${path}: 期望 ${types.join("|")}，实际 ${actual}`);
  }
  if (value && typeof value === "object" && !Array.isArray(value)) {
    for (const r of (s.required as string[] | undefined) ?? []) if (!(r in (value as Json))) problems.push(`${path}.${r}: 缺少必需属性`);
    for (const [k, sub] of Object.entries((s.properties as Record<string, Json> | undefined) ?? {})) if (k in (value as Json) && (value as Json)[k] !== null) problems.push(...validateAgainst(sub, (value as Json)[k], root, `${path}.${k}`));
  }
  if (Array.isArray(value) && s.items) value.slice(0, 5).forEach((v, i) => problems.push(...validateAgainst(s.items as Json, v, root, `${path}[${i}]`)));
  if (s.enum && value !== undefined && value !== null && !(s.enum as unknown[]).includes(value)) problems.push(`${path}: 值 ${String(value)} 不在枚举中`);
  return problems;
}
