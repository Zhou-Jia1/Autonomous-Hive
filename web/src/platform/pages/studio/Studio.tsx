import { useEffect, useMemo, useState } from "react";
import { ArrowDown, ArrowUp, Blocks, Code2, Copy, Download, FileCode2, GitCompare, History, Layers, Plus, Puzzle, Rocket, ShieldCheck, Trash2, Wand2 } from "lucide-react";
import { api } from "../../api/client.ts";
import { toast, useAction, useApi, useUnsaved } from "../../api/hooks.ts";
import { Button, Confirm, Empty, ErrorState, fmtDate, Load, Modal, Skeleton, Switch, Tabs, Tag } from "../../ui/kit.tsx";
import { useSession } from "../../app/session.tsx";
import { ENTITIES, entityDef, API_PREFIX } from "../../core/registry.ts";
import type { EntityDef, FieldDef } from "../../core/types.ts";
import { evaluate, formulaOrder, test, validateExpression, FUNCTION_NAMES } from "../../core/expr.ts";
import type { NumberingRule, Segment } from "../../core/numbering.ts";
import { FieldInput } from "../entity/EntityWorkspace.tsx";
import { buildOpenApi } from "../../core/contract.ts";

interface Design { id: string; kind: string; key: string; name: string; entity: string | null; version: number; status: string; content: Record<string, unknown>; updated_at: string; updated_by: string; published_at: string | null; history: Array<{ version: number; at: string; by: string; note: string; content: Record<string, unknown> }> }
interface ExtField { key: string; label: string; type: "text" | "number" | "bool" | "date" | "enum"; options?: Array<{ value: string; label: string }>; required?: boolean; requiredIf?: string; showIf?: string; formula?: string; default?: unknown; min?: number; max?: number; pattern?: string; writeRoles?: string[]; readRoles?: string[] }

// ---------------------------------------------------------------- hub
export function HubPage() {
  const designs = useApi<Design[]>("/designs");
  const wf = useApi<Array<{ key: string; status: string; version: number }>>("/workflow/definitions");
  const numbering = useApi<NumberingRule[]>("/numbering/rules");
  const assistants = useApi<Array<{ id: string; status: string }>>("/ai/assistants", { manage: "1" });
  const kinds = [["form", "表单与动态属性", "#/m/studio/forms"], ["layout", "页面布局", "#/m/studio/layout"], ["print", "打印模板", "#/m/studio/print"], ["codegen", "代码生成配置", "#/m/studio/codegen"], ["report", "报表", "#/m/studio/layout"]] as const;
  const COMPONENTS = [["kpi", "指标卡", "绑定业务对象的计数/求和"], ["chart", "图表", "柱/线/环，按字段分组"], ["list", "列表", "受权限过滤的记录列表"], ["form", "表单", "元数据驱动，含动态属性"], ["text", "富文本", "说明与公告"], ["tabs", "选项卡容器", "可嵌套组件"], ["grid", "栅格容器", "12 列，可嵌套"], ["image", "图片", "附件或静态资源"], ["ai", "AI 助手", "嵌入已发布助手"]];
  return (
    <div className="page">
      <div className="page-head"><div><h1>低代码 / 无代码工作台</h1><div className="sub">两种模式共享同一套元数据、运行引擎、权限体系、版本管理与发布机制</div></div></div>
      <div className="grid g2">
        <div className="card"><div className="hd"><h3 className="row"><Wand2 size={16} />无代码模式（业务人员）</h3></div><div className="bd col small" style={{ gap: 6 }}>
          <span>• 表单与数据模型：扩展字段、类型、校验、联动（显示/必填条件）、公式、默认值、字段级读写角色</span>
          <span>• 页面：拖放栅格布局、组件库、主题、响应式预览</span>
          <span>• 流程：图形化编排、条件/并行/子流程/AI 评估节点、超时升级</span>
          <span>• 打印与编码：模板设计、套打、条码；编码规则与流水号</span>
          <span>• AI 应用：助手（模型、提示词版本、知识库、工具、发布范围）</span>
          <span className="muted">表达式使用受控语言（白名单函数：{FUNCTION_NAMES.slice(0, 10).join("、")} 等），无 eval、无属性逃逸、有步数与长度上限。</span>
        </div></div>
        <div className="card"><div className="hd"><h3 className="row"><Code2 size={16} />低代码模式（开发者）</h3></div><div className="bd col small" style={{ gap: 6 }}>
          <span>• 受控脚本钩子（助手回复后处理等）：服务端隔离运行时执行，200ms 超时、无网络/存储/DOM</span>
          <span>• 自定义组件与插件：通过组件注册表声明 props schema、权限与兼容平台版本</span>
          <span>• API：所有设计产物与业务对象都有 /api/platform/v1 契约，可被外部工程调用</span>
          <span>• 代码生成：从元数据生成前端/后端骨架，进入代码仓库走评审与 CI</span>
        </div></div>
      </div>
      <div className="card mt-4"><div className="hd"><h3>共享的发布与版本机制</h3></div><div className="bd">
        <table className="table compact"><thead><tr><th>产物</th><th>草稿</th><th>已发布</th><th>说明</th><th /></tr></thead><tbody>
          {kinds.map(([k, label, href]) => { const list = designs.data?.filter((d) => d.kind === k) ?? []; return <tr key={k}><td>{label}</td><td>{list.filter((d) => d.status === "draft").length}</td><td>{list.filter((d) => d.history.length).length}</td><td className="small muted">保存草稿 → 校验 → 预览 → 发布（版本+1）→ 可回滚；已发布版本被记录与单据引用</td><td><a href={href}>打开</a></td></tr>; })}
          <tr><td>流程定义</td><td>{wf.data?.filter((d) => d.status === "draft").length ?? "—"}</td><td>{wf.data?.filter((d) => d.status === "published").length ?? "—"}</td><td className="small muted">运行中实例固定在启动时的版本；迁移需节点映射</td><td><a href="#/m/studio/workflow">打开</a></td></tr>
          <tr><td>编码规则</td><td>—</td><td>{numbering.data?.length ?? "—"}</td><td className="small muted">发布新版本只影响新编码；计数器按规则/范围/周期原子递增</td><td><a href="#/m/studio/numbering">打开</a></td></tr>
          <tr><td>AI 助手</td><td>{assistants.data?.filter((a) => a.status === "draft").length ?? "—"}</td><td>{assistants.data?.filter((a) => a.status === "published").length ?? "—"}</td><td className="small muted">发布到公司/部门/角色/系统</td><td><a href="#/m/ai-chat/assistants">打开</a></td></tr>
        </tbody></table>
      </div></div>
      <div className="grid g2 mt-4">
        <div className="card"><div className="hd"><h3 className="row"><Blocks size={16} />组件注册表</h3></div><div className="bd"><table className="table compact"><thead><tr><th>组件</th><th>名称</th><th>能力</th><th>版本</th></tr></thead><tbody>{COMPONENTS.map(([k, n, d]) => <tr key={k}><td className="mono">{k}</td><td>{n}</td><td className="small">{d}</td><td>1.x</td></tr>)}</tbody></table></div></div>
        <div className="card"><div className="hd"><h3 className="row"><Puzzle size={16} />扩展兼容与维护规则</h3></div><div className="bd col small" style={{ gap: 6 }}>
          <span>1. 扩展声明 manifest：名称、版本（semver）、兼容平台版本范围、所需权限、配置 schema。</span>
          <span>2. 平台小版本只做向后兼容新增；扩展在不兼容的平台大版本上自动停用并提示维护人。</span>
          <span>3. 字段只能新增或停用，不能删除或改变类型；停用字段的历史值保留只读。</span>
          <span>4. 发布新表单设计不改写既有记录；记录保存 ext_version，旧值按旧版本读取，编辑时按新版本校验。</span>
          <span>5. 脚本与插件在服务端隔离执行，审计调用者、版本与结果；失败不影响主事务（降级为未执行并告警）。</span>
          <span>6. 业务对象的数据库结构变更通过迁移脚本（向前兼容、可回滚）随版本发布；动态属性使用 JSONB 列，无需 DDL。</span>
        </div></div>
      </div>
    </div>
  );
}

