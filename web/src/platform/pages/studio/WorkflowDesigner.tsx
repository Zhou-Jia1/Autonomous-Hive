import { useCallback, useEffect, useMemo, useState } from "react";
import { addEdge, Background, Controls, MarkerType, MiniMap, ReactFlow, useEdgesState, useNodesState } from "@xyflow/react";
import type { Connection, Edge, Node } from "@xyflow/react";
import "@xyflow/react/dist/style.css";
import dagre from "@dagrejs/dagre";
import { Bot, GitBranch, GitFork, GitMerge, History, LayoutGrid, Play, Plus, Rocket, Save, ShieldCheck, Split, Trash2, UserCheck } from "lucide-react";
import { api } from "../../api/client.ts";
import { useAction, useApi, useUnsaved } from "../../api/hooks.ts";
import { Button, Confirm, Empty, fmtDate, Load, Modal, Tag } from "../../ui/kit.tsx";
import type { AssigneeSpec, NodeType, WfDefinition, WfEdge, WfNode } from "../../core/workflow.ts";
import { test, validateExpression } from "../../core/expr.ts";
import { ENTITIES, maybeEntity } from "../../core/registry.ts";

const NODE_META: Record<NodeType, { label: string; color: string; icon: typeof Play }> = {
  start: { label: "开始", color: "#0b8f84", icon: Play }, approval: { label: "审批", color: "#3651d4", icon: UserCheck }, condition: { label: "条件网关", color: "#d97706", icon: GitBranch },
  parallel: { label: "并行分支", color: "#7c3aed", icon: GitFork }, join: { label: "汇聚", color: "#7c3aed", icon: GitMerge }, subprocess: { label: "子流程", color: "#0891b2", icon: Split },
  ai: { label: "AI 评估", color: "#a21caf", icon: Bot }, notify: { label: "抄送", color: "#475569", icon: UserCheck }, end: { label: "结束", color: "#12805c", icon: ShieldCheck },
};

function toFlow(def: WfDefinition): { nodes: Node[]; edges: Edge[] } {
  const nodes: Node[] = def.nodes.map((n) => ({ id: n.id, position: { x: n.x ?? 0, y: n.y ?? 0 }, data: { node: n }, style: { border: `2px solid ${NODE_META[n.type].color}`, borderRadius: n.type === "condition" || n.type === "parallel" || n.type === "join" ? 22 : 10, padding: 6, width: 170, fontSize: 12, background: "var(--surface)", color: "var(--text)" }, type: "default" }));
  const edges: Edge[] = def.edges.map((e) => ({ id: e.id, source: e.from, target: e.to, label: e.isDefault ? `默认${e.label ? `·${e.label}` : ""}` : e.label ?? (e.condition ? e.condition : undefined), data: { edge: e }, markerEnd: { type: MarkerType.ArrowClosed }, style: { stroke: e.isDefault ? "#94a3b8" : e.condition ? "#d97706" : "#64748b" }, labelStyle: { fontSize: 11 } }));
  const missing = def.nodes.some((n) => n.x === undefined);
  if (missing) layout(nodes, edges);
  return { nodes, edges };
}

function layout(nodes: Node[], edges: Edge[]) {
  const g = new dagre.graphlib.Graph();
  g.setGraph({ rankdir: "LR", nodesep: 40, ranksep: 70 });
  g.setDefaultEdgeLabel(() => ({}));
  nodes.forEach((n) => g.setNode(n.id, { width: 180, height: 60 }));
  edges.forEach((e) => g.setEdge(e.source, e.target));
  dagre.layout(g);
  nodes.forEach((n) => { const p = g.node(n.id); n.position = { x: p.x - 90, y: p.y - 30 }; });
}

const nodeOf = (n: Node): WfNode => (n.data as unknown as { node: WfNode }).node;

