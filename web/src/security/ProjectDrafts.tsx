import { useEffect, useState } from "react";
import { ChevronRight, FileText, Plus } from "lucide-react";
import { ApiRequestError } from "../zh/api";
import { request } from "./api";
import { Empty, Notice } from "./components";
import { stamp, type Row } from "./model";

type ProjectEntryHomeProps = {
  drafts: Row[] | null;
  error: string;
  retry: () => void;
  create: () => void;
  openDraft: (row: Row) => void;
};

export function ProjectEntryHome({ drafts, error, retry, create, openDraft }: ProjectEntryHomeProps) {
  const createButton = <button type="button" className="sc-primary" onClick={create}>
    <Plus size={16} aria-hidden="true"/>新建安全项目</button>;
  if (!error && drafts?.length === 0) {
    return <Empty title="还没有安全项目" action={createButton}>填写目标和要求，保存后可以在这里继续编辑。</Empty>;
  }
  return <section className="sc-entry-home" aria-labelledby="sc-draft-home-heading">
    <header><div><h2 id="sc-draft-home-heading">项目草稿</h2>
      {!error && drafts && <p>已保存 {drafts.length} 份草稿，可继续编辑或查看配置检查结果。</p>}</div>
      {createButton}
    </header>
    {error ? <div className="sc-entry-feedback"><Notice error>{error}</Notice>
      <button type="button" onClick={retry}>重新读取草稿</button></div>
      : drafts === null ? <p className="sc-entry-feedback" role="status">正在读取项目草稿…</p>
      : <ul>{drafts.map(row => {
        const name = row.name || "未命名草稿";
        return <li key={row.id}><button type="button" className="sc-entry-draft" onClick={() => openDraft(row)}
          aria-label={`打开草稿：${name}`}>
          <FileText size={19} aria-hidden="true"/>
          <span className="sc-entry-fields"><strong>{name}</strong>
            <small>最近更新 <time dateTime={row.updated_at}>{stamp(row.updated_at)}</time></small></span>
          <span className="sc-entry-action">打开草稿 <ChevronRight size={15} aria-hidden="true"/></span>
        </button></li>;
      })}</ul>}
  </section>;
}

export function draftName(name: string, description: string, targets: Row[], environment: string) {
  if (name.trim()) return name.trim();
  if (environment === "authorized_http" && targets[0]?.url) {
    try { return new URL(targets[0].url).hostname.slice(0, 120); } catch { /* Validated on submission. */ }
  }
  return (description.trim().split(/\r?\n/)[0] || (environment === "source" ? "源码审查" : "安全项目")).slice(0, 120);
}

export function DraftReceipt({ draft }: { draft: Row }) {
  const review = draft.input_review;
  const received = review?.mode === "offline" && review.network_requests === 0 && Array.isArray(review.targets)
    && ["completed", "empty"].includes(review.status);
  return <section aria-label="草稿保存回执" className="sc-panel" role="status">
    <header><h3>草稿已保存，尚未启动测试</h3></header>
    {received ? <><p>仅核对录入配置，未访问目标。网络请求 {review.network_requests} 次。</p>
      {review.targets.length ? <ul>{review.targets.map((target: Row, index: number) => <li key={index}>
        <strong>{target.host || "目标"}</strong>
        {Array.isArray(target.notes) && <ul>{target.notes.filter((note: unknown) => typeof note === "string").map((note: string, n: number) => <li key={n}>{note}</li>)}</ul>}
      </li>)}</ul> : <p>这份回执没有 HTTP 目标记录。</p>}
    </> : <p>服务端尚未返回这份草稿的配置检查明细。</p>}
  </section>;
}

export function DraftList({ openDraft, failure }: { openDraft: (draft: Row) => void; failure: (fault: unknown) => void }) {
  const [list, setList] = useState<Row[] | null>(null), [error, setError] = useState(""), [revision, setRevision] = useState(0);
  useEffect(() => {
    const controller = new AbortController();
    setError(""); setList(null);
    void request<{items: Row[]}>("/project-drafts", { signal: controller.signal }).then(response => {
      if (controller.signal.aborted) return;
      if (!Array.isArray(response.items)) throw new Error("草稿列表响应格式不正确。");
      setList(response.items);
    }).catch(fault => {
      if (controller.signal.aborted) return;
      if (fault instanceof ApiRequestError && [401,403].includes(fault.status)) failure(fault);
      else setError(fault instanceof Error ? fault.message : "读取草稿失败。");
    });
    return () => controller.abort();
  }, [revision, failure]);
  return <section aria-label="已保存的项目草稿">
    {error ? <><Notice error>{error}</Notice><button type="button" onClick={() => setRevision(r => r + 1)}>重试读取</button></>
      : !list ? <p role="status">正在读取草稿…</p>
      : !list.length ? <p>还没有已保存的草稿。</p>
      : <ul>{list.map(row => <li key={row.id}><button type="button" onClick={() => openDraft(row)}>
        {row.name || "未命名草稿"}</button> <small>{stamp(row.updated_at)}</small></li>)}</ul>}
  </section>;
}
