import { useEffect, useRef, useState } from "react";
import { BookOpen, Bug, Database, FileText, FileUp, Gauge as GaugeIcon, Library, Lock, Pencil, Plus, RefreshCw, Search, ShieldCheck, Trash2, Upload } from "lucide-react";
import { api, liveFetch } from "../../api/client.ts";
import { toast, useAction, useApi } from "../../api/hooks.ts";
import { Button, Confirm, Drawer, Empty, ErrorState, fmtDate, Load, Modal, Progress, SimTag, Skeleton, Switch, Tabs, Tag } from "../../ui/kit.tsx";
import { useRoute, useSession } from "../../app/session.tsx";
import type { KnowledgeBase } from "../../core/ai-kb.ts";
import { Bars } from "../../ui/charts.tsx";

type KbView = KnowledgeBase & { docs: number; chunks: number; failed: number; can_edit: boolean };
interface DocView { id: string; kb_id: string; title: string; source: string; connector: string | null; mime: string; size: number; version: number; status: string; error: string | null; needs_ocr: boolean; confidential_users: string[] | null; tags: string[]; updated_at: string; chars: number; chunks: number; versions: Array<{ v: number; at: string; by: string; note: string; chars: number; sha: string }> }
interface Job { id: string; kb_id: string; doc_id: string; doc_title?: string; kind: string; state: string; steps: Array<{ name: string; state: string; detail: string; ms: number }>; created_at: string; finished_at: string | null; attempts: number; error: string | null }

const STATUS: Record<string, [string, "success" | "danger" | "progress" | "muted" | "warning"]> = { indexed: ["已索引", "success"], failed: ["失败", "danger"], queued: ["排队", "progress"], parsing: ["解析中", "progress"], chunking: ["分块中", "progress"], embedding: ["向量化", "progress"], deleted: ["已删除", "muted"], ocr: ["OCR", "progress"] };

export function BasesPage() {
  const route = useRoute();
  const q = useApi<KbView[]>("/ai/kbs");
  const [sel, setSel] = useState<string | null>(route.query.kb ?? null);
  const [creating, setCreating] = useState(false);
  const kb = q.data?.find((k) => k.id === sel) ?? q.data?.[0];
  return (
    <div className="page" style={{ maxWidth: "none" }}>
      <div className="page-head"><div><h1>AI 知识库平台</h1><div className="sub">多知识库 · 组织级访问控制 · 文档版本 · 解析/OCR/分块/向量化 · 混合检索与引用 · 增量更新与同步删除</div></div><div className="row"><SimTag label="嵌入：本地哈希向量（非语义）" /><Button kind="primary" icon={<Plus size={14} />} onClick={() => setCreating(true)}>新建知识库</Button></div></div>
      <LivePanel />
      <Load q={q} empty={(d) => !d.length}>{(d) => (
        <div className="grid" style={{ gridTemplateColumns: "280px minmax(0,1fr)", alignItems: "start" }}>
          <div className="card"><div className="hd"><h3>我可访问的知识库</h3><span className="small muted">{d.length}</span></div><div className="col" style={{ padding: 6, gap: 2 }}>{d.map((k) => <button key={k.id} className="btn ghost" style={{ height: "auto", padding: 8, justifyContent: "flex-start", textAlign: "left", background: kb?.id === k.id ? "var(--primary-soft)" : undefined }} onClick={() => setSel(k.id)}><Library size={15} /><span className="col" style={{ gap: 1, minWidth: 0 }}><b className="small">{k.name}</b><span className="xs muted">{k.docs} 文档 · {k.chunks} 分块{k.failed ? ` · ${k.failed} 失败` : ""}</span></span>{!k.acl.tenant_wide && <Lock size={12} style={{ marginLeft: "auto" }} />}</button>)}</div><div className="ft small muted" style={{ justifyContent: "flex-start" }}>没有访问权限的知识库不会出现在列表、检索和引用中。</div></div>
          {kb && <KbDetail key={kb.id} kb={kb} onChanged={q.reload} focusDoc={route.query.doc} />}
        </div>
      )}</Load>
      {creating && <KbEditor onClose={() => setCreating(false)} onSaved={(id) => { setCreating(false); setSel(id); q.reload(); }} />}
    </div>
  );
}

