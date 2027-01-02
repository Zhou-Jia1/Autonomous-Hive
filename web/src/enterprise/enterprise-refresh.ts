import { enterprise, recordPage, request, RequestError } from "./api";
import type { BusinessRecord } from "./api";

/** List rows are snapshots. Opening a detail always reads the current approval and version. */
export async function readCurrentBusinessRecord(id: string, signal: AbortSignal) {
  const record = await enterprise<BusinessRecord>(`/records/${encodeURIComponent(id)}`, { signal });
  if (!record || record.id !== id || !Number.isInteger(record.version)) throw new Error("当前业务记录响应不完整，请重新核验。");
  return record;
}

/** A late detail read cannot downgrade the selected record or reopen another entity. */
export function currentRecordUpdate(current: BusinessRecord | null, next: BusinessRecord): BusinessRecord | null {
  return current?.id === next.id && next.version >= current.version ? next : current;
}

/** Process permission failures as soon as that GET finishes, before unrelated slow/error reads. */
export function createAccessReadGuard(isCurrent:()=>boolean,onDenied:(cause:RequestError)=>void,statuses:readonly number[]=[401,403]) {
  let denied=false;
  return {
    watch<T>(read:Promise<T>):Promise<T> {return read.catch(cause=>{if(!denied&&isCurrent()&&cause instanceof RequestError&&statuses.includes(cause.status)){denied=true;onDenied(cause);}throw cause;});},
  };
}

/** Invalidating access makes even an already queued old read unusable. Only snapshot GETs are aborted. */
export function createSnapshotReadScope() {
  let generation=0,controller:AbortController|null=null;
  return {
    begin() {
      controller?.abort();const current=++generation,requestController=new AbortController();controller=requestController;
      return {signal:requestController.signal,isCurrent:()=>current===generation&&!requestController.signal.aborted,abort:()=>requestController.abort()};
    },
    invalidate() {generation++;controller?.abort();controller=null;},
  };
}

/** Only background GET reads share this cancellation scope; domain commands keep their original result handling. */
export function readEnterpriseSnapshot(offset: number, objectKey: string, search: string, signal: AbortSignal, onSessionLost?:(cause:RequestError)=>void) {
  const access=createAccessReadGuard(()=>!signal.aborted,cause=>onSessionLost?.(cause),[401]);
  return Promise.allSettled([
    enterprise("/catalog", { signal }), enterprise("/schemas", { signal }),
    recordPage(offset, objectKey, search, 100, signal), enterprise("/processes", { signal }),
    enterprise("/process-definitions", { signal }), enterprise("/inbox", { signal }),
    enterprise("/organization", { signal }), request("/grants", { signal }),
    request("/providers", { signal }), enterprise("/overview", { signal }),
  ].map(read=>access.watch(read)));
}