function nodeLabel(n: WfNode): string {
  const a = n.assignee;
  const who = !a ? "" : a.kind === "role" ? `角色 ${a.value}` : a.kind === "manager" ? `上级（${a.levels ?? 1} 级）` : a.kind === "dept_head" ? "部门负责人" : a.kind === "user" ? `人员 ${a.value}` : a.kind === "field" ? `字段 ${a.value}` : a.kind;
  return `${NODE_META[n.type].label}｜${n.name}${who ? `\n${who}${n.mode && n.mode !== "any" ? ` · ${n.mode === "all" ? "会签" : "依次"}` : ""}` : ""}${n.timeoutHours ? `\n${n.timeoutHours}h 超时升级` : ""}${n.subprocess ? `\n→ ${n.subprocess}` : ""}`;
}

export function WorkflowPage() {
  const defs = useApi<WfDefinition[]>("/workflow/definitions");
  const keys = useMemo(() => [...new Set((defs.data ?? []).map((d) => d.key))], [defs.data]);
  const [key, setKey] = useState("contract_review");
  const [creating, setCreating] = useState(false);
  return (
    <div className="page" style={{ maxWidth: "none" }}>
      <div className="page-head"><div><h1>流程设计器</h1><div className="sub">图形化编排：条件分支（含默认分支）、并行分支与汇聚、子流程、AI 评估（只提供建议）、抄送；校验 → 草稿 → 发布版本 → 回滚；运行中实例保持原版本</div></div>
        <div className="row"><select className="select" style={{ width: 240 }} value={key} onChange={(e) => setKey(e.target.value)} aria-label="选择流程">{keys.map((k) => { const d = defs.data!.filter((x) => x.key === k).sort((a, b) => b.version - a.version)[0]; return <option key={k} value={k}>{d.name}（{k}）</option>; })}</select><Button icon={<Plus size={14} />} onClick={() => setCreating(true)}>新建流程</Button></div></div>
      <Load q={defs}>{(all) => <Editor key={key + all.length} defKey={key} all={all} onChanged={defs.reload} />}</Load>
      {creating && <NewFlow onClose={() => setCreating(false)} onCreated={(k) => { setCreating(false); defs.reload(); setKey(k); }} />}
    </div>
  );
}

function NewFlow({ onClose, onCreated }: { onClose: () => void; onCreated: (key: string) => void }) {
  const [key, setKey] = useState("");
  const [name, setName] = useState("");
  const [entity, setEntity] = useState("");
  const { run, busy } = useAction();
  const create = () => run(() => api.put(`/workflow/definitions/${key}`, { key, name, entity: entity || null, version: 0, status: "draft", nodes: [{ id: "start", type: "start", name: "提交" }, { id: "a1", type: "approval", name: "直属上级审批", assignee: { kind: "manager", levels: 1 }, mode: "any", timeoutHours: 48 }, { id: "end", type: "end", name: "通过", outcome: "approved" }], edges: [{ id: "e1", from: "start", to: "a1" }, { id: "e2", from: "a1", to: "end" }] }), { success: "已创建草稿" }).then(() => onCreated(key));
  return <Modal title="新建流程" onClose={onClose} footer={<><Button onClick={onClose}>取消</Button><Button kind="primary" loading={busy} disabled={!/^[a-z][a-z0-9_]{2,40}$/.test(key) || !name} onClick={() => void create()}>创建</Button></>}><div className="col gap-3"><div className="field"><label>标识（小写字母开头）</label><input className="input mono" value={key} onChange={(e) => setKey(e.target.value)} /></div><div className="field"><label>名称</label><input className="input" value={name} onChange={(e) => setName(e.target.value)} /></div><div className="field"><label>关联表单（业务对象）</label><select className="select" value={entity} onChange={(e) => setEntity(e.target.value)}><option value="">通用</option>{ENTITIES.filter((d) => d.lifecycle).map((d) => <option key={d.key} value={d.key}>{d.name}</option>)}</select></div></div></Modal>;
}

