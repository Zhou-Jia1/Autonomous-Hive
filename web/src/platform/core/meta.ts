// Compact DSL for entity metadata plus shared lifecycle templates. Lifecycles
// state allowed transitions, actors (permission codes), guards, separation of
// duties, workflow hand-offs and domain effects explicitly.
import type { EntityDef, FieldDef, FieldType, LifecycleDef, Option, StateDef, Tone, TransitionDef } from "./types.ts";

type Extra = Partial<Omit<FieldDef, "key" | "label" | "type">>;
const mk = (type: FieldType) => (key: string, label: string, extra: Extra = {}): FieldDef => ({ key, label, type, ...extra });

export function opts(spec: string): Option[] {
  return spec.split("|").map((part) => {
    const [value, label, tone] = part.split(":");
    return { value, label: label ?? value, ...(tone ? { tone: tone as Tone } : {}) };
  });
}

export const F = {
  text: mk("text"),
  area: (key: string, label: string, extra: Extra = {}) => mk("textarea")(key, label, { span: 3, ...extra }),
  int: mk("int"),
  num: mk("number"),
  money: (key: string, label: string, extra: Extra = {}) => mk("money")(key, label, { min: 0, ...extra }),
  qty: (key: string, label: string, extra: Extra = {}) => mk("qty")(key, label, { min: 0, ...extra }),
  rate: mk("rate"),
  pct: (key: string, label: string, extra: Extra = {}) => mk("percent")(key, label, { min: 0, max: 100, ...extra }),
  bool: mk("bool"),
  date: mk("date"),
  dt: mk("datetime"),
  time: mk("time"),
  enum: (key: string, label: string, spec: string, extra: Extra = {}) => mk("enum")(key, label, { options: opts(spec), ...extra }),
  multi: (key: string, label: string, spec: string, extra: Extra = {}) => mk("multi")(key, label, { options: opts(spec), ...extra }),
  ref: (key: string, label: string, ref: string, extra: Extra = {}) => mk("ref")(key, label, { ref, ...extra }),
  user: mk("user"),
  dept: mk("dept"),
  company: mk("company"),
  email: (key: string, label: string, extra: Extra = {}) => mk("email")(key, label, { pattern: "^[^@\\s]+@[^@\\s]+\\.[^@\\s]+$", patternMsg: "邮箱格式不正确", ...extra }),
  phone: (key: string, label: string, extra: Extra = {}) => mk("phone")(key, label, { pattern: "^[0-9+\\-() ]{6,20}$", patternMsg: "电话格式不正确", sensitive: "pii", ...extra }),
  url: mk("url"),
  rating: (key: string, label: string, extra: Extra = {}) => mk("rating")(key, label, { min: 1, max: 5, ...extra }),
  tags: mk("tags"),
  geo: mk("geo"),
  file: mk("file"),
  code: (key: string, label: string, extra: Extra = {}) => mk("code")(key, label, { system: true, unique: true, list: true, ...extra }),
  color: mk("color"),
  json: mk("json"),
};

export const CURRENCIES = "CNY:人民币|USD:美元|EUR:欧元|HKD:港币|JPY:日元";

const S = (label: string, tone: Tone, extra: Partial<StateDef> = {}): StateDef => ({ label, tone, ...extra });
const T = (action: string, label: string, from: string[], to: string, extra: Partial<TransitionDef> = {}): TransitionDef => ({ action, label, from, to, ...extra });

/** Draft → submit → pending approval (workflow) → approved / rejected; withdraw; cancel; complete; close. */
export function documentLifecycle(options: { workflow?: string; submitEffect?: string; approveEffect?: string; completeEffect?: string; cancelEffect?: string; complete?: boolean; sod?: boolean; extra?: TransitionDef[]; extraStates?: Record<string, StateDef> } = {}): LifecycleDef {
  const states: Record<string, StateDef> = {
    draft: S("草稿", "muted", { editable: true }),
    pending_approval: S("审批中", "progress"),
    approved: S("已批准", "success", { locked: true }),
    rejected: S("已驳回", "danger", { editable: true }),
    withdrawn: S("已撤回", "warning", { editable: true }),
    cancelled: S("已作废", "muted", { terminal: true }),
    ...(options.complete ? { completed: S("已完成", "success", { locked: true }), closed: S("已关闭", "neutral", { terminal: true, locked: true }) } : {}),
    ...options.extraStates,
  };
  const transitions: TransitionDef[] = [
    T("submit", "提交审批", ["draft", "rejected", "withdrawn"], "pending_approval", { workflow: options.workflow ?? "generic_approval", tone: "primary", effect: options.submitEffect }),
    T("withdraw", "撤回", ["pending_approval"], "withdrawn", { reason: true }),
    T("approve", "批准", ["pending_approval"], "approved", { internal: true, effect: options.approveEffect, sod: options.sod ? "submitter" : undefined }),
    T("reject", "驳回", ["pending_approval"], "rejected", { internal: true, reason: true }),
    T("cancel", "作废", ["draft", "rejected", "withdrawn", "approved"], "cancelled", { reason: true, sensitive: true, tone: "danger", effect: options.cancelEffect, confirm: "作废后不可恢复，已批准单据会校验下游引用。" }),
    ...(options.complete ? [
      T("complete", "完成", ["approved"], "completed", { effect: options.completeEffect, tone: "primary" }),
      T("close", "关闭", ["completed"], "closed"),
    ] : []),
    ...(options.extra ?? []),
  ];
  return { initial: "draft", states, transitions };
}