// ---------------------------------------------------------------- form / dynamic attribute designer
const TYPE_LABEL: Record<ExtField["type"], string> = { text: "文本", number: "数字", bool: "是/否", date: "日期", enum: "选项" };

export function FormsPage() {
  const designs = useApi<Design[]>("/designs", { kind: "form" });
  const roles = useApi<{ roles: Array<{ id: string; name: string }> }>("/iam/roles");
  const [entity, setEntity] = useState("mdm.customer");
  const [fields, setFields] = useState<ExtField[]>([]);
  const [sel, setSel] = useState(0);
  const [dirty, setDirty] = useState(false);
  const [preview, setPreview] = useState<Record<string, unknown>>({});
  const [historyOpen, setHistoryOpen] = useState(false);
  const { run, busy } = useAction();
  const design = designs.data?.find((d) => d.entity === entity);
  useUnsaved(dirty);
  useEffect(() => { setFields(((design?.content.fields as ExtField[]) ?? []).map((f) => ({ ...f }))); setSel(0); setDirty(false); setPreview({}); }, [design?.id, design?.updated_at, entity]);
  const def = entityDef(entity);
  const allKeys = [...def.fields.map((f) => f.key), ...fields.map((f) => f.key)];
  const problems = fields.flatMap((f, i) => {
    const out: string[] = [];
    if (!/^[a-z][a-z0-9_]*$/.test(f.key)) out.push(`#${i + 1} 标识不合法`);
    if (fields.filter((x) => x.key === f.key).length > 1) out.push(`#${i + 1} 标识重复`);
    if (def.fields.some((x) => x.key === f.key)) out.push(`#${i + 1} 与系统字段“${f.key}”冲突`);
    for (const [k, expr] of [["公式", f.formula], ["显示条件", f.showIf], ["必填条件", f.requiredIf]] as const) if (expr) { const r = validateExpression(expr, allKeys); if (!r.ok) out.push(`${f.label}·${k}：${r.error}`); }
    return out;
  });
  try { formulaOrder(Object.fromEntries(fields.filter((f) => f.formula).map((f) => [f.key, f.formula!]))); } catch (e) { problems.push((e as Error).message); }
  const set = (patch: Partial<ExtField>) => { setFields((fs) => fs.map((f, i) => (i === sel ? { ...f, ...patch } : f))); setDirty(true); };
  const save = async (publish: boolean) => {
    if (problems.length) { toast("error", "请先修正设计问题", problems[0]); return; }
    await run(async () => {
      let d = design;
      if (!d) d = await api.post<Design>("/designs", { kind: "form", key: `${entity}.ext`, name: `${def.name}扩展属性`, entity, content: { fields } });
      else d = await api.put<Design>(`/designs/${d.id}`, { content: { fields }, base_updated_at: d.updated_at });
      if (publish) await api.post(`/designs/${d.id}/publish`, { note: "表单设计器发布" });
    }, { success: publish ? "已发布：新建与编辑将按新版本校验，既有记录保留原值" : "草稿已保存（未发布前不影响业务）" });
    setDirty(false);
    designs.reload();
  };
  const cur = fields[sel];
  const scope = { ...preview };
  const computed = useMemo(() => { const out = { ...preview }; for (const f of fields.filter((x) => x.formula)) { try { out[f.key] = evaluate(f.formula!, out); } catch { out[f.key] = "（公式错误）"; } } return out; }, [preview, fields]);
  return (
    <div className="page" style={{ maxWidth: "none" }}>
      <div className="page-head"><div><h1>表单与动态属性设计器</h1><div className="sub">为业务对象增加自定义字段：类型、校验、联动、公式、默认值、显示控制、字段权限；版本化发布与回滚</div></div>
        <div className="row wrap"><select className="select" style={{ width: 200 }} value={entity} onChange={(e) => { if (dirty && !confirm("放弃未保存的修改？")) return; setEntity(e.target.value); }} aria-label="业务对象">{ENTITIES.filter((d) => d.system !== "lowcode").map((d) => <option key={d.key} value={d.key}>{d.name}（{d.key}）</option>)}</select>
          {design && <Tag tone={design.status === "published" ? "success" : "warning"}>{design.status === "published" ? `已发布 v${design.version}` : design.history.length ? `草稿（线上 v${design.version}）` : "草稿"}</Tag>}
          {design?.history.length ? <Button icon={<History size={14} />} onClick={() => setHistoryOpen(true)}>版本</Button> : null}
          <Button loading={busy} onClick={() => void save(false)}>保存草稿</Button><Button kind="primary" icon={<Rocket size={14} />} loading={busy} onClick={() => void save(true)}>发布</Button></div></div>
      {problems.length > 0 && <div className="callout danger" style={{ marginBottom: 12 }}><ShieldCheck size={16} /><div className="grow small">{problems.join("；")}</div></div>}
      <div className="designer">
        <aside>
          <div className="prop-group"><h4>系统字段（只读）</h4><div className="col xs muted" style={{ gap: 2 }}>{def.fields.slice(0, 12).map((f) => <span key={f.key}>{f.label} <span className="mono">{f.key}</span></span>)}{def.fields.length > 12 && <span>…共 {def.fields.length} 个</span>}</div></div>
          <div className="prop-group"><div className="row between"><h4>扩展字段</h4><Button size="sm" icon={<Plus size={12} />} onClick={() => { setFields((f) => [...f, { key: `field_${f.length + 1}`, label: "新字段", type: "text" }]); setSel(fields.length); setDirty(true); }}>添加</Button></div>
            {fields.map((f, i) => <div key={i} className={`seg-row${i === sel ? " sel-outline" : ""}`} onClick={() => setSel(i)} role="button" tabIndex={0}><span className="grow small">{f.label}<span className="xs muted mono"> {f.key}</span></span><span className="pill">{TYPE_LABEL[f.type]}</span>{f.formula && <span className="pill">ƒ</span>}<Button kind="ghost" size="sm" aria-label="上移" icon={<ArrowUp size={11} />} onClick={(e) => { e.stopPropagation(); if (i) { setFields((fs) => { const n = [...fs]; [n[i - 1], n[i]] = [n[i], n[i - 1]]; return n; }); setDirty(true); } }} /><Button kind="ghost" size="sm" aria-label="删除" icon={<Trash2 size={11} />} onClick={(e) => { e.stopPropagation(); setFields((fs) => fs.filter((_, j) => j !== i)); setSel(0); setDirty(true); }} /></div>)}
            {!fields.length && <span className="small muted">暂无扩展字段</span>}
          </div>
        </aside>
        <main style={{ padding: 20 }}>
          <div className="card" style={{ maxWidth: 760, margin: "0 auto" }}>
            <div className="hd"><h3>实时预览：{def.name}表单（扩展区）</h3><Tag tone="outline" plain>运行时同一校验引擎</Tag></div>
            <div className="bd form-grid">
              {fields.map((f) => {
                if (f.showIf && !test(f.showIf, { ...scope, ...computed })) return null;
                const fd: FieldDef = { key: f.key, label: f.label, type: f.type === "number" ? "number" : f.type === "bool" ? "bool" : f.type === "date" ? "date" : f.type === "enum" ? "enum" : "text", options: f.options };
                const req = f.required || (f.requiredIf && test(f.requiredIf, { ...scope, ...computed }));
                const v = f.formula ? computed[f.key] : preview[f.key] ?? f.default;
                const bad = f.pattern && typeof v === "string" && v && !new RegExp(f.pattern).test(v);
                return <div key={f.key} className="field"><label>{f.label}{req && <span className="req">*</span>}{f.formula && <span className="pill">公式</span>}</label><FieldInput f={fd} value={v} readOnly={!!f.formula} invalid={!!bad || (!!req && (v === undefined || v === ""))} onChange={(val) => setPreview((p) => ({ ...p, [f.key]: val }))} />{bad && <span className="err">格式不正确</span>}</div>;
              })}
              {!fields.length && <Empty title="添加字段后在此预览" />}
            </div>
          </div>
          {design && <ImpactPanel entity={entity} design={design} fields={fields} />}
        </main>
        <aside className="right">
          {!cur ? <div className="prop-group"><span className="small muted">选择左侧字段编辑属性</span></div> : <>
            <div className="prop-group"><h4>基本</h4>
              <div className="field"><label>名称</label><input className="input" value={cur.label} onChange={(e) => set({ label: e.target.value })} /></div>
              <div className="field"><label>标识（发布后不可修改）</label><input className="input mono" value={cur.key} disabled={!!design?.history.some((h) => (h.content.fields as ExtField[] | undefined)?.some((x) => x.key === cur.key))} onChange={(e) => set({ key: e.target.value })} /></div>
              <div className="field"><label>类型</label><select className="select" value={cur.type} onChange={(e) => set({ type: e.target.value as ExtField["type"] })}>{Object.entries(TYPE_LABEL).map(([k, v]) => <option key={k} value={k}>{v}</option>)}</select></div>
              {cur.type === "enum" && <div className="field"><label>选项（每行 值:名称）</label><textarea className="textarea mono" rows={3} value={(cur.options ?? []).map((o) => `${o.value}:${o.label}`).join("\n")} onChange={(e) => set({ options: e.target.value.split("\n").filter(Boolean).map((l) => { const [value, label] = l.split(":"); return { value: value.trim(), label: (label ?? value).trim() }; }) })} /></div>}
            </div>
            <div className="prop-group"><h4>校验</h4>
              <label className="row small"><Switch on={!!cur.required} onChange={(v) => set({ required: v })} label="必填" />必填</label>
              {cur.type === "number" && <div className="grid g2"><div className="field"><label>最小</label><input className="input" type="number" value={cur.min ?? ""} onChange={(e) => set({ min: e.target.value === "" ? undefined : Number(e.target.value) })} /></div><div className="field"><label>最大</label><input className="input" type="number" value={cur.max ?? ""} onChange={(e) => set({ max: e.target.value === "" ? undefined : Number(e.target.value) })} /></div></div>}
              {cur.type === "text" && <div className="field"><label>格式（正则）</label><input className="input mono" value={cur.pattern ?? ""} onChange={(e) => set({ pattern: e.target.value || undefined })} /></div>}
            </div>
            <div className="prop-group"><h4>联动与公式</h4>
              <ExprField label="显示条件" value={cur.showIf} keys={allKeys} onChange={(v) => set({ showIf: v })} placeholder="如 is_listed == true" />
              <ExprField label="必填条件" value={cur.requiredIf} keys={allKeys} onChange={(v) => set({ requiredIf: v })} placeholder="如 level == 'A'" />
              <ExprField label="计算公式（设置后只读）" value={cur.formula} keys={allKeys} onChange={(v) => set({ formula: v })} placeholder="如 ROUND(annual_revenue / 1000, 0)" />
              <div className="field"><label>默认值</label><input className="input" value={cur.default === undefined ? "" : String(cur.default)} onChange={(e) => set({ default: e.target.value === "" ? undefined : cur.type === "number" ? Number(e.target.value) : cur.type === "bool" ? e.target.value === "true" : e.target.value })} /></div>
            </div>
            <div className="prop-group"><h4>字段权限（不选 = 有对象权限者均可）</h4>
              <RolePick label="可编辑角色" value={cur.writeRoles ?? []} roles={roles.data?.roles ?? []} onChange={(v) => set({ writeRoles: v.length ? v : undefined })} />
              <RolePick label="可查看角色" value={cur.readRoles ?? []} roles={roles.data?.roles ?? []} onChange={(v) => set({ readRoles: v.length ? v : undefined })} />
            </div>
          </>}
        </aside>
      </div>
      {historyOpen && design && <VersionModal design={design} onClose={() => setHistoryOpen(false)} onDone={designs.reload} />}
    </div>
  );
}