function LivePanel() {
  const [live, setLive] = useState<boolean | null>(null);
  const [sources, setSources] = useState<Array<{ id: string; name: string; status: string }> | null>(null);
  const [query, setQuery] = useState("");
  const [hits, setHits] = useState<Array<{ text?: string; source_name?: string; score?: number }> | null>(null);
  useEffect(() => { void api.probeLive().then((ok) => { setLive(ok); if (ok) liveFetch<Array<{ id: string; name: string; status: string }>>("/knowledge/sources").then(setSources).catch(() => setSources([])); }); }, []);
  if (!live) return null;
  return (
    <div className="card" style={{ marginBottom: 16 }}>
      <div className="hd"><h3 className="row"><Database size={15} />现有后端知识资料（联机，已发布接口）</h3><Tag tone="live">GET /api/knowledge/sources</Tag></div>
      <div className="bd col gap-3">
        <span className="small muted">这些资料由现有 Worker 解析（PDF/DOCX/XLSX/CSV/MD/JSON），检索为英文词项/中文单字索引，不含向量。新知识库平台的接口契约见“交付与追溯 / 接口契约”。</span>
        <div className="chips">{sources?.map((s) => <span key={s.id} className="chip">{s.name} <span className="n">{s.status}</span></span>) ?? <Skeleton rows={1} />}</div>
        <form className="row" onSubmit={(e) => { e.preventDefault(); liveFetch<{ results?: Array<{ text?: string; source_name?: string; score?: number }> } | Array<{ text?: string }>>("/knowledge/search", { method: "POST", body: JSON.stringify({ query, limit: 5 }) }).then((r) => setHits(Array.isArray(r) ? r : r.results ?? [])).catch((err) => toast("error", err.message)); }}><input className="input" value={query} onChange={(e) => setQuery(e.target.value)} placeholder="在现有后端知识中检索" /><Button type="submit" disabled={!query}>检索</Button></form>
        {hits && <pre className="panel xs">{JSON.stringify(hits.slice(0, 5), null, 2)}</pre>}
      </div>
    </div>
  );
}

function KbDetail({ kb, onChanged, focusDoc }: { kb: KbView; onChanged: () => void; focusDoc?: string }) {
  const docs = useApi<DocView[]>(`/ai/kbs/${kb.id}/docs`);
  const [tab, setTab] = useState<"docs" | "settings" | "acl">("docs");
  const [openDoc, setOpenDoc] = useState<string | null>(focusDoc ?? null);
  const [uploading, setUploading] = useState(false);
  const [deleting, setDeleting] = useState<DocView | null>(null);
  const { run, busy } = useAction();
  const reload = () => { docs.reload(); onChanged(); };
  return (
    <div className="card">
      <div className="hd"><div><h3>{kb.name}</h3><div className="small muted">{kb.description}</div></div><div className="row">{kb.can_edit && <Button icon={<RefreshCw size={14} />} loading={busy} onClick={() => void run(() => api.post<{ added: number; updated: number; removed: number; source_rows: number }>(`/ai/kbs/${kb.id}/connectors/records`, { entity: "svc.kb" }), { success: (r) => `同步完成：新增 ${r.added}，更新 ${r.updated}，同步删除 ${r.removed}（来源 ${r.source_rows} 条已批准知识）` }).then(reload)}>同步“维修知识”记录</Button>}{kb.can_edit && <Button kind="primary" icon={<Upload size={14} />} onClick={() => setUploading(true)}>上传文档</Button>}</div></div>
      <Tabs value={tab} onChange={setTab} items={[{ id: "docs", label: "文档", count: kb.docs }, { id: "settings", label: "分块与检索设置" }, { id: "acl", label: "访问范围" }]} />
      {tab === "docs" && (docs.error ? <ErrorState error={docs.error} onRetry={docs.reload} /> : !docs.data ? <Skeleton /> : !docs.data.length ? <Empty title="还没有文档" /> : (
        <table className="table responsive"><thead><tr><th>文档</th><th>来源</th><th>版本</th><th>状态</th><th className="right">分块</th><th>更新</th><th /></tr></thead><tbody>{docs.data.map((d) => <tr key={d.id} className="clickable" onClick={() => setOpenDoc(d.id)}><td data-label="文档"><FileText size={13} /> <span className="link">{d.title}</span>{d.confidential_users && <Tag tone="danger" plain title="仅指定人员可检索">受限</Tag>}<div className="xs muted">{d.mime} · {(d.size / 1024).toFixed(1)}KB</div></td><td data-label="来源">{d.source === "connector" ? <Tag tone="info" plain>连接器</Tag> : <Tag tone="outline" plain>上传</Tag>}</td><td data-label="版本">v{d.version}</td><td data-label="状态"><Tag tone={STATUS[d.status]?.[1] ?? "muted"}>{STATUS[d.status]?.[0] ?? d.status}</Tag>{d.error && <div className="xs" style={{ color: "var(--danger)", maxWidth: 260 }}>{d.error}</div>}</td><td className="num">{d.chunks}</td><td className="small nowrap">{fmtDate(d.updated_at, true)}</td><td onClick={(e) => e.stopPropagation()}>{kb.can_edit && <Button size="sm" kind="ghost" aria-label="删除" icon={<Trash2 size={13} />} onClick={() => setDeleting(d)} />}</td></tr>)}</tbody></table>
      ))}
      {tab === "settings" && <KbSettings kb={kb} onSaved={reload} />}
      {tab === "acl" && <KbAclEditor kb={kb} onSaved={reload} />}
      {openDoc && <DocDrawer id={openDoc} canEdit={kb.can_edit} onClose={() => setOpenDoc(null)} onChanged={reload} />}
      {uploading && <UploadModal kb={kb} onClose={() => setUploading(false)} onDone={reload} />}
      {deleting && <Confirm title={`删除文档：${deleting.title}`} danger message="将同步删除该文档的全部分块与向量，并使引用失效；文档元数据保留在删除记录中以便审计。" onClose={() => setDeleting(null)} onConfirm={() => run(() => api.del(`/ai/docs/${deleting.id}`), { success: "已删除，分块与向量已同步清除" }).then(reload)} />}
    </div>
  );
}