/** Master data: draft → active ↔ frozen → retired. Retired keeps historical references valid. */
export function masterLifecycle(options: { workflow?: string } = {}): LifecycleDef {
  return {
    initial: "draft",
    states: {
      draft: S("草稿", "muted", { editable: true }),
      pending_approval: S("待审核", "progress"),
      active: S("生效", "success", { editable: true }),
      frozen: S("冻结", "warning"),
      retired: S("停用", "muted", { terminal: true }),
    },
    transitions: [
      options.workflow
        ? T("submit", "提交审核", ["draft"], "pending_approval", { workflow: options.workflow, tone: "primary" })
        : T("activate", "启用", ["draft"], "active", { tone: "primary", effect: "master.activate" }),
      ...(options.workflow ? [T("approve", "审核通过", ["pending_approval"], "active", { internal: true, effect: "master.activate" }), T("reject", "退回", ["pending_approval"], "draft", { internal: true, reason: true })] : []),
      T("freeze", "冻结", ["active"], "frozen", { reason: true, sensitive: true }),
      T("unfreeze", "解冻", ["frozen"], "active"),
      T("retire", "停用", ["active", "frozen"], "retired", { reason: true, sensitive: true, confirm: "停用后不能被新单据引用，历史单据保留原引用。" }),
    ],
  };
}

/** Posting documents (vouchers, stock documents): draft → posted → reversed via a reversal document. */
export function postingLifecycle(options: { postEffect: string; reverseEffect: string; workflow?: string; sod?: boolean }): LifecycleDef {
  return {
    initial: "draft",
    states: {
      draft: S("草稿", "muted", { editable: true }),
      pending_approval: S("审核中", "progress"),
      approved: S("已审核", "info", { locked: true }),
      posted: S("已过账", "success", { locked: true }),
      reversed: S("已冲销", "neutral", { terminal: true, locked: true }),
      cancelled: S("已作废", "muted", { terminal: true }),
    },
    transitions: [
      T("submit", "提交审核", ["draft"], "pending_approval", { workflow: options.workflow ?? "generic_approval", tone: "primary" }),
      T("approve", "审核通过", ["pending_approval"], "approved", { internal: true, sod: options.sod ? "creator" : undefined }),
      T("reject", "退回", ["pending_approval"], "draft", { internal: true, reason: true }),
      T("post", "过账", ["approved"], "posted", { effect: options.postEffect, tone: "primary", sensitive: true, sod: options.sod ? "creator" : undefined }),
      T("reverse", "冲销", ["posted"], "reversed", { effect: options.reverseEffect, reason: true, sensitive: true, tone: "danger", confirm: "冲销会生成反向单据并保留原单，不能直接修改已过账数据。" }),
      T("cancel", "作废", ["draft"], "cancelled", { reason: true, tone: "danger" }),
    ],
  };
}

/**
 * Custom lifecycle. States: "key:label:tone:flags|…" where flags combine
 * e (editable), l (locked/protected), t (terminal).
 */
export function flow(initial: string, states: string, transitions: TransitionDef[]): LifecycleDef {
  const map: Record<string, StateDef> = {};
  for (const part of states.split("|")) {
    const [key, label, tone, flags = ""] = part.split(":");
    map[key] = { label, tone: tone as Tone, ...(flags.includes("e") ? { editable: true } : {}), ...(flags.includes("l") ? { locked: true } : {}), ...(flags.includes("t") ? { terminal: true } : {}) };
  }
  return { initial, states: map, transitions };
}

export { T as step };

export function entity(def: Omit<EntityDef, "contract" | "views" | "attachments" | "importable"> & Partial<Pick<EntityDef, "contract" | "views" | "attachments" | "importable">>): EntityDef {
  return { contract: "pending", views: ["table"], attachments: true, importable: !def.lifecycle || !!def.master, ...def };
}

/** States in which ordinary (non-system) fields may be edited. */
export function editableStates(lifecycle?: LifecycleDef): Set<string> {
  if (!lifecycle) return new Set(["*"]);
  return new Set(Object.entries(lifecycle.states).filter(([, s]) => s.editable).map(([k]) => k));
}