function ExprField({ label, value, keys, onChange, placeholder }: { label: string; value?: string; keys: string[]; onChange: (v: string | undefined) => void; placeholder: string }) {
  const check = value ? validateExpression(value, keys) : null;
  return <div className="field"><label>{label}</label><input className={`input mono${check && !check.ok ? " invalid" : ""}`} value={value ?? ""} placeholder={placeholder} onChange={(e) => onChange(e.target.value || undefined)} />{check && !check.ok && <span className="err">{check.error}</span>}{check?.ok && <span className="help">引用：{check.refs.join("、") || "无"}</span>}</div>;
}

function RolePick({ label, value, roles, onChange }: { label: string; value: string[]; roles: Array<{ id: string; name: string }>; onChange: (v: string[]) => void }) {
  return <div className="field"><label>{label}</label><select className="select" multiple size={4} value={value} onChange={(e) => onChange([...e.target.selectedOptions].map((o) => o.value))}>{roles.map((r) => <option key={r.id} value={r.id}>{r.name}</option>)}</select></div>;
}

function ImpactPanel({ entity, design, fields }: { entity: string; design: Design; fields: ExtField[] }) {
  const q = useApi<{ total: number }>(entityDef(entity).path, { limit: 1 });
  const live = (design.history.at(-1)?.content.fields as ExtField[] | undefined) ?? [];
  const removed = live.filter((f) => !fields.some((x) => x.key === f.key));
  const added = fields.filter((f) => !live.some((x) => x.key === f.key));
  const typeChanged = fields.filter((f) => live.some((x) => x.key === f.key && x.type !== f.type));
  const newlyRequired = fields.filter((f) => f.required && !live.some((x) => x.key === f.key && x.required));
  return (
    <div className="card mt-4" style={{ maxWidth: 760, margin: "16px auto 0" }}>
      <div className="hd"><h3 className="row"><GitCompare size={15} />发布影响分析（对比线上 v{design.version}）</h3></div>
      <div className="bd col small" style={{ gap: 6 }}>
        <span>现有可见记录：{q.data?.total ?? "…"} 条；新增字段 {added.length} · 移除 {removed.length} · 类型变化 {typeChanged.length} · 新增必填 {newlyRequired.length}</span>
        {removed.length > 0 && <span style={{ color: "var(--warning)" }}>移除字段：{removed.map((f) => f.label).join("、")} —— 发布后不再录入，历史值保留只读（数据不删除）</span>}
        {typeChanged.length > 0 && <span style={{ color: "var(--danger)" }}>类型变化：{typeChanged.map((f) => f.label).join("、")} —— 不兼容变更，建议新增字段并停用旧字段</span>}
        {newlyRequired.length > 0 && <span style={{ color: "var(--warning)" }}>新增必填：{newlyRequired.map((f) => f.label).join("、")} —— 既有记录在下一次编辑时要求补全，不阻塞查看与流转</span>}
        <span className="muted">API 兼容：扩展属性位于 ext 对象，新增字段为向后兼容变更；记录保存 ext_version。</span>
      </div>
    </div>
  );
}