function KbSettings({ kb, onSaved }: { kb: KbView; onSaved: () => void }) {
  const [c, setC] = useState(kb.chunking);
  const [r, setR] = useState(kb.retrieval);
  const { run, busy } = useAction();
  return (
    <div className="bd grid g2">
      <div className="col gap-3"><h4>分块</h4>
        <div className="field"><label>策略</label><select className="select" value={c.strategy} disabled={!kb.can_edit} onChange={(e) => setC({ ...c, strategy: e.target.value as "paragraph" })}><option value="heading">按标题</option><option value="paragraph">按段落</option><option value="fixed">固定长度</option></select></div>
        <div className="grid g2"><div className="field"><label>块大小（字符）</label><input className="input" type="number" value={c.size} disabled={!kb.can_edit} onChange={(e) => setC({ ...c, size: Number(e.target.value) })} /></div><div className="field"><label>重叠</label><input className="input" type="number" value={c.overlap} disabled={!kb.can_edit} onChange={(e) => setC({ ...c, overlap: Number(e.target.value) })} /></div></div>
        <span className="help xs">修改分块设置会对全部文档重新索引（保留人工编辑过且版本未变的分块）。</span>
      </div>
      <div className="col gap-3"><h4>检索</h4>
        <div className="field"><label>模式</label><select className="select" value={r.mode} disabled={!kb.can_edit} onChange={(e) => setR({ ...r, mode: e.target.value as "hybrid" })}><option value="hybrid">混合（BM25 + 向量，RRF 融合）</option><option value="keyword">仅关键词 BM25</option><option value="vector">仅向量</option></select></div>
        <div className="grid g2"><div className="field"><label>Top K</label><input className="input" type="number" value={r.top_k} disabled={!kb.can_edit} onChange={(e) => setR({ ...r, top_k: Number(e.target.value) })} /></div><div className="field"><label>最低分</label><input className="input" type="number" step="0.01" value={r.min_score} disabled={!kb.can_edit} onChange={(e) => setR({ ...r, min_score: Number(e.target.value) })} /></div></div>
        <label className="row small"><Switch on={r.rerank} onChange={(v) => setR({ ...r, rerank: v })} disabled={!kb.can_edit} label="重排" />规则重排（词覆盖 + 融合分 + 标题命中；非交叉编码器模型）</label>
        <div className="small muted">嵌入模型：{kb.embedding_model}</div>
      </div>
      {kb.can_edit && <div className="span-all row end"><Button kind="primary" loading={busy} onClick={() => void run(() => api.patch(`/ai/kbs/${kb.id}`, { chunking: c, retrieval: r }), { success: "已保存" }).then(onSaved)}>保存设置</Button></div>}
    </div>
  );
}