function Editor({ defKey, all, onChanged }: { defKey: string; all: WfDefinition[]; onChanged: () => void }) {
  const versions = all.filter((d) => d.key === defKey).sort((a, b) => b.version - a.version);
  const draft = versions.find((d) => d.status === "draft");
  const published = versions.find((d) => d.status === "published");
  const base = draft ?? published ?? versions[0];
  const initial = useMemo(() => toFlow(base), [base]);
  const [nodes, setNodes, onNodesChange] = useNodesState(initial.nodes.map((n) => ({ ...n, data: { ...n.data, label: nodeLabel(nodeOf(n)) } })));
  const [edges, setEdges, onEdgesChange] = useEdgesState(initial.edges);
  const [selNode, setSelNode] = useState<string | null>(null);
  const [selEdge, setSelEdge] = useState<string | null>(null);
  const [meta, setMeta] = useState({ name: base.name, entity: base.entity });
  const [validation, setValidation] = useState<{ errors: string[]; warnings: string[] } | null>(null);
  const [dirty, setDirty] = useState(false);
  const [simOpen, setSimOpen] = useState(false);
  const [histOpen, setHistOpen] = useState(false);
  const { run, busy } = useAction();
  useUnsaved(dirty);
  const instances = useApi<Array<{ id: string; version: number; state: string }>>("/workflow/instances", { key: defKey });
  const current = (): WfDefinition => ({
    key: defKey, name: meta.name, entity: meta.entity, version: 0, status: "draft", updated_at: "", updated_by: "",
    nodes: nodes.map((n) => ({ ...nodeOf(n), x: Math.round(n.position.x), y: Math.round(n.position.y) })),
    edges: edges.map((e) => ({ ...((e.data as { edge?: WfEdge })?.edge ?? {}), id: e.id, from: e.source, to: e.target })),
  });
  const updateNode = (id: string, patch: Partial<WfNode>) => { setNodes((ns) => ns.map((n) => { if (n.id !== id) return n; const node = { ...nodeOf(n), ...patch }; return { ...n, data: { node, label: nodeLabel(node) }, style: { ...n.style, border: `2px solid ${NODE_META[node.type].color}` } }; })); setDirty(true); };
  const updateEdge = (id: string, patch: Partial<WfEdge>) => { setEdges((es) => es.map((e) => { if (e.id !== id) return e; const edge = { ...((e.data as { edge?: WfEdge })?.edge ?? { id, from: e.source, to: e.target }), ...patch }; return { ...e, data: { edge }, label: edge.isDefault ? "默认" : edge.label ?? edge.condition, style: { stroke: edge.isDefault ? "#94a3b8" : edge.condition ? "#d97706" : "#64748b" } }; })); setDirty(true); };
  const addNode = (type: NodeType) => { const id = `${type}_${Date.now().toString(36).slice(-4)}`; const node: WfNode = { id, type, name: NODE_META[type].label, ...(type === "approval" ? { assignee: { kind: "manager", levels: 1 } as AssigneeSpec, mode: "any" as const, timeoutHours: 48 } : {}), ...(type === "end" ? { outcome: "approved" as const } : {}) }; setNodes((ns) => [...ns, { id, position: { x: 120 + ns.length * 20, y: 260 }, data: { node, label: nodeLabel(node) }, style: { border: `2px solid ${NODE_META[type].color}`, borderRadius: 10, padding: 6, width: 170, fontSize: 12, background: "var(--surface)", color: "var(--text)" } }]); setSelNode(id); setDirty(true); };
  const onConnect = useCallback((c: Connection) => { setEdges((es) => addEdge({ ...c, id: `e_${Date.now().toString(36)}`, markerEnd: { type: MarkerType.ArrowClosed }, data: { edge: { id: "", from: c.source, to: c.target } } }, es)); setDirty(true); }, [setEdges]);
  const validate = () => run(() => api.post<{ errors: string[]; warnings: string[] }>(`/workflow/definitions/${defKey}/validate`, current())).then((r) => r && setValidation(r));
  const save = () => run(() => api.put<{ validation: { errors: string[]; warnings: string[] } }>(`/workflow/definitions/${defKey}`, current()), { success: "草稿已保存" }).then((r) => { if (r) { setValidation(r.validation); setDirty(false); onChanged(); } });
  const publish = () => run(async () => { await api.put(`/workflow/definitions/${defKey}`, current()); return api.post<WfDefinition>(`/workflow/definitions/${defKey}/publish`, { changelog: "设计器发布" }); }, { success: (d) => `已发布 v${d.version}；新提交的单据使用新版本` }).then(() => { setDirty(false); onChanged(); });
  useEffect(() => { void validate(); }, []); // eslint-disable-line react-hooks/exhaustive-deps
  const sn = nodes.find((n) => n.id === selNode);
  const node = sn ? nodeOf(sn) : null;
  const se = edges.find((e) => e.id === selEdge);
  const edge = se ? ((se.data as { edge?: WfEdge })?.edge ?? { id: se.id, from: se.source, to: se.target }) : null;
  const entityFields = maybeEntity(meta.entity ?? "")?.fields.map((f) => f.key) ?? [];
  const running = (instances.data ?? []).filter((i) => i.state === "running");
  return (
    <>
      <div className="row wrap" style={{ marginBottom: 10 }}>
        <input className="input" style={{ width: 220 }} value={meta.name} onChange={(e) => { setMeta({ ...meta, name: e.target.value }); setDirty(true); }} aria-label="流程名称" />
        <select className="select" style={{ width: 180 }} value={meta.entity ?? ""} onChange={(e) => { setMeta({ ...meta, entity: e.target.value || null }); setDirty(true); }} aria-label="关联表单"><option value="">通用流程</option>{ENTITIES.filter((d) => d.lifecycle).map((d) => <option key={d.key} value={d.key}>{d.name}</option>)}</select>
        {published && <Tag tone="success">线上 v{published.version}</Tag>}{draft && <Tag tone="warning">有草稿</Tag>}{dirty && <Tag tone="warning">未保存</Tag>}
        <Tag tone="outline" plain>运行中实例 {running.length}（{[...new Set(running.map((i) => `v${i.version}`))].join("、") || "—"}）</Tag>
        <div className="grow" />
        <Button icon={<LayoutGrid size={14} />} onClick={() => { const ns = nodes.map((n) => ({ ...n })); layout(ns, edges); setNodes(ns); setDirty(true); }}>自动布局</Button>
        <Button icon={<Play size={14} />} onClick={() => setSimOpen(true)}>路径模拟</Button>
        <Button icon={<History size={14} />} onClick={() => setHistOpen(true)}>版本</Button>
        <Button icon={<ShieldCheck size={14} />} loading={busy} onClick={() => void validate()}>校验</Button>
        <Button icon={<Save size={14} />} loading={busy} onClick={() => void save()}>保存草稿</Button>
        <Button kind="primary" icon={<Rocket size={14} />} loading={busy} disabled={!!validation?.errors.length} onClick={() => void publish()}>发布</Button>
      </div>
      {validation && (validation.errors.length || validation.warnings.length) ? <div className={`callout ${validation.errors.length ? "danger" : "warn"}`} style={{ marginBottom: 10 }}><ShieldCheck size={16} /><div className="grow small">{[...validation.errors.map((e) => `错误：${e}`), ...validation.warnings.map((w) => `提示：${w}`)].join("；")}</div></div> : validation ? <div className="callout ok" style={{ marginBottom: 10 }}><ShieldCheck size={16} /><div className="grow small">校验通过：可达性、默认分支、并行汇聚、子流程循环、条件表达式均已检查</div></div> : null}
      <div className="designer" style={{ gridTemplateColumns: "180px 1fr 320px" }}>
        <aside><div className="palette">{(Object.keys(NODE_META) as NodeType[]).filter((t) => t !== "start").map((t) => { const M = NODE_META[t]; return <button key={t} className="p-item" style={{ cursor: "pointer", borderLeft: `3px solid ${M.color}` }} onClick={() => addNode(t)}><M.icon size={14} />{M.label}</button>; })}<p className="xs muted">点击添加节点，拖动节点右侧连接点到目标节点建立连线。选中连线可设置条件。</p></div></aside>
        <main>
          <ReactFlow nodes={nodes} edges={edges} onNodesChange={(c) => { onNodesChange(c); if (c.some((x) => x.type === "position" || x.type === "remove")) setDirty(true); }} onEdgesChange={(c) => { onEdgesChange(c); if (c.some((x) => x.type === "remove")) setDirty(true); }} onConnect={onConnect} onNodeClick={(_, n) => { setSelNode(n.id); setSelEdge(null); }} onEdgeClick={(_, e) => { setSelEdge(e.id); setSelNode(null); }} fitView colorMode="system">
            <Background /><Controls /><MiniMap pannable zoomable />
          </ReactFlow>
        </main>
        <aside className="right">
          {node ? <NodeInspector node={node} all={all} fields={entityFields} onChange={(p) => updateNode(node.id, p)} onDelete={() => { setNodes((ns) => ns.filter((n) => n.id !== node.id)); setEdges((es) => es.filter((e) => e.source !== node.id && e.target !== node.id)); setSelNode(null); setDirty(true); }} nodes={nodes.map((n) => nodeOf(n))} />
            : edge ? <div className="prop-group"><h4>连线 {edge.from} → {edge.to}</h4>
              <label className="row small"><input type="checkbox" checked={!!edge.isDefault} onChange={(e) => updateEdge(edge.id, { isDefault: e.target.checked, condition: e.target.checked ? undefined : edge.condition })} />默认分支（其他条件都不满足时）</label>
              {!edge.isDefault && <ConditionInput value={edge.condition} fields={entityFields} onChange={(v) => updateEdge(edge.id, { condition: v })} />}
              <div className="field"><label>显示名称</label><input className="input" value={edge.label ?? ""} onChange={(e) => updateEdge(edge.id, { label: e.target.value || undefined })} /></div>
              <Button kind="danger" size="sm" icon={<Trash2 size={12} />} onClick={() => { setEdges((es) => es.filter((e) => e.id !== edge.id)); setSelEdge(null); setDirty(true); }}>删除连线</Button>
            </div> : <div className="prop-group"><span className="small muted">选择节点或连线编辑属性</span></div>}
        </aside>
      </div>
      {simOpen && <Simulator def={current()} onClose={() => setSimOpen(false)} />}
      {histOpen && <Versions versions={versions} defKey={defKey} onClose={() => setHistOpen(false)} onDone={onChanged} />}
    </>
  );
}