function VersionModal({ design, onClose, onDone }: { design: Design; onClose: () => void; onDone: () => void }) {
  const [rollback, setRollback] = useState<number | null>(null);
  const { run } = useAction();
  return (
    <Modal title={`版本历史：${design.name}`} onClose={onClose} size="wide">
      <table className="table compact"><thead><tr><th>版本</th><th>发布时间</th><th>发布人</th><th>说明</th><th>内容</th><th /></tr></thead><tbody>{design.history.slice().reverse().map((h) => <tr key={h.version}><td>v{h.version}{h.version === design.version && <Tag tone="success" plain>当前</Tag>}</td><td className="small">{fmtDate(h.at, true)}</td><td>{h.by}</td><td className="small">{h.note}</td><td className="xs muted">{JSON.stringify(h.content).length} 字节</td><td>{h.version !== design.version && <Button size="sm" onClick={() => setRollback(h.version)}>回滚到此版本</Button>}</td></tr>)}</tbody></table>
      {rollback && <Confirm title={`回滚到 v${rollback}`} message="回滚会以历史内容发布一个新版本（不改写历史），已产生的记录不受影响。" onClose={() => setRollback(null)} onConfirm={() => run(() => api.post(`/designs/${design.id}/rollback`, { version: rollback }), { success: "已回滚并发布新版本" }).then(() => { onDone(); onClose(); })} />}
    </Modal>
  );
}

// ---------------------------------------------------------------- numbering
const SEG_LABEL: Record<Segment["kind"], string> = { literal: "固定文本", date: "日期", sequence: "流水号", random: "随机码", field: "字段值", company: "公司编码", dept: "部门编码", expr: "自定义函数", checksum: "校验位" };