function KbAclEditor({ kb, onSaved }: { kb: KbView; onSaved: () => void }) {
  const org = useApi<{ companies: Array<{ id: string; short: string }>; departments: Array<{ id: string; name: string }>; users: Array<{ id: string; name: string }> }>("/org");
  const roles = useApi<{ roles: Array<{ id: string; name: string }> }>("/iam/roles");
  const [acl, setAcl] = useState(kb.acl);
  const { run, busy } = useAction();
  const t = (list: string[], v: string) => (list.includes(v) ? list.filter((x) => x !== v) : [...list, v]);
  return (
    <div className="bd col gap-3">
      <div className="callout info"><ShieldCheck size={16} /><div className="grow">检索与引用按“知识库访问范围 ∩ 文档受限名单”过滤，在服务端执行；AI 助手、全局搜索和检索 API 使用同一规则。变更会记录审计。</div></div>
      <label className="row"><Switch on={acl.tenant_wide} onChange={(v) => setAcl({ ...acl, tenant_wide: v })} disabled={!kb.can_edit} label="全集团可见" />全集团可见</label>
      {!acl.tenant_wide && <>
        <div className="field"><label>公司（含下属）</label><div className="chips">{org.data?.companies.map((c) => <button key={c.id} type="button" disabled={!kb.can_edit} className={`chip${acl.companies.includes(c.id) ? " on" : ""}`} onClick={() => setAcl({ ...acl, companies: t(acl.companies, c.id) })}>{c.short}</button>)}</div></div>
        <div className="field"><label>部门（含下级）</label><div className="chips">{org.data?.departments.map((d) => <button key={d.id} type="button" disabled={!kb.can_edit} className={`chip${acl.depts.includes(d.id) ? " on" : ""}`} onClick={() => setAcl({ ...acl, depts: t(acl.depts, d.id) })}>{d.name}</button>)}</div></div>
        <div className="field"><label>角色</label><div className="chips">{roles.data?.roles.map((r) => <button key={r.id} type="button" disabled={!kb.can_edit} className={`chip${acl.roles.includes(r.id) ? " on" : ""}`} onClick={() => setAcl({ ...acl, roles: t(acl.roles, r.id) })}>{r.name}</button>)}</div></div>
      </>}
      {kb.can_edit ? <div className="row end"><Button kind="primary" loading={busy} onClick={() => void run(() => api.patch(`/ai/kbs/${kb.id}`, { acl }), { success: "访问范围已更新" }).then(onSaved)}>保存访问范围</Button></div> : <span className="small muted">只有知识库负责人或知识管理员可以修改。</span>}
    </div>
  );
}

