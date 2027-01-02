// Knowledge-base engine (contract reference). Multiple knowledge bases with
// org-based ACLs, versioned documents, chunking with manual edits, an index
// job pipeline (parse → OCR → chunk → embed → index), hybrid retrieval
// (BM25 + vector, RRF fusion, rule rerank) restricted to documents the caller
// may read, citations, incremental re-index, synchronized deletion and QA
// evaluation. Vectors here are local hashed n-gram embeddings — a lexical
// stand-in, NOT a semantic model; production embeddings come from the model
// gateway (see contract /ai/embeddings).
import type { Effective } from "./access.ts";

export interface KbAcl { companies: string[]; depts: string[]; roles: string[]; users: string[]; tenant_wide: boolean }
export interface KnowledgeBase {
  id: string; tenant_id: string; name: string; description: string; owner_id: string; company_id: string; acl: KbAcl;
  embedding_model: string; chunking: { strategy: "paragraph" | "fixed" | "heading"; size: number; overlap: number };
  retrieval: { mode: "hybrid" | "keyword" | "vector"; top_k: number; rerank: boolean; min_score: number };
  created_at: string; updated_at: string; version: number; status: "active" | "archived";
}
export interface DocVersion { v: number; at: string; by: string; size: number; sha: string; note: string; chars: number }
export interface KbDocument {
  id: string; kb_id: string; tenant_id: string; title: string; source: "upload" | "connector" | "record"; connector: string | null;
  mime: string; size: number; version: number; versions: DocVersion[]; status: "queued" | "parsing" | "ocr" | "chunking" | "embedding" | "indexed" | "failed" | "deleted";
  error: string | null; needs_ocr: boolean; confidential_users: string[] | null; tags: string[]; text: string; updated_at: string; deleted_at: string | null; created_by: string;
}
export interface Chunk { id: string; kb_id: string; doc_id: string; doc_version: number; ordinal: number; text: string; heading: string | null; tokens: string[]; vector: number[]; edited_by: string | null }
export interface IndexJob {
  id: string; tenant_id: string; kb_id: string; doc_id: string; kind: "ingest" | "reindex" | "delete" | "reembed";
  state: "queued" | "running" | "succeeded" | "failed"; steps: Array<{ name: string; state: "pending" | "done" | "failed" | "skipped"; detail: string; ms: number }>;
  created_at: string; finished_at: string | null; attempts: number; error: string | null;
}
export interface EvalItem { question: string; expected_doc: string | null; keywords: string[] }
export interface EvalSet { id: string; kb_id: string; tenant_id: string; name: string; items: EvalItem[]; updated_at: string }
export interface EvalRun { id: string; set_id: string; kb_id: string; at: string; by: string; config: KnowledgeBase["retrieval"]; metrics: Record<string, number>; results: Array<{ question: string; hit: boolean; rank: number | null; coverage: number; top: string[] }> }
export interface KbStore { bases: KnowledgeBase[]; docs: KbDocument[]; chunks: Chunk[]; jobs: IndexJob[]; evalSets: EvalSet[]; evalRuns: EvalRun[] }

export const emptyKbStore = (): KbStore => ({ bases: [], docs: [], chunks: [], jobs: [], evalSets: [], evalRuns: [] });

const STOP = new Set(["的", "了", "是", "在", "和", "与", "及", "或", "等", "the", "a", "an", "of", "to", "and", "or", "is", "are", "怎么", "如何", "什么", "吗", "呢"]);

/** Chinese/English tokenizer: latin words + numbers, CJK unigrams and bigrams. */
export function tokenize(text: string): string[] {
  const out: string[] = [];
  const lower = text.toLowerCase().normalize("NFKC");
  for (const m of lower.matchAll(/[a-z][a-z0-9_-]+|\d+(?:\.\d+)?/g)) if (!STOP.has(m[0])) out.push(m[0]);
  for (const run of lower.match(/[一-龥]+/g) ?? []) {
    for (let i = 0; i < run.length; i++) {
      if (!STOP.has(run[i])) out.push(run[i]);
      if (i + 1 < run.length) out.push(run.slice(i, i + 2));
    }
  }
  return out;
}

const DIM = 128;
function h32(s: string, seed: number): number {
  let h = seed;
  for (let i = 0; i < s.length; i++) h = Math.imul(h ^ s.charCodeAt(i), 16777619);
  return h >>> 0;
}
/** Hashed n-gram embedding (lexical proxy). */
export function embed(text: string): number[] {
  const v = new Array<number>(DIM).fill(0);
  for (const t of tokenize(text)) {
    const h = h32(t, 2166136261);
    v[h % DIM] += (h32(t, 33) & 1 ? 1 : -1) * (t.length > 1 ? 1.5 : 1);
  }
  const norm = Math.sqrt(v.reduce((s, x) => s + x * x, 0)) || 1;
  return v.map((x) => Math.round((x / norm) * 1e4) / 1e4);
}
const cosine = (a: number[], b: number[]) => a.reduce((s, x, i) => s + x * (b[i] ?? 0), 0);

