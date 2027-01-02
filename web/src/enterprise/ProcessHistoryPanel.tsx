import { useEffect, useRef, useState } from "react";
import { enterprise } from "./api";
import type { Member, ProcessInstance } from "./api";
import { ProcessSnapshot } from "./SupplierProcessSnapshot";

/** A historical response belongs to one current owner and one public process view. */
export function ProcessHistoryPanel({ owner, process, members, onOpenRecord }: { owner: string; process: ProcessInstance; members: Member[]; onOpenRecord?: (id: string) => void }) {
  const stamp = JSON.stringify([owner, process.id, process.version, !!process.restricted]);
  const current = useRef(stamp); current.current = stamp;
  const request = useRef<AbortController | null>(null);
  const [result, setResult] = useState<{ stamp: string; process: ProcessInstance } | null>(null);
  const [error, setError] = useState<{ stamp: string; text: string } | null>(null);
  useEffect(() => { request.current?.abort(); setResult(null); setError(null); return () => request.current?.abort(); }, [stamp]);
  async function load() {
    request.current?.abort(); if (process.restricted) return;
    const controller = new AbortController(); request.current = controller; const captured = stamp;
    setResult(null); setError(null);
    try {
      const value = await enterprise<ProcessInstance>(`/processes/${encodeURIComponent(process.id)}`, { signal: controller.signal });
      if (controller.signal.aborted || current.current !== captured) return;
      if (value.id !== process.id || value.version < process.version) throw new Error("流程已变化，请重新读取当前列表。");
      setResult({ stamp: captured, process: value });
    } catch (cause) { if (!controller.signal.aborted && current.current === captured) { setResult(null); setError({ stamp: captured, text: (cause as Error).message }); } }
  }
  return <details key={stamp} onToggle={event => { if (event.currentTarget.open) void load(); else { request.current?.abort(); setResult(null); } }}>
    <summary>流程记录与输入快照</summary>
    {process.restricted ? <ProcessSnapshot process={process} members={members}/> : error?.stamp === stamp ? <p className="ent-error" role="alert">{error.text}</p> : result?.stamp === stamp ? <ProcessSnapshot process={result.process} members={members} onOpenRecord={onOpenRecord}/> : <p className="ent-muted">正在读取流程记录…</p>}
  </details>;
}