function ConditionInput({ value, fields, onChange }: { value?: string; fields: string[]; onChange: (v?: string) => void }) {
  const check = value ? validateExpression(value, fields.length ? [...fields, "lines", "ai", "initiator"] : undefined) : null;
  return <div className="field"><label>条件（受控表达式）</label><input className={`input mono${check && !check.ok ? " invalid" : ""}`} value={value ?? ""} placeholder="如 total > 200000 || ai.risk == 'high'" onChange={(e) => onChange(e.target.value || undefined)} />{check && !check.ok ? <span className="err">{check.error}</span> : <span className="help">可用字段：{fields.slice(0, 10).join("、")}{fields.length > 10 ? "…" : ""}；ai.risk；initiator.id</span>}</div>;
}

function NodeInspector({ node, all, fields, nodes, onChange, onDelete }: { node: WfNode; all: WfDefinition[]; fields: string[]; nodes: WfNode[]; onChange: (p: Partial<WfNode>) => void; onDelete: () => void }) {
  const roles = useApi<{ roles: Array<{ id: string; name: string }> }>("/iam/roles");
  const org = useApi<{ users: Array<{ id: string; name: string }> }>("/org");
  const a = node.assignee;
  const assigneeEditor = (spec: AssigneeSpec | undefined, set: (s: AssigneeSpec) => void, label: string) => (
    <div className="field"><label>{label}</label>
      <select className="select" value={spec?.kind ?? ""} onChange={(e) => set({ kind: e.target.value as AssigneeSpec["kind"], levels: 1 })}><option value="">无</option><option value="manager">发起人上级（汇报线）</option><option value="dept_head">单据部门负责人</option><option value="role">角色（按单据公司解析）</option><option value="user">指定人员</option><option value="field">单据字段中的人员</option><option value="initiator">发起人</option></select>
      {spec?.kind === "role" && <select className="select" value={spec.value ?? ""} onChange={(e) => set({ ...spec, value: e.target.value })}><option value="">选择角色</option>{roles.data?.roles.map((r) => <option key={r.id} value={r.id}>{r.name}</option>)}</select>}
      {spec?.kind === "user" && <select className="select" value={spec.value ?? ""} onChange={(e) => set({ ...spec, value: e.target.value })}><option value="">选择人员</option>{org.data?.users.map((u) => <option key={u.id} value={u.id}>{u.name}</option>)}</select>}
      {spec?.kind === "manager" && <select className="select" value={spec.levels ?? 1} onChange={(e) => set({ ...spec, levels: Number(e.target.value) })}><option value={1}>直属上级</option><option value={2}>上上级</option></select>}
      {spec?.kind === "field" && <select className="select" value={spec.value ?? ""} onChange={(e) => set({ ...spec, value: e.target.value })}><option value="">选择字段</option>{fields.map((f) => <option key={f}>{f}</option>)}</select>}
    </div>
  );
  return (
    <>
      <div className="prop-group"><h4>{NODE_META[node.type].label} · <span className="mono">{node.id}</span></h4><div className="field"><label>名称</label><input className="input" value={node.name} onChange={(e) => onChange({ name: e.target.value })} /></div></div>
      {node.type === "approval" && <div className="prop-group"><h4>审批人</h4>
        {assigneeEditor(a, (s) => onChange({ assignee: s }), "审批人来源")}
        <div className="field"><label>多人方式</label><select className="select" value={node.mode ?? "any"} onChange={(e) => onChange({ mode: e.target.value as "any" })}><option value="any">或签（任一人）</option><option value="all">会签（全部）</option><option value="sequential">依次审批</option></select></div>
        <span className="xs muted">发起人永远不会成为自己的审批人；被委托时任务转给受托人并记录“代谁审批”。</span>
      </div>}
      {node.type === "approval" && <div className="prop-group"><h4>时限与异常</h4>
        <div className="grid g2"><div className="field"><label>超时（小时）</label><input className="input" type="number" value={node.timeoutHours ?? ""} onChange={(e) => onChange({ timeoutHours: e.target.value ? Number(e.target.value) : undefined })} /></div><div className="field"><label>催办间隔（小时）</label><input className="input" type="number" value={node.remindHours ?? 24} onChange={(e) => onChange({ remindHours: Number(e.target.value) })} /></div></div>
        {assigneeEditor(node.escalateTo, (s) => onChange({ escalateTo: s }), "超时升级给")}
        <div className="field"><label>驳回后退回到</label><select className="select" value={node.rejectTo ?? ""} onChange={(e) => onChange({ rejectTo: e.target.value || undefined })}><option value="">结束流程（单据被驳回）</option>{nodes.filter((n) => n.type === "approval" && n.id !== node.id).map((n) => <option key={n.id} value={n.id}>{n.name}</option>)}</select></div>
      </div>}
      {node.type === "subprocess" && <div className="prop-group"><h4>子流程</h4><select className="select" value={node.subprocess ?? ""} onChange={(e) => onChange({ subprocess: e.target.value })}><option value="">选择已发布流程</option>{[...new Set(all.filter((d) => d.status === "published").map((d) => d.key))].map((k) => <option key={k} value={k}>{k}</option>)}</select><span className="xs muted">子流程结束后返回；子流程驳回则主流程驳回。禁止循环调用。</span></div>}
      {node.type === "ai" && <div className="prop-group"><h4>AI 评估</h4><textarea className="textarea" rows={4} value={node.goal ?? ""} onChange={(e) => onChange({ goal: e.target.value })} /><span className="xs muted">产出风险等级（ai.risk）与依据，写入流程历史；可被后续条件引用。AI 不会批准或驳回。</span></div>}
      {node.type === "notify" && <div className="prop-group"><h4>抄送</h4>{assigneeEditor(node.assignee, (s) => onChange({ assignee: s }), "抄送给")}</div>}
      {node.type === "end" && <div className="prop-group"><h4>结束结果</h4><select className="select" value={node.outcome ?? "approved"} onChange={(e) => onChange({ outcome: e.target.value as "approved" })}><option value="approved">通过</option><option value="rejected">不通过</option></select></div>}
      {node.type !== "start" && <div className="prop-group"><Button kind="danger" size="sm" icon={<Trash2 size={12} />} onClick={onDelete}>删除节点</Button></div>}
    </>
  );
}