export function sha(text: string): string {
  return h32(text, 2166136261).toString(16).padStart(8, "0");
}

export function chunkText(text: string, cfg: KnowledgeBase["chunking"]): Array<{ text: string; heading: string | null }> {
  const out: Array<{ text: string; heading: string | null }> = [];
  let heading: string | null = null;
  const paragraphs = text.split(/\n\s*\n|\r\n\r\n/).map((p) => p.trim()).filter(Boolean);
  let buffer = "";
  const flush = () => { if (buffer.trim()) out.push({ text: buffer.trim(), heading }); buffer = ""; };
  for (const p of paragraphs) {
    const head = /^#{1,4}\s+(.+)$/.exec(p) ?? /^第[一二三四五六七八九十\d]+[章条节]\s*(.*)$/.exec(p);
    if (head && cfg.strategy !== "fixed") { flush(); heading = head[1] || p; if (cfg.strategy === "heading") continue; }
    if (cfg.strategy === "fixed") {
      for (let i = 0; i < p.length; i += cfg.size - cfg.overlap) out.push({ text: p.slice(i, i + cfg.size), heading });
      continue;
    }
    if ((buffer + p).length > cfg.size) flush();
    buffer = buffer ? `${buffer}\n${p}` : p;
    if (buffer.length > cfg.size * 1.5) {
      for (let i = 0; i < buffer.length; i += cfg.size - cfg.overlap) out.push({ text: buffer.slice(i, i + cfg.size), heading });
      buffer = "";
    }
  }
  flush();
  return out;
}

export function canReadKb(eff: Effective, kb: KnowledgeBase): boolean {
  if (kb.tenant_id !== eff.ctx.tenant_id || kb.status !== "active") return false;
  if (kb.owner_id === eff.ctx.user_id || kb.acl.tenant_wide) return true;
  if (kb.acl.users.includes(eff.ctx.user_id)) return true;
  if (kb.acl.companies.some((c) => eff.org.companyTree(c).includes(eff.ctx.company_id))) return true;
  if (kb.acl.depts.some((d) => eff.org.deptTree(d).includes(eff.ctx.dept_id))) return true;
  return kb.acl.roles.some((r) => eff.roles.some((x) => x.role.id === r));
}

export function canReadDoc(eff: Effective, kb: KnowledgeBase, doc: KbDocument): boolean {
  if (doc.deleted_at || doc.status !== "indexed") return false;
  if (!canReadKb(eff, kb)) return false;
  return !doc.confidential_users || doc.confidential_users.includes(eff.ctx.user_id) || kb.owner_id === eff.ctx.user_id;
}

/** Run the ingest pipeline for one document version (synchronous in the mock). */
export function ingest(store: KbStore, kb: KnowledgeBase, doc: KbDocument, job: IndexJob, now: () => string, id: (p: string) => string) {
  const t0 = Date.now();
  const step = (name: string, fn: () => string) => {
    const s = job.steps.find((x) => x.name === name)!;
    const start = Date.now();
    try { s.detail = fn(); s.state = "done"; } catch (e) { s.state = "failed"; s.detail = (e as Error).message; throw e; } finally { s.ms = Date.now() - start; }
  };
  job.state = "running";
  job.attempts += 1;
  try {
    doc.status = "parsing";
    step("解析", () => {
      if (!/^text\/|json|markdown|csv/.test(doc.mime)) throw new Error(`契约模拟环境只解析文本类文件（当前 ${doc.mime}）；PDF/DOCX/XLSX 由后端 Worker 解析`);
      return `${doc.text.length} 字符`;
    });
    step("OCR", () => (doc.needs_ocr ? (() => { throw new Error("图片/扫描件 OCR 需后端 OCR 服务（现有后端仅 Windows 节点 image.ocr）"); })() : "非扫描件，跳过"));
    doc.status = "chunking";
    const old = store.chunks.filter((c) => c.doc_id === doc.id);
    const edited = new Map(old.filter((c) => c.edited_by).map((c) => [c.ordinal, c]));
    let pieces: Array<{ text: string; heading: string | null }> = [];
    step("分块", () => { pieces = chunkText(doc.text, kb.chunking); return `${pieces.length} 块（${kb.chunking.strategy}，${kb.chunking.size}/${kb.chunking.overlap}）`; });
    doc.status = "embedding";
    let fresh: Chunk[] = [];
    step("向量化", () => {
      fresh = pieces.map((p, i) => {
        const keep = edited.get(i);
        const text = keep && keep.doc_version === doc.version ? keep.text : p.text;
        return { id: id("ck"), kb_id: kb.id, doc_id: doc.id, doc_version: doc.version, ordinal: i, text, heading: p.heading, tokens: tokenize(`${p.heading ?? ""} ${text}`), vector: embed(`${p.heading ?? ""} ${text}`), edited_by: keep && keep.doc_version === doc.version ? keep.edited_by : null };
      });
      return `${fresh.length} 个向量（${kb.embedding_model}）`;
    });
    step("写入索引", () => {
      // Incremental: replace only this document's chunks.
      store.chunks = store.chunks.filter((c) => c.doc_id !== doc.id).concat(fresh);
      return `替换 ${old.length} → ${fresh.length} 块`;
    });
    doc.status = "indexed";
    doc.error = null;
    job.state = "succeeded";
  } catch (error) {
    doc.status = "failed";
    doc.error = (error as Error).message;
    job.state = "failed";
    job.error = doc.error;
    for (const s of job.steps) if (s.state === "pending") s.state = "skipped";
  }
  job.finished_at = now();
  void t0;
}