function DocDrawer({ id, canEdit, onClose, onChanged }: { id: string; canEdit: boolean; onClose: () => void; onChanged: () => void }) {
  const q = useApi<DocView & { text: string; chunks: Array<{ id: string; ordinal: number; text: string; heading: string | null; token_count: number; vector_preview: number[]; edited_by: string | null; doc_version: number }>; jobs: Job[] }>(`/ai/docs/${id}`);
  const [tab, setTab] = useState<"chunks" | "versions" | "jobs">("chunks");
  const [editing, setEditing] = useState<{ id: string; text: string } | null>(null);
  const [newVersion, setNewVersion] = useState<string | null>(null);
  const { run, busy } = useAction();
  const reload = () => { q.reload(); onChanged(); };
  return (
    <Drawer wide title={q.data?.title ?? "文档"} onClose={onClose} actions={canEdit && q.data ? <><Button size="sm" onClick={() => void run(() => api.post(`/ai/docs/${id}/reindex`), { success: "已重新索引" }).then(reload)}>重新索引</Button><Button size="sm" onClick={() => setNewVersion(q.data!.text)}>上传新版本</Button></> : undefined}>
      {q.error ? <ErrorState error={q.error} onRetry={q.reload} /> : !q.data ? <Skeleton /> : (
        <div>
          <div style={{ padding: "12px 16px" }} className="row wrap"><Tag tone={STATUS[q.data.status]?.[1] ?? "muted"}>{STATUS[q.data.status]?.[0]}</Tag><span className="small muted">v{q.data.version} · {q.data.chars} 字符 · {q.data.chunks.length} 分块</span>{q.data.error && <span className="small" style={{ color: "var(--danger)" }}>{q.data.error}</span>}</div>
          <Tabs value={tab} onChange={setTab} items={[{ id: "chunks", label: "分块预览与编辑", count: q.data.chunks.length }, { id: "versions", label: "版本", count: q.data.versions.length }, { id: "jobs", label: "索引任务", count: q.data.jobs.length }]} />
          <div style={{ padding: 16 }}>
            {tab === "chunks" && (q.data.chunks.length ? <div className="col gap-3">{q.data.chunks.map((c) => <div key={c.id} className="panel"><div className="row between"><span className="small"><b>#{c.ordinal + 1}</b> {c.heading && <span className="muted">· {c.heading}</span>}</span><span className="row xs muted">{c.token_count} 词元{c.edited_by && <Tag tone="warning" plain>人工编辑</Tag>}{canEdit && <Button size="sm" kind="ghost" icon={<Pencil size={12} />} onClick={() => setEditing({ id: c.id, text: c.text })}>编辑</Button>}</span></div><p className="small mt-2" style={{ whiteSpace: "pre-wrap" }}>{c.text}</p><div className="xs muted mono mt-2">向量前 8 维：[{c.vector_preview.join(", ")}]</div></div>)}</div> : <Empty title="没有分块">文档解析失败或尚未索引。</Empty>)}
            {tab === "versions" && <table className="table compact"><thead><tr><th>版本</th><th>时间</th><th>操作人</th><th>说明</th><th>字符</th><th>摘要</th></tr></thead><tbody>{q.data.versions.slice().reverse().map((v) => <tr key={v.v}><td>v{v.v}</td><td className="small">{fmtDate(v.at, true)}</td><td>{v.by}</td><td className="small">{v.note}</td><td>{v.chars}</td><td className="mono xs">{v.sha}</td></tr>)}</tbody></table>}
            {tab === "jobs" && <JobTable jobs={q.data.jobs} />}
          </div>
        </div>
      )}
      {editing && <Modal title="编辑分块" onClose={() => setEditing(null)} footer={<><Button onClick={() => setEditing(null)}>取消</Button><Button kind="primary" loading={busy} onClick={() => void run(() => api.patch(`/ai/chunks/${editing.id}`, { text: editing.text }), { success: "已保存并重新计算向量" }).then(() => { setEditing(null); reload(); })}>保存</Button></>}><textarea className="textarea" rows={10} value={editing.text} onChange={(e) => setEditing({ ...editing, text: e.target.value })} /><p className="xs muted mt-2">人工编辑的分块在文档版本不变时重建索引会保留；上传新版本后以新内容为准。</p></Modal>}
      {newVersion !== null && <Modal title="上传新版本（增量更新）" onClose={() => setNewVersion(null)} footer={<><Button onClick={() => setNewVersion(null)}>取消</Button><Button kind="primary" loading={busy} onClick={() => void run(() => api.post<{ unchanged?: boolean }>(`/ai/docs/${id}/versions`, { text: newVersion, note: "手工更新" }), { success: (r) => (r.unchanged ? "内容未变化，未生成新版本" : "已生成新版本并重新索引") }).then(() => { setNewVersion(null); reload(); })}>保存为新版本</Button></>}><textarea className="textarea" rows={14} value={newVersion} onChange={(e) => setNewVersion(e.target.value)} /></Modal>}
    </Drawer>
  );
}

function UploadModal({ kb, onClose, onDone }: { kb: KbView; onClose: () => void; onDone: () => void }) {
  const [files, setFiles] = useState<File[]>([]);
  const [results, setResults] = useState<Array<{ name: string; status: string; error?: string | null }>>([]);
  const [restricted, setRestricted] = useState(false);
  const { run, busy } = useAction();
  const input = useRef<HTMLInputElement>(null);
  const go = () => run(async () => {
    const out: typeof results = [];
    for (const f of files) {
      const textual = /^text\/|json|csv|markdown/.test(f.type) || /\.(txt|md|csv|json)$/i.test(f.name);
      try {
        const r = await api.post<{ doc: { status: string; error: string | null } }>(`/ai/kbs/${kb.id}/docs`, { title: f.name, text: textual ? await f.text() : "", mime: f.type || (f.name.endsWith(".md") ? "text/markdown" : "application/octet-stream"), size: f.size, needs_ocr: /^image\//.test(f.type), confidential_users: restricted ? [api.session.user_id] : null });
        out.push({ name: f.name, status: r.doc.status, error: r.doc.error });
      } catch (e) { out.push({ name: f.name, status: "rejected", error: (e as Error).message }); }
    }
    setResults(out);
    onDone();
  });
  return (
    <Modal size="wide" title={`上传到「${kb.name}」`} onClose={onClose} footer={<><Button onClick={onClose}>关闭</Button><Button kind="primary" disabled={!files.length} loading={busy} onClick={() => void go()}>上传并索引</Button></>}>
      <div className="col gap-3">
        <div className="callout sim"><FileUp size={16} /><div className="grow">契约模拟可解析 TXT/MD/CSV/JSON；PDF/DOCX/XLSX 与图片 OCR 由后端 Worker 处理（现有后端已支持 PDF/DOCX/XLSX 解析，OCR 仅 Windows 节点），在此会被标记为“需后端解析”。单文件 ≤20MB。</div></div>
        <div className="row"><input ref={input} type="file" multiple hidden onChange={(e) => setFiles([...(e.target.files ?? [])])} /><Button icon={<Upload size={14} />} onClick={() => input.current?.click()}>选择文件</Button><span className="small muted">{files.map((f) => f.name).join("、") || "未选择"}</span></div>
        <label className="check small"><input type="checkbox" checked={restricted} onChange={(e) => setRestricted(e.target.checked)} />受限文档：仅本人与知识库负责人可检索</label>
        {results.length > 0 && <table className="table compact"><tbody>{results.map((r) => <tr key={r.name}><td>{r.name}</td><td><Tag tone={r.status === "indexed" ? "success" : "danger"}>{STATUS[r.status]?.[0] ?? r.status}</Tag></td><td className="small">{r.error}</td></tr>)}</tbody></table>}
      </div>
    </Modal>
  );
}

function KbEditor({ onClose, onSaved }: { onClose: () => void; onSaved: (id: string) => void }) {
  const [name, setName] = useState("");
  const [description, setDescription] = useState("");
  const { run, busy } = useAction();
  return (
    <Modal title="新建知识库" onClose={onClose} footer={<><Button onClick={onClose}>取消</Button><Button kind="primary" loading={busy} disabled={!name} onClick={() => void run(() => api.post<KnowledgeBase>("/ai/kbs", { name, description }), { success: "已创建（默认仅本部门可见）" }).then((r) => r && onSaved(r.id))}>创建</Button></>}>
      <div className="col gap-3"><div className="field"><label>名称</label><input className="input" value={name} onChange={(e) => setName(e.target.value)} /></div><div className="field"><label>描述</label><textarea className="textarea" value={description} onChange={(e) => setDescription(e.target.value)} /></div><span className="small muted">创建后默认只对你所在部门可见，可在“访问范围”中调整。</span></div>
    </Modal>
  );
}

function JobTable({ jobs }: { jobs: Job[] }) {
  if (!jobs.length) return <Empty title="没有索引任务" />;
  return <table className="table compact responsive"><thead><tr><th>时间</th><th>文档</th><th>类型</th><th>步骤</th><th>状态</th><th>尝试</th></tr></thead><tbody>{jobs.map((j) => <tr key={j.id}><td className="small nowrap" data-label="时间">{fmtDate(j.created_at, true)}</td><td data-label="文档">{j.doc_title ?? j.doc_id}</td><td data-label="类型">{{ ingest: "入库", reindex: "重建", delete: "删除", reembed: "重嵌入" }[j.kind]}</td><td data-label="步骤"><div className="row wrap" style={{ gap: 4 }}>{j.steps.map((s) => <Tag key={s.name} tone={s.state === "done" ? "success" : s.state === "failed" ? "danger" : "muted"} plain title={s.detail}>{s.name}</Tag>)}</div>{j.error && <div className="xs" style={{ color: "var(--danger)" }}>{j.error}</div>}</td><td data-label="状态"><Tag tone={j.state === "succeeded" ? "success" : j.state === "failed" ? "danger" : "progress"}>{{ succeeded: "成功", failed: "失败", running: "运行中", queued: "排队" }[j.state]}</Tag></td><td data-label="尝试">{j.attempts}</td></tr>)}</tbody></table>;
}

export function JobsPage() {
  const q = useApi<Job[]>("/ai/jobs");
  return (
    <div className="page">
      <div className="page-head"><div><h1>索引任务监控</h1><div className="sub">解析 → OCR → 分块 → 向量化 → 写入索引；失败可重试；删除任务同步清理分块与向量</div></div><Button icon={<RefreshCw size={14} />} onClick={q.reload}>刷新</Button></div>
      <div className="grid g4" style={{ marginBottom: 16 }}>{(["succeeded", "failed", "running", "queued"] as const).map((s) => <div key={s} className="card stat"><div className="label">{{ succeeded: "成功", failed: "失败", running: "运行中", queued: "排队" }[s]}</div><div className="value">{q.data?.filter((j) => j.state === s).length ?? "—"}</div></div>)}</div>
      <div className="card"><Load q={q}>{(d) => <JobTable jobs={d} />}</Load></div>
    </div>
  );
}

interface DebugHit { chunk_id: string; doc_id: string; doc_title: string; kb: string; ordinal: number; heading: string | null; text: string; bm25: number; vector: number; fused: number; rerank: number; score: number; rank_bm25: number | null; rank_vector: number | null }

export function DebugPage() {
  const kbs = useApi<KbView[]>("/ai/kbs");
  const [ids, setIds] = useState<string[]>([]);
  const [query, setQuery] = useState("控制柜接地电阻要求是多少");
  const [mode, setMode] = useState("hybrid");
  const [rerank, setRerank] = useState(true);
  const [topK, setTopK] = useState(5);
  const [res, setRes] = useState<{ hits: DebugHit[]; trace: { tokens: string[]; candidates: number; authorized_docs: number; filtered_out: number; ms: number; stages: Array<{ name: string; items: Array<{ chunk: string; score: number }> }> }; denied_kbs: number } | null>(null);
  const { run, busy } = useAction();
  useEffect(() => { if (kbs.data && !ids.length) setIds(kbs.data.map((k) => k.id)); }, [kbs.data]); // eslint-disable-line react-hooks/exhaustive-deps
  const go = () => run(() => api.post<typeof res>("/ai/retrieve", { kb_ids: ids, query, options: { mode, rerank, top_k: topK } })).then((r) => r && setRes(r));
  return (
    <div className="page" style={{ maxWidth: "none" }}>
      <div className="page-head"><div><h1>检索调试</h1><div className="sub">查看每一阶段的候选与分数：分词 → BM25 → 向量 → RRF 融合 → 重排；验证权限过滤是否生效</div></div></div>
      <div className="card pad col gap-3">
        <div className="chips">{kbs.data?.map((k) => <button key={k.id} className={`chip${ids.includes(k.id) ? " on" : ""}`} onClick={() => setIds((x) => (x.includes(k.id) ? x.filter((y) => y !== k.id) : [...x, k.id]))}>{k.name}</button>)}</div>
        <form className="row wrap" onSubmit={(e) => { e.preventDefault(); void go(); }}>
          <input className="input grow" value={query} onChange={(e) => setQuery(e.target.value)} aria-label="查询" />
          <select className="select" style={{ width: 150 }} value={mode} onChange={(e) => setMode(e.target.value)}><option value="hybrid">混合</option><option value="keyword">关键词</option><option value="vector">向量</option></select>
          <label className="row small"><Switch on={rerank} onChange={setRerank} label="重排" />重排</label>
          <input className="input" type="number" style={{ width: 80 }} value={topK} onChange={(e) => setTopK(Number(e.target.value))} aria-label="Top K" />
          <Button kind="primary" type="submit" loading={busy} icon={<Search size={14} />}>检索</Button>
        </form>
      </div>
      {res && (
        <div className="grid mt-4" style={{ gridTemplateColumns: "minmax(0,2fr) minmax(0,1fr)" }}>
          <div className="card"><div className="hd"><h3>结果（{res.hits.length}）</h3><span className="small muted">{res.trace.ms}ms</span></div>
            {!res.hits.length ? <Empty title="无结果">可能没有相关内容，或相关文档不在你的访问范围内。</Empty> : <div className="col" style={{ padding: 12, gap: 10 }}>{res.hits.map((h, i) => <div key={h.chunk_id} className="panel"><div className="row between wrap"><span className="small"><b>#{i + 1}</b> {h.doc_title} <span className="muted">· {h.kb} · 分块 {h.ordinal + 1}{h.heading ? ` · ${h.heading}` : ""}</span></span><b className="small">得分 {h.score}</b></div><p className="small mt-2">{h.text.slice(0, 260)}</p><div className="row wrap xs muted mt-2" style={{ gap: 12 }}><span>BM25 {h.bm25}（第 {h.rank_bm25 ?? "—"}）</span><span>向量 {h.vector}（第 {h.rank_vector ?? "—"}）</span><span>RRF {h.fused}</span><span>重排 {h.rerank}</span></div></div>)}</div>}
          </div>
          <div className="col gap-4">
            <div className="card"><div className="hd"><h3>检索过程</h3></div><div className="bd col small" style={{ gap: 6 }}><div>分词：<span className="mono">{res.trace.tokens.join(" / ")}</span></div><div>授权文档：{res.trace.authorized_docs}；被权限过滤：<b style={{ color: res.trace.filtered_out ? "var(--warning)" : undefined }}>{res.trace.filtered_out}</b>；无权知识库：{res.denied_kbs}</div><div>候选分块：{res.trace.candidates}</div></div></div>
            {res.trace.stages.map((s) => <div key={s.name} className="card"><div className="hd"><h4>{s.name}</h4></div><div className="bd">{s.items.length ? <Bars horizontal title={s.name} data={s.items.slice(0, 6).map((x) => ({ label: x.chunk, value: x.score }))} format={(n) => n.toFixed(3)} /> : <span className="small muted">无</span>}</div></div>)}
          </div>
        </div>
      )}
    </div>
  );
}

export function EvalPage() {
  const q = useApi<{ sets: Array<{ id: string; kb_id: string; name: string; items: Array<{ question: string; expected_doc: string | null; keywords: string[] }> }>; runs: Array<{ id: string; set_id: string; at: string; metrics: Record<string, number>; results: Array<{ question: string; hit: boolean; rank: number | null; coverage: number; top: string[] }> }> }>("/ai/evals");
  const [open, setOpen] = useState<string | null>(null);
  const [editing, setEditing] = useState<string | null>(null);
  const [itemsText, setItemsText] = useState("");
  const { run, busy } = useAction();
  const latest = (setId: string) => q.data?.runs.find((r) => r.set_id === setId);
  return (
    <div className="page">
      <div className="page-head"><div><h1>问答质量评测</h1><div className="sub">用评测集度量检索命中率（Hit@K）、MRR 与关键信息覆盖率；每次调整分块/检索设置后回归</div></div></div>
      <Load q={q}>{(d) => (
        <div className="grid g-auto">
          {d.sets.map((s) => { const r = latest(s.id); return (
            <div key={s.id} className="card">
              <div className="hd"><h3>{s.name}</h3><span className="small muted">{s.items.length} 题</span></div>
              <div className="bd col gap-3">
                {r ? <div className="grid g3">{[["Hit@K", r.metrics.hit_at_k], ["MRR", r.metrics.mrr], ["覆盖率", r.metrics.keyword_coverage]].map(([k, v]) => <div key={String(k)}><div className="xs muted">{k}</div><b style={{ fontSize: 20 }}>{Math.round(Number(v) * 100)}%</b><Progress value={Number(v) * 100} tone={Number(v) >= 0.8 ? "success" : Number(v) >= 0.5 ? "warning" : "danger"} /></div>)}</div> : <span className="small muted">尚未运行</span>}
                {r && <span className="xs muted">最近运行 {fmtDate(r.at, true)}</span>}
              </div>
              <div className="ft"><Button size="sm" onClick={() => { setEditing(s.id); setItemsText(s.items.map((i) => `${i.question} | ${i.keywords.join(",")}`).join("\n")); }}>编辑题目</Button>{r && <Button size="sm" onClick={() => setOpen(r.id)}>明细</Button>}<Button size="sm" kind="primary" loading={busy} icon={<GaugeIcon size={13} />} onClick={() => void run(() => api.post(`/ai/evals/${s.id}/run`), { success: "评测完成" }).then(q.reload)}>运行评测</Button></div>
            </div>
          ); })}
        </div>
      )}</Load>
      {open && (() => { const r = q.data?.runs.find((x) => x.id === open); return r ? <Modal size="wide" title="评测明细" onClose={() => setOpen(null)}><table className="table compact"><thead><tr><th>问题</th><th>命中</th><th>排名</th><th>覆盖</th><th>Top 文档</th></tr></thead><tbody>{r.results.map((x) => <tr key={x.question}><td>{x.question}</td><td>{x.hit ? <Tag tone="success">是</Tag> : <Tag tone="danger">否</Tag>}</td><td>{x.rank ?? "—"}</td><td>{Math.round(x.coverage * 100)}%</td><td className="small">{x.top.join("、")}</td></tr>)}</tbody></table></Modal> : null; })()}
      {editing && <Modal title="编辑评测题目" onClose={() => setEditing(null)} footer={<><Button onClick={() => setEditing(null)}>取消</Button><Button kind="primary" onClick={() => void run(() => api.put(`/ai/evals/${editing}`, { items: itemsText.split("\n").filter(Boolean).map((l) => { const [question, kw = ""] = l.split("|"); return { question: question.trim(), expected_doc: q.data?.sets.find((s) => s.id === editing)?.items.find((i) => i.question === question.trim())?.expected_doc ?? null, keywords: kw.split(",").map((k) => k.trim()).filter(Boolean) }; }) }), { success: "已保存" }).then(() => { setEditing(null); q.reload(); })}>保存</Button></>}><p className="small muted">每行一题：问题 | 关键词1,关键词2</p><textarea className="textarea mono" rows={10} value={itemsText} onChange={(e) => setItemsText(e.target.value)} /></Modal>}
    </div>
  );
}