/** Dry-run the routing for sample field values (no records are touched). */
function Simulator({ def, onClose }: { def: WfDefinition; onClose: () => void }) {
  const [sample, setSample] = useState('{ "total": 1200000, "amount": 600000, "max_discount": 18, "days": 4, "credit_hold": false }');
  const [risk, setRisk] = useState("low");
  let data: Record<string, unknown> = {};
  let parseError = "";
  try { data = JSON.parse(sample); } catch (e) { parseError = (e as Error).message; }
  const path: string[] = [];
  const visit = (id: string, depth: number) => {
    if (depth > 40) return;
    const n = def.nodes.find((x) => x.id === id);
    if (!n) return;
    path.push(`${NODE_META[n.type].label}：${n.name}`);
    const outs = def.edges.filter((e) => e.from === id);
    if (n.type === "condition") {
      const chosen = outs.find((e) => !e.isDefault && e.condition && test(e.condition, { ...data, ai: { risk } })) ?? outs.find((e) => e.isDefault);
      if (chosen) { path.push(`  ↳ ${chosen.isDefault ? "默认分支" : `满足 ${chosen.condition}`}`); visit(chosen.to, depth + 1); }
      else path.push("  ↳ 无匹配分支（流程会进入异常）");
    } else if (n.type === "parallel") { path.push(`  ↳ 并行 ${outs.length} 条`); outs.forEach((e) => visit(e.to, depth + 1)); }
    else if (n.type === "join") { if (!path.includes("__join" + id)) { path.push("__join" + id); outs.forEach((e) => visit(e.to, depth + 1)); } }
    else outs.forEach((e) => visit(e.to, depth + 1));
  };
  const start = def.nodes.find((n) => n.type === "start");
  if (start && !parseError) visit(start.id, 0);
  return (
    <Modal size="wide" title="路径模拟（不产生任何单据）" onClose={onClose}>
      <div className="grid g2">
        <div className="col gap-3"><div className="field"><label>示例单据数据（JSON）</label><textarea className="textarea mono" rows={8} value={sample} onChange={(e) => setSample(e.target.value)} />{parseError && <span className="err">{parseError}</span>}</div><div className="field"><label>假设 AI 风险</label><select className="select" value={risk} onChange={(e) => setRisk(e.target.value)}><option value="low">low</option><option value="medium">medium</option><option value="high">high</option></select></div></div>
        <div><h4>经过的节点</h4><ol className="small">{path.filter((p) => !p.startsWith("__join")).map((p, i) => <li key={i} style={{ whiteSpace: "pre" }}>{p}</li>)}</ol>{!path.length && <Empty title="无路径" />}</div>
      </div>
    </Modal>
  );
}