export function newJob(kb: KnowledgeBase, doc: KbDocument, kind: IndexJob["kind"], now: string, id: string): IndexJob {
  const steps = kind === "delete" ? ["删除分块", "删除向量", "清理引用缓存"] : ["解析", "OCR", "分块", "向量化", "写入索引"];
  return { id, tenant_id: kb.tenant_id, kb_id: kb.id, doc_id: doc.id, kind, state: "queued", steps: steps.map((name) => ({ name, state: "pending", detail: "", ms: 0 })), created_at: now, finished_at: null, attempts: 0, error: null };
}

export function deleteDoc(store: KbStore, doc: KbDocument, job: IndexJob, now: string) {
  const removed = store.chunks.filter((c) => c.doc_id === doc.id).length;
  store.chunks = store.chunks.filter((c) => c.doc_id !== doc.id);
  doc.deleted_at = now;
  doc.status = "deleted";
  job.steps[0] = { name: "删除分块", state: "done", detail: `${removed} 块`, ms: 0 };
  job.steps[1] = { name: "删除向量", state: "done", detail: `${removed} 个`, ms: 0 };
  job.steps[2] = { name: "清理引用缓存", state: "done", detail: "已失效相关会话引用", ms: 0 };
  job.state = "succeeded";
  job.finished_at = now;
}

export interface Hit { chunk: Chunk; doc: KbDocument; kb: KnowledgeBase; bm25: number; vector: number; fused: number; rerank: number; score: number; coverage: number; rank_bm25: number | null; rank_vector: number | null }
export interface RetrievalTrace { query: string; tokens: string[]; mode: string; candidates: number; authorized_docs: number; filtered_out: number; stages: Array<{ name: string; items: Array<{ chunk: string; score: number }> }>; ms: number }