export function NumberingPage() {
  const q = useApi<Array<NumberingRule & { counters: Array<{ key: string; value: number }> }>>("/numbering/rules");
  const [key, setKey] = useState("SO");
  const [rule, setRule] = useState<NumberingRule | null>(null);
  const [previewRes, setPreviewRes] = useState<{ errors: string[]; samples: string[]; collision_risk: number } | null>(null);
  const [batch, setBatch] = useState<string[] | null>(null);
  const { run, busy } = useAction();
  useEffect(() => { const r = q.data?.find((x) => x.key === key); if (r) setRule(structuredClone(r)); }, [q.data, key]);
  useEffect(() => { if (!rule) return; const t = setTimeout(() => { api.post<typeof previewRes>("/numbering/preview", { rule, count: 5 }).then(setPreviewRes).catch(() => undefined); }, 250); return () => clearTimeout(t); }, [rule]);
  const setSeg = (i: number, s: Segment) => setRule((r) => r && { ...r, segments: r.segments.map((x, j) => (j === i ? s : x)) });
  const live = q.data?.find((x) => x.key === key);
  return (
    <div className="page" style={{ maxWidth: "none" }}>
      <div className="page-head"><div><h1>编码规则设计器</h1><div className="sub">前缀、日期、流水号（按公司/部门与周期重置）、随机码、字段值与校验位；预览、校验、碰撞风险与批量生成</div></div></div>
      <Load q={q}>{(rules) => (
        <div className="grid" style={{ gridTemplateColumns: "260px minmax(0,1fr)", alignItems: "start" }}>
          <div className="card" style={{ maxHeight: "75vh", overflow: "auto" }}><div className="col" style={{ padding: 6, gap: 2 }}>{rules.map((r) => <button key={r.key} className="btn ghost" style={{ justifyContent: "space-between", background: r.key === key ? "var(--primary-soft)" : undefined }} onClick={() => { setKey(r.key); setBatch(null); }}><span className="small">{r.name}</span><span className="mono xs muted">{r.key} v{r.version}</span></button>)}</div></div>
          {rule && <div className="col gap-4">
            <div className="card"><div className="hd"><h3>{rule.name} <span className="mono small muted">{rule.key} · {rule.entity}</span></h3><div className="row"><Button loading={busy} onClick={() => void run(() => api.post<{ samples: string[] }>("/numbering/preview", { rule, count: 50 }), {}).then((r) => r && setBatch(r.samples))}>批量生成 50 个预览</Button><Button kind="primary" loading={busy} disabled={!!previewRes?.errors.length} onClick={() => void run(() => api.put(`/numbering/rules/${rule.key}`, rule), { success: "已发布新版本；已生成的编码不变" }).then(q.reload)}>发布</Button></div></div>
              <div className="bd col gap-3">
                {rule.segments.map((s, i) => (
                  <div key={i} className="seg-row">
                    <b className="small">{i + 1}</b>
                    <select className="select sm" style={{ width: 110 }} value={s.kind} onChange={(e) => setSeg(i, defaultSeg(e.target.value as Segment["kind"]))}>{Object.entries(SEG_LABEL).map(([k, v]) => <option key={k} value={k}>{v}</option>)}</select>
                    <SegEditor s={s} onChange={(n) => setSeg(i, n)} />
                    <div className="grow" />
                    <Button kind="ghost" size="sm" aria-label="上移" icon={<ArrowUp size={12} />} disabled={!i} onClick={() => setRule({ ...rule, segments: rule.segments.map((x, j) => (j === i - 1 ? rule.segments[i] : j === i ? rule.segments[i - 1] : x)) })} />
                    <Button kind="ghost" size="sm" aria-label="下移" icon={<ArrowDown size={12} />} disabled={i === rule.segments.length - 1} onClick={() => setRule({ ...rule, segments: rule.segments.map((x, j) => (j === i + 1 ? rule.segments[i] : j === i ? rule.segments[i + 1] : x)) })} />
                    <Button kind="ghost" size="sm" aria-label="删除" icon={<Trash2 size={12} />} onClick={() => setRule({ ...rule, segments: rule.segments.filter((_, j) => j !== i) })} />
                  </div>
                ))}
                <div className="row wrap"><Button size="sm" icon={<Plus size={12} />} onClick={() => setRule({ ...rule, segments: [...rule.segments, { kind: "literal", value: "X" }] })}>添加编码段</Button>
                  <label className="row small">分隔符 <input className="input sm" style={{ width: 50 }} value={rule.separator} onChange={(e) => setRule({ ...rule, separator: e.target.value })} /></label>
                  <label className="row small">计数范围 <select className="select sm" style={{ width: 110 }} value={rule.scope} onChange={(e) => setRule({ ...rule, scope: e.target.value as "company" })}><option value="tenant">全租户</option><option value="company">按公司</option><option value="dept">按部门</option></select></label>
                  <label className="row small">最大长度 <input className="input sm" type="number" style={{ width: 70 }} value={rule.maxLength} onChange={(e) => setRule({ ...rule, maxLength: Number(e.target.value) })} /></label></div>
              </div>
            </div>
            <div className="grid g2">
              <div className="card"><div className="hd"><h3>预览与校验</h3></div><div className="bd col gap-2">
                {previewRes?.errors.length ? previewRes.errors.map((e) => <div key={e} className="callout danger small">{e}</div>) : <div className="callout ok small">规则校验通过</div>}
                {previewRes?.samples.map((s) => <code key={s} className="panel">{s}</code>)}
                {previewRes && previewRes.collision_risk > 0 && <div className="callout warn small">纯随机规则在 10 万条规模下的碰撞概率约 {(previewRes.collision_risk * 100).toFixed(2)}%，系统会在生成时校验唯一并重试（最多 8 次）</div>}
              </div></div>
              <div className="card"><div className="hd"><h3>序列计数器</h3></div><div className="bd">{live?.counters.length ? <table className="table compact"><thead><tr><th>范围 / 周期</th><th className="right">当前值</th></tr></thead><tbody>{live.counters.map((c) => <tr key={c.key}><td className="mono xs">{c.key}</td><td className="num">{c.value}</td></tr>)}</tbody></table> : <span className="small muted">尚未生成编码</span>}<p className="xs muted mt-2">计数器在事务内原子递增（后端以行锁或序列实现）；作废单据的编号不回收，保证不重复。</p></div></div>
            </div>
            {batch && <div className="card"><div className="hd"><h3>批量生成预览（未占用序列）</h3><Button size="sm" icon={<Copy size={12} />} onClick={() => { void navigator.clipboard?.writeText(batch.join("\n")); toast("success", "已复制"); }}>复制</Button></div><div className="bd" style={{ columns: 4, fontFamily: "var(--mono)", fontSize: 12 }}>{batch.map((b) => <div key={b}>{b}</div>)}</div></div>}
          </div>}
        </div>
      )}</Load>
    </div>
  );
}