function Versions({ versions, defKey, onClose, onDone }: { versions: WfDefinition[]; defKey: string; onClose: () => void; onDone: () => void }) {
  const [target, setTarget] = useState<number | null>(null);
  const { run } = useAction();
  return (
    <Modal title={`版本：${defKey}`} onClose={onClose}>
      <table className="table compact"><thead><tr><th>版本</th><th>状态</th><th>发布时间</th><th>说明</th><th /></tr></thead><tbody>{versions.map((v) => <tr key={`${v.version}-${v.status}`}><td>{v.status === "draft" ? "草稿" : `v${v.version}`}</td><td><Tag tone={v.status === "published" ? "success" : v.status === "draft" ? "warning" : "muted"}>{{ published: "线上", draft: "草稿", deprecated: "历史" }[v.status]}</Tag></td><td className="small">{v.published_at ? fmtDate(v.published_at, true) : "—"}</td><td className="small">{v.changelog}</td><td>{v.status === "deprecated" && <Button size="sm" onClick={() => setTarget(v.version)}>回滚</Button>}</td></tr>)}</tbody></table>
      <p className="xs muted mt-2">回滚 = 以历史版本内容发布一个新版本；运行中的实例继续按其启动时的版本执行，可在“流程实例监控”中按节点映射迁移。</p>
      {target && <Confirm title={`回滚到 v${target}`} onClose={() => setTarget(null)} onConfirm={() => run(() => api.post(`/workflow/definitions/${defKey}/rollback`, { version: target }), { success: "已回滚并发布新版本" }).then(() => { onDone(); onClose(); })} />}
    </Modal>
  );
}