/** Hybrid retrieval restricted to documents the caller may read. */
export function retrieve(store: KbStore, eff: Effective, kbIds: string[], query: string, opts: Partial<KnowledgeBase["retrieval"]> = {}): { hits: Hit[]; trace: RetrievalTrace } {
  const t0 = Date.now();
  const bases = store.bases.filter((b) => kbIds.includes(b.id) && b.tenant_id === eff.ctx.tenant_id);
  const cfg: KnowledgeBase["retrieval"] = Object.assign({ mode: "hybrid", top_k: 5, rerank: true, min_score: 0.05 }, bases[0]?.retrieval, opts);
  const allowedDocs = new Map<string, { doc: KbDocument; kb: KnowledgeBase }>();
  let filtered = 0;
  for (const kb of bases) for (const doc of store.docs.filter((d) => d.kb_id === kb.id && !d.deleted_at && d.status === "indexed")) {
    if (canReadDoc(eff, kb, doc)) allowedDocs.set(doc.id, { doc, kb });
    else filtered++;
  }
  const pool = store.chunks.filter((c) => allowedDocs.has(c.doc_id) && c.doc_version === allowedDocs.get(c.doc_id)!.doc.version);
  const qTokens = tokenize(query);
  const qVec = embed(query);
  const N = pool.length || 1;
  const avg = pool.reduce((s, c) => s + c.tokens.length, 0) / N || 1;
  const df = new Map<string, number>();
  for (const c of pool) for (const t of new Set(c.tokens)) df.set(t, (df.get(t) ?? 0) + 1);
  const scored = pool.map((chunk) => {
    const tf = new Map<string, number>();
    for (const t of chunk.tokens) tf.set(t, (tf.get(t) ?? 0) + 1);
    let bm25 = 0;
    for (const t of new Set(qTokens)) {
      const f = tf.get(t) ?? 0;
      if (!f) continue;
      const idf = Math.log(1 + (N - (df.get(t) ?? 0) + 0.5) / ((df.get(t) ?? 0) + 0.5));
      bm25 += idf * ((f * 2.2) / (f + 1.2 * (0.25 + (0.75 * chunk.tokens.length) / avg)));
    }
    return { chunk, bm25, vector: cosine(qVec, chunk.vector) };
  });
  const byBm = [...scored].filter((s) => s.bm25 > 0).sort((a, b) => b.bm25 - a.bm25);
  const byVec = [...scored].sort((a, b) => b.vector - a.vector).slice(0, 50);
  const rank = (list: typeof scored, c: Chunk) => { const i = list.findIndex((s) => s.chunk.id === c.id); return i < 0 ? null : i + 1; };
  const candidates = new Map<string, (typeof scored)[number]>();
  if (cfg.mode !== "vector") byBm.slice(0, 50).forEach((s) => candidates.set(s.chunk.id, s));
  if (cfg.mode !== "keyword") byVec.forEach((s) => candidates.set(s.chunk.id, s));
  const qSet = new Set(qTokens.filter((t) => t.length > 1 || /[a-z0-9]/.test(t)));
  let hits: Hit[] = [...candidates.values()].map((s) => {
    const rb = rank(byBm, s.chunk);
    const rv = rank(byVec, s.chunk);
    const fused = (cfg.mode !== "vector" && rb ? 1 / (60 + rb) : 0) + (cfg.mode !== "keyword" && rv ? 1 / (60 + rv) : 0);
    const coverage = qSet.size ? [...qSet].filter((t) => s.chunk.tokens.includes(t)).length / qSet.size : 0;
    const headingBoost = s.chunk.heading && qTokens.some((t) => s.chunk.heading!.includes(t)) ? 0.1 : 0;
    const rerank = 0.6 * coverage + 0.3 * Math.min(1, fused * 30) + headingBoost;
    const { doc, kb } = allowedDocs.get(s.chunk.doc_id)!;
    return { chunk: s.chunk, doc, kb, bm25: round(s.bm25), vector: round(s.vector), fused: round(fused), rerank: round(rerank), score: round(cfg.rerank ? rerank : fused * 30), coverage: round(coverage), rank_bm25: rb, rank_vector: rv };
  });
  hits = hits.filter((h) => h.score >= cfg.min_score).sort((a, b) => b.score - a.score).slice(0, cfg.top_k);
  return {
    hits,
    trace: {
      query, tokens: qTokens, mode: cfg.mode, candidates: candidates.size, authorized_docs: allowedDocs.size, filtered_out: filtered,
      stages: [
        { name: "BM25 关键词", items: byBm.slice(0, 8).map((s) => ({ chunk: s.chunk.id, score: round(s.bm25) })) },
        { name: "向量（哈希嵌入）", items: byVec.slice(0, 8).map((s) => ({ chunk: s.chunk.id, score: round(s.vector) })) },
        { name: cfg.rerank ? "融合 + 规则重排" : "RRF 融合", items: hits.map((h) => ({ chunk: h.chunk.id, score: h.score })) },
      ],
      ms: Date.now() - t0,
    },
  };
}

const round = (n: number) => Math.round(n * 1000) / 1000;

/** Retrieval QA evaluation: hit@k, MRR and keyword coverage over an eval set. */
export function evaluateSet(store: KbStore, eff: Effective, set: EvalSet, kb: KnowledgeBase): Omit<EvalRun, "id" | "at" | "by"> {
  const results = set.items.map((item) => {
    const { hits } = retrieve(store, eff, [kb.id], item.question);
    const index = item.expected_doc ? hits.findIndex((h) => h.doc.id === item.expected_doc) : hits.length ? 0 : -1;
    const text = hits.map((h) => h.chunk.text).join(" ");
    const coverage = item.keywords.length ? item.keywords.filter((k) => text.includes(k)).length / item.keywords.length : 1;
    return { question: item.question, hit: index >= 0, rank: index >= 0 ? index + 1 : null, coverage: round(coverage), top: hits.slice(0, 3).map((h) => h.doc.title) };
  });
  const n = results.length || 1;
  return {
    set_id: set.id, kb_id: kb.id, config: kb.retrieval,
    metrics: {
      hit_at_k: round(results.filter((r) => r.hit).length / n),
      mrr: round(results.reduce((s, r) => s + (r.rank ? 1 / r.rank : 0), 0) / n),
      keyword_coverage: round(results.reduce((s, r) => s + r.coverage, 0) / n),
      questions: results.length,
    },
    results,
  };
}