function defaultSeg(kind: Segment["kind"]): Segment {
  switch (kind) {
    case "literal": return { kind, value: "X" };
    case "date": return { kind, format: "YYMM" };
    case "sequence": return { kind, width: 4, start: 1, step: 1, reset: "monthly" };
    case "random": return { kind, length: 6, charset: "alnum" };
    case "field": return { kind, field: "category", transform: "first2" };
    case "expr": return { kind, expression: "UPPER(LEFT(name, 2))" };
    case "checksum": return { kind, algorithm: "mod10" };
    default: return { kind } as Segment;
  }
}

function SegEditor({ s, onChange }: { s: Segment; onChange: (s: Segment) => void }) {
  switch (s.kind) {
    case "literal": return <input className="input sm" style={{ width: 120 }} value={s.value} onChange={(e) => onChange({ ...s, value: e.target.value })} aria-label="固定文本" />;
    case "date": return <select className="select sm" style={{ width: 120 }} value={s.format} onChange={(e) => onChange({ ...s, format: e.target.value as "YYMM" })}>{["YYYY", "YY", "YYYYMM", "YYMM", "YYYYMMDD", "YYMMDD"].map((f) => <option key={f}>{f}</option>)}</select>;
    case "sequence": return <span className="row small" style={{ gap: 6 }}>位数 <input className="input sm" type="number" style={{ width: 56 }} value={s.width} onChange={(e) => onChange({ ...s, width: Number(e.target.value) })} />起始 <input className="input sm" type="number" style={{ width: 56 }} value={s.start ?? 1} onChange={(e) => onChange({ ...s, start: Number(e.target.value) })} />步长 <input className="input sm" type="number" style={{ width: 50 }} value={s.step ?? 1} onChange={(e) => onChange({ ...s, step: Number(e.target.value) })} />重置 <select className="select sm" style={{ width: 80 }} value={s.reset} onChange={(e) => onChange({ ...s, reset: e.target.value as "never" })}><option value="never">不重置</option><option value="yearly">每年</option><option value="monthly">每月</option><option value="daily">每日</option></select></span>;
    case "random": return <span className="row small" style={{ gap: 6 }}>长度 <input className="input sm" type="number" style={{ width: 56 }} value={s.length} onChange={(e) => onChange({ ...s, length: Number(e.target.value) })} /><select className="select sm" style={{ width: 100 }} value={s.charset} onChange={(e) => onChange({ ...s, charset: e.target.value as "digits" })}><option value="digits">数字</option><option value="upper">大写字母</option><option value="alnum">字母数字</option></select></span>;
    case "field": return <span className="row small" style={{ gap: 6 }}><input className="input sm" style={{ width: 110 }} value={s.field} onChange={(e) => onChange({ ...s, field: e.target.value })} aria-label="字段" /><select className="select sm" style={{ width: 90 }} value={s.transform ?? ""} onChange={(e) => onChange({ ...s, transform: (e.target.value || undefined) as "upper" })}><option value="">原样</option><option value="upper">大写</option><option value="first2">前 2 位</option><option value="first3">前 3 位</option></select></span>;
    case "expr": return <input className="input sm mono" style={{ width: 240 }} value={s.expression} onChange={(e) => onChange({ ...s, expression: e.target.value })} aria-label="表达式" />;
    case "checksum": return <select className="select sm" style={{ width: 100 }} value={s.algorithm} onChange={(e) => onChange({ ...s, algorithm: e.target.value as "mod10" })}><option value="mod10">Luhn mod10</option><option value="mod11">mod11</option></select>;
    default: return null;
  }
}

// ---------------------------------------------------------------- code generator
const pascal = (k: string) => k.split(/[._]/).map((p) => p[0].toUpperCase() + p.slice(1)).join("");
const tsType = (f: FieldDef) => (["int", "number", "percent", "rating"].includes(f.type) ? "number" : f.type === "bool" ? "boolean" : ["multi", "tags"].includes(f.type) ? "string[]" : f.type === "json" ? "Record<string, unknown>" : "string");
const pyType = (f: FieldDef) => (f.type === "int" ? "int" : ["number", "percent", "rating"].includes(f.type) ? "float" : ["money", "qty", "rate"].includes(f.type) ? "Decimal" : f.type === "bool" ? "bool" : f.type === "date" ? "date" : f.type === "datetime" ? "datetime" : ["multi", "tags"].includes(f.type) ? "list[str]" : f.type === "json" ? "dict" : "str");
const sqlType = (f: FieldDef) => (f.type === "int" ? "integer" : ["money"].includes(f.type) ? "numeric(18,2)" : f.type === "qty" ? "numeric(18,4)" : f.type === "rate" ? "numeric(18,6)" : ["number", "percent", "rating"].includes(f.type) ? "double precision" : f.type === "bool" ? "boolean" : f.type === "date" ? "date" : f.type === "datetime" ? "timestamptz" : ["multi", "tags", "json", "geo"].includes(f.type) ? "jsonb" : f.type === "textarea" ? "text" : "varchar(500)");

function generate(def: EntityDef, template: string, opts: { audit: boolean; softDelete: boolean }): Record<string, string> {
  const N = pascal(def.key);
  const table = def.key.replace(".", "_");
  const fields = def.fields;
  const files: Record<string, string> = {};
  files[`frontend/src/${def.key}/types.ts`] = `// 由代码生成器基于 ${def.key} 元数据生成（模板 ${template}）。请勿手改：修改元数据后重新生成。\nexport interface ${N} {\n  id: string;\n  version: number;\n  state: ${def.lifecycle ? Object.keys(def.lifecycle.states).map((s) => `"${s}"`).join(" | ") : '"active"'};\n${fields.map((f) => `  ${f.key}${f.required ? "" : "?"}: ${tsType(f)}${f.required ? "" : " | null"}; // ${f.label}${f.system ? "（系统）" : ""}${f.formula ? `（公式：${f.formula}）` : ""}`).join("\n")}\n${def.lines ? `  lines: Array<{ ${def.lines.fields.map((f) => `${f.key}?: ${tsType(f)}`).join("; ")} }>;\n` : ""}}\n`;
  files[`frontend/src/${def.key}/api.ts`] = `import { api } from "@/platform/api/client";\nimport type { ${N} } from "./types";\n\nconst base = "${def.path}";\nexport const list${N} = (q: Record<string, unknown>) => api.get<{ items: ${N}[]; total: number }>(base, q);\nexport const get${N} = (id: string) => api.get<${N}>(\`\${base}/\${id}\`);\nexport const create${N} = (body: Partial<${N}>, idempotencyKey: string) => api.post<${N}>(base, body, { idempotencyKey });\nexport const update${N} = (id: string, version: number, values: Partial<${N}>) => api.patch<${N}>(\`\${base}/\${id}\`, { version, values });\n${def.lifecycle?.transitions.filter((t) => !t.internal).map((t) => `export const ${t.action}${N} = (id: string, version: number, reason = "") => api.post(\`\${base}/\${id}/actions/${t.action}\`, { version, reason });`).join("\n") ?? ""}\n`;
  files[`frontend/src/${def.key}/${N}List.tsx`] = `import { EntityWorkspace } from "@/platform/pages/entity/EntityWorkspace";\nimport { moduleByKey } from "@/platform/app/nav";\n\n/** 列表 + 表单 + 详情由元数据驱动；需要定制时在此组合或覆盖列。 */\nexport default function ${N}List() {\n  return <EntityWorkspace entity="${def.key}" module={moduleByKey("${def.system}")!} />;\n}\n`;
  files[`backend/app/${table}/schemas.py`] = `# 由代码生成器生成 —— ${def.name}\nfrom datetime import date, datetime\nfrom decimal import Decimal\nfrom pydantic import BaseModel, Field\n\nclass ${N}In(BaseModel):\n    model_config = {"extra": "forbid"}\n${fields.filter((f) => !f.system && !f.formula).map((f) => `    ${f.key}: ${pyType(f)}${f.required ? "" : " | None = None"}${f.maxLength ? `  # max_length=${f.maxLength}` : ""}`).join("\n")}\n\nclass ${N}Out(${N}In):\n    id: str\n    version: int\n    state: str\n${fields.filter((f) => f.system || f.formula).map((f) => `    ${f.key}: ${pyType(f)} | None = None`).join("\n")}\n`;
  files[`backend/app/${table}/router.py`] = `# 由代码生成器生成 —— 每个路由必须经过统一的授权依赖（权限码 + 数据范围 + 字段投影）\nfrom fastapi import APIRouter, Depends, Header\nfrom app.platform.security import require, Context\nfrom app.platform.records import RecordService\nfrom .schemas import ${N}In, ${N}Out\n\nrouter = APIRouter(prefix="${API_PREFIX}${def.path}", tags=["${def.system}"])\nsvc = RecordService("${def.key}")\n\n@router.get("")\ndef list_(ctx: Context = Depends(require("${def.key}:read")), search: str = "", offset: int = 0, limit: int = 20):\n    return svc.list(ctx, search=search, offset=offset, limit=min(limit, 200))\n\n@router.post("", status_code=201, response_model=${N}Out)\ndef create(body: ${N}In, idempotency_key: str = Header(..., alias="Idempotency-Key"), ctx: Context = Depends(require("${def.key}:create"))):\n    return svc.create(ctx, body.model_dump(exclude_none=True), idempotency_key)\n\n@router.patch("/{id}", response_model=${N}Out)\ndef update(id: str, body: dict, ctx: Context = Depends(require("${def.key}:update"))):\n    return svc.update(ctx, id, body["values"], expected_version=body["version"])\n${def.lifecycle?.transitions.filter((t) => !t.internal).map((t) => `\n@router.post("/{id}/actions/${t.action}")\ndef ${t.action}(id: str, body: dict, ctx: Context = Depends(require("${t.permission ?? `${def.key}:${t.action}`}"))):\n    return svc.transition(ctx, id, "${t.action}", body)`).join("\n") ?? ""}\n`;
  files[`backend/migrations/${table}.sql`] = `-- 由代码生成器生成（PostgreSQL）。只做向前兼容的变更；删除列需单独的数据迁移计划。\nCREATE TABLE IF NOT EXISTS ${table} (\n  id varchar(40) PRIMARY KEY,\n  tenant_id varchar(40) NOT NULL,\n  company_id varchar(40) NOT NULL,\n  dept_id varchar(40) NOT NULL,\n  owner_id varchar(40) NOT NULL,\n  scope varchar(16) NOT NULL DEFAULT '${def.scope}',\n  state varchar(32) NOT NULL DEFAULT '${def.lifecycle?.initial ?? "active"}',\n  version integer NOT NULL DEFAULT 1,\n${fields.map((f) => `  ${f.key} ${sqlType(f)}${f.required && !f.system && !f.formula ? " NOT NULL" : ""},`).join("\n")}\n${def.lines ? "  lines jsonb NOT NULL DEFAULT '[]',\n" : ""}  ext jsonb NOT NULL DEFAULT '{}',\n  ext_version integer,\n${opts.softDelete ? "  deleted_at timestamptz,\n" : ""}  created_at timestamptz NOT NULL DEFAULT now(),\n  created_by varchar(40) NOT NULL,\n  updated_at timestamptz NOT NULL DEFAULT now(),\n  updated_by varchar(40) NOT NULL\n);\nCREATE INDEX IF NOT EXISTS ix_${table}_scope ON ${table} (tenant_id, company_id, dept_id, owner_id);\nCREATE INDEX IF NOT EXISTS ix_${table}_state ON ${table} (tenant_id, state);\n${fields.filter((f) => f.unique).map((f) => `CREATE UNIQUE INDEX IF NOT EXISTS ux_${table}_${f.key} ON ${table} (tenant_id, company_id, ${f.key})${opts.softDelete ? " WHERE deleted_at IS NULL" : ""};`).join("\n")}\n-- 行级隔离（纵深防御）：应用层授权之外再启用 RLS\nALTER TABLE ${table} ENABLE ROW LEVEL SECURITY;\nCREATE POLICY ${table}_tenant ON ${table} USING (tenant_id = current_setting('app.tenant_id'));\n${opts.audit ? `-- 审计由平台统一审计表 audit_event 记录（actor/role/scope/changes/outcome）` : ""}\n`;
  const spec = buildOpenApi() as { paths: Record<string, unknown> };
  files[`docs/${def.key}.openapi.json`] = JSON.stringify(Object.fromEntries(Object.entries(spec.paths).filter(([p]) => p.startsWith(def.path))), null, 2);
  files[`docs/${def.key}.md`] = `# ${def.name}（${def.key}）\n\n- 负责部门：${def.owners.join("、")}；默认可见范围：${def.scope}${def.master ? "；主数据" : ""}\n- 状态：${def.lifecycle ? Object.entries(def.lifecycle.states).map(([k, s]) => `${s.label}(${k})`).join(" → ") : "无生命周期"}\n\n## 字段\n\n| 字段 | 名称 | 类型 | 必填 | 说明 |\n|---|---|---|---|---|\n${fields.map((f) => `| ${f.key} | ${f.label} | ${f.type} | ${f.required ? "是" : ""} | ${[f.system ? "系统维护" : "", f.formula ? `公式 ${f.formula}` : "", f.sensitive ? `敏感：${f.sensitive}` : "", f.unique ? "唯一" : "", f.help ?? ""].filter(Boolean).join("；")} |`).join("\n")}\n\n## 状态动作\n\n${def.lifecycle?.transitions.map((t) => `- **${t.label}**（${t.action}）：${t.from.join("/")} → ${t.to || "不变"}；权限 \`${t.permission ?? `${def.key}:${t.action}`}\`${t.workflow ? `；流程 ${t.workflow}` : ""}${t.guardMsg ? `；前置：${t.guardMsg}` : ""}${t.sod ? "；职责分离" : ""}`).join("\n") ?? "无"}\n`;
  return files;
}

export function CodegenPage() {
  const { can } = useSession();
  const [entities, setEntities] = useState<string[]>(["crm.visit"]);
  const [template, setTemplate] = useState("standard-v1");
  const [opts, setOpts] = useState({ audit: true, softDelete: true });
  const [file, setFile] = useState<string | null>(null);
  const files = useMemo(() => Object.assign({}, ...entities.map((k) => generate(entityDef(k), template, opts))) as Record<string, string>, [entities, template, opts]);
  const names = Object.keys(files);
  const current = file && files[file] ? file : names[0];
  const download = () => { const bundle = names.map((n) => `===== ${n} =====\n${files[n]}`).join("\n\n"); const a = document.createElement("a"); a.href = URL.createObjectURL(new Blob([bundle], { type: "text/plain" })); a.download = `codegen-${entities.length}-entities.txt`; a.click(); };
  return (
    <div className="page" style={{ maxWidth: "none" }}>
      <div className="page-head"><div><h1>代码生成器</h1><div className="sub">从同一元数据生成前端（类型、API、列表/表单）、后端（Pydantic、FastAPI 路由）、数据库迁移（含 RLS）与接口文档；支持批量与模板</div></div><div className="row"><Button icon={<Download size={14} />} onClick={download} disabled={!can("lc.design:export") && !can("lc.design:read")}>下载全部（{names.length} 个文件）</Button></div></div>
      <div className="callout info" style={{ marginBottom: 12 }}><FileCode2 size={16} /><div className="grow small">生成结果是起点而非最终交付：需开发者合入代码仓库、补充业务效果（effects）与测试，并经代码评审与 CI。</div></div>
      <div className="grid" style={{ gridTemplateColumns: "280px minmax(0,1fr)", alignItems: "start" }}>
        <div className="card"><div className="bd col gap-3">
          <div className="field"><label>模板</label><select className="select" value={template} onChange={(e) => setTemplate(e.target.value)}><option value="standard-v1">标准 CRUD（含生命周期）</option><option value="master-v1">主数据（停用而非删除）</option><option value="readonly-v1">只读报表</option></select></div>
          <label className="row small"><Switch on={opts.audit} onChange={(v) => setOpts({ ...opts, audit: v })} label="审计" />统一审计</label>
          <label className="row small"><Switch on={opts.softDelete} onChange={(v) => setOpts({ ...opts, softDelete: v })} label="软删除" />软删除</label>
          <div className="field"><label>业务对象（可多选批量生成）</label><div className="col" style={{ maxHeight: 380, overflow: "auto", gap: 2 }}>{ENTITIES.map((d) => <label key={d.key} className="check small"><input type="checkbox" checked={entities.includes(d.key)} onChange={() => setEntities((x) => (x.includes(d.key) ? x.filter((y) => y !== d.key) : [...x, d.key]))} />{d.name}<span className="mono xs muted">{d.key}</span>{d.relations?.length ? <span className="pill">关联 {d.relations.length}</span> : null}</label>)}</div></div>
        </div></div>
        <div className="card">
          <div className="tabs">{names.map((n) => <button key={n} className={n === current ? "on" : ""} onClick={() => setFile(n)} title={n}>{n.split("/").pop()}</button>)}</div>
          <div className="bd">{current ? <><div className="row between"><span className="mono xs muted">{current}</span><Button size="sm" icon={<Copy size={12} />} onClick={() => { void navigator.clipboard?.writeText(files[current]); toast("success", "已复制"); }}>复制</Button></div><pre className="code-view mt-2">{files[current]}</pre></> : <Empty title="请选择业务对象" />}</div>
        </div>
      </div>
    </div>
  );
}

