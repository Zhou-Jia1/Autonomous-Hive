import { useState } from "react";
import { Download, Plus, RefreshCw } from "lucide-react";
import { api } from "../../api/client.ts";
import { useAction, useApi } from "../../api/hooks.ts";
import { recordHref, useSession } from "../../app/session.tsx";
import { ENTITIES, entityDef } from "../../core/registry.ts";
import { Button, Confirm, Empty, ErrorState, fmtDate, Modal, Pager, Skeleton, Tag } from "../../ui/kit.tsx";

const root = "/integrations/receivers";
type Receiver = {
  id: string; label: string; active: boolean; entity: string;
  created_at: string; disabled_at: string | null; key_fingerprint: string;
};
type Dispatch = {
  event_id?: string; resource_id?: string; source_version?: number; topic?: string;
  state: string; created_at: string; updated_at: string; attempts: number; due?: number;
  latest_receipt?: { receipt_id: string; result_state: string; created_at: string };
  application?: { result_id: string; outcome: "applied" | "rejected" | "superseded";
    effect: "metadata_index" | "partner_record"; observed_version: number; created_at: string };
};
const reviewLabels = {
  all: "全部事件", awaiting: "签收后待回传", rejected: "接收方拒绝处理", partner: "合作方已处理",
  indexed: "仅索引同步", superseded: "已由新版处理", in_flight: "投递中", attention: "投递受阻",
  cancelled: "已取消投递", restricted: "来源受限",
};
type Review = keyof typeof reviewLabels;
type Status = { receiver: Receiver; items: Dispatch[]; counts: Record<string, number>; offset: number;
  review: Review; review_counts: Record<Review, number>; matched: number };
const highlights = ["awaiting", "rejected", "partner", "indexed"] as const;
const descriptions: Record<Review, string> = {
  all: "签收表示对方保存了事件。索引只同步单据编号和版本，涉及付款或审批时仍需核对业务凭证。",
  awaiting: "对方已签收，尚未回传处理凭据。可下载签收凭据并按回执编号与接收方核对。",
  rejected: "对方已回传拒绝处理的签名。请按回执编号核对拒绝原因，更正来源单据后跟踪新版本。",
  partner: "对方已签名确认业务处理。可下载凭据，与接收方留存的处理单和原始文件一同核验。",
  indexed: "只确认接收端已更新单据索引，无法据此认定已付款、发货或审批。",
  superseded: "较新版本已有处理凭据。下载文件包含新旧两条签名记录，可对照版本核验。",
  in_flight: "正在等待接收方领取、签收或重试。请先查看领取到期时间和最近回执。",
  attention: "投递中止或权限受阻。核对接收端和当前任职后，可将仍可访问的事件重新排队。",
  cancelled: "接收方停用后，未完成的投递已取消。",
  restricted: "当前任职已无法查看这些来源单据，处理结果和下载入口已隐藏。",
};
const labels: Record<string, string> = {
  pending: "待领取", claimed: "待回执", confirmed: "已签收", retry: "等待重试",
  dead: "已中止", cancelled: "已取消", blocked: "权限受阻",
};
function dispatchTone(state: string) {
  if (state === "confirmed") return "success";
  if (["dead", "blocked"].includes(state)) return "danger";
  return state === "cancelled" ? "muted" : "info";
}

function Application({ row }: { row: Dispatch }) {
  if (row.state !== "confirmed" || !row.event_id) return <>—</>;
  const result = row.application;
  if (!result) return <Tag tone="warning">未回传处理结果</Tag>;
  const label = result.outcome === "rejected" ? "处理被拒绝" : result.outcome === "superseded"
    ? "已有更新版本" : result.effect === "metadata_index" ? "索引已更新" : "对方已处理";
  return <>
    <Tag tone={result.outcome === "rejected" ? "danger" : result.outcome === "applied" ? "success" : "info"}>{label}</Tag>
    <div className="xs muted">版本 {result.observed_version} · {fmtDate(result.created_at, true)}</div>
  </>;
}

function eventLabel(row: Dispatch, entity: string) {
  const def = entityDef(entity);
  const action = row.topic?.slice(entity.length + 1) ?? "";
  const verbs: Record<string, string> = { created: "新建", updated: "更新", deleted: "删除",
    imported: "导入", collected: "核销", bank_match: "匹配流水", bank_unmatch: "取消匹配", source_reversal: "来源冲销" };
  const label = verbs[action] ?? def.lifecycle?.transitions.find(s => s.action === action)?.label ?? "变更";
  return `${def.name} · ${label} · v${row.source_version}`;
}

export function ReceiverDelivery() {
  const { can } = useSession();
  const manage = can("ext.integration:update");
  const q = useApi<Receiver[]>(root);
  const [selected, select] = useState("");
  const [creating, setCreating] = useState(false);
  const receiver = q.data?.find(r => r.id === selected) ?? q.data?.[0];
  return <div className="page">
    <div className="page-head">
      <div><h1>外部交付回执</h1><div className="sub">只投递登记后、本部门可见的单据事件。接收方持久化并签名确认后，才显示为已签收。</div></div>
      <div className="row wrap">
        <Button onClick={q.reload} icon={<RefreshCw size={14} />}>刷新接收方</Button>
        {manage && <Button kind="primary" onClick={() => setCreating(true)} icon={<Plus size={14} />}>登记接收方</Button>}
      </div>
    </div>
    {q.error ? <ErrorState error={q.error} onRetry={q.reload} /> : !q.data ? <Skeleton /> :
      !receiver ? <div className="card pad"><Empty title="当前任职还没有接收方" /></div> :
      <>
        <div className="card pad">
          <div className="row wrap">
            <label htmlFor="receiver-select">接收方</label>
            <select className="select" id="receiver-select" style={{ maxWidth: "100%", width: 340 }} value={receiver.id} onChange={e => select(e.target.value)}>
              {q.data.map(row => <option key={row.id} value={row.id}>{row.label} · {entityDef(row.entity).name} · {row.id.slice(0, 8)}{row.active ? "" : "（已停用）"}</option>)}
            </select>
          </div>
        </div>
        <DeliveryLog key={receiver.id} receiver={receiver} manage={manage} refresh={q.reload} />
      </>}
    {creating && <Register onClose={() => setCreating(false)} onCreated={id => { select(id); setCreating(false); q.reload(); }} />}
  </div>;
}

function Register({ onClose, onCreated }: { onClose: () => void; onCreated: (id: string) => void }) {
  const { can } = useSession();
  const { run, busy } = useAction();
  const entities = ENTITIES.filter(d => can(d.key + ":read"));
  const [entity, setEntity] = useState(entities[0]?.key ?? "");
  const [label, setLabel] = useState("");
  const [publicKey, setKey] = useState("");
  const [error, setError] = useState("");
  const [command, setCommand] = useState(() => crypto.randomUUID());
  const save = async () => {
    try {
      const result = await run(() => api.post<Receiver>(root, { label: label.trim(), entity, public_key: publicKey.trim() },
        { idempotencyKey: command }), { success: "接收方已登记", silentError: true });
      if (result) onCreated(result.id);
    } catch (e) { setError((e as Error).message); }
  };
  return <Modal title="登记接收方" busy={busy} onClose={onClose} footer={<>
    <Button disabled={busy} onClick={onClose}>取消</Button>
    <Button kind="primary" loading={busy} disabled={!label.trim() || !entity || !publicKey.trim()} onClick={() => void save()}>保存接收方</Button>
  </>}>
    <div className="col gap-3" onChange={() => { setCommand(crypto.randomUUID()); setError(""); }}>
      <label className="field">接收方名称<input className="input" disabled={busy} maxLength={80} value={label} onChange={e => setLabel(e.target.value)} /></label>
      <label className="field">业务对象<select className="select" disabled={busy} value={entity} onChange={e => setEntity(e.target.value)}>
        {entities.map(d => <option key={d.key} value={d.key}>{d.name} · {d.key}</option>)}
      </select></label>
      <label className="field">接收方 Ed25519 公钥<input className="input" disabled={busy} autoComplete="off" value={publicKey} onChange={e => setKey(e.target.value)} /></label>
      <div className="small muted">只粘贴接收端生成的 Base64 公钥，私钥保存在接收端。投递内容仅含事件编号、单据引用、版本与组织标识，不含单据正文。签收表示接收端已登记事件，业务办理结果需另行核实。</div>
      {error && <div className="callout" role="alert">{error}</div>}
    </div>
  </Modal>;
}

function DeliveryLog({ receiver, manage, refresh }: { receiver: Receiver; manage: boolean; refresh: () => void }) {
  const [page, setPage] = useState({ offset: 0, limit: 20 });
  const [review, setReview] = useState<Review>("all");
  const changeView = (next: Review) => {
    setPage(p => ({ ...p, offset: 0 }));
    setReview(next);
  };
  const path = root + "/" + receiver.id;
  const q = useApi<Status>(path, { ...page, review }, [receiver.active]);
  const [action, setAction] = useState<{ event?: string } | null>(null);
  const { run } = useAction();
  const download = useAction();
  const evidence = async (id: string) => {
    try {
      const proof = await download.run(() => api.get(path + "/events/" + encodeURIComponent(id) + "/evidence"));
      if (!proof) return;
      const a = document.createElement("a");
      a.href = URL.createObjectURL(new Blob([JSON.stringify(proof, null, 2)], { type: "application/json" }));
      a.download = "交付凭据-" + id + ".json";
      a.click();
      setTimeout(() => URL.revokeObjectURL(a.href), 1000);
    } catch { /* useAction shows the authenticated error. */ }
  };
  const data = q.data;
  const active = receiver.active && data?.receiver.active;
  const total = Object.values(data?.counts ?? {}).reduce((a, b) => a + b, 0);
  return <section className="card mt-3" aria-label="交付记录">
    <div className="hd row wrap"><h3 className="grow">{receiver.label}</h3>
      <Button icon={<RefreshCw size={14} />} onClick={q.reload}>刷新回执</Button>
      {active && manage && <Button kind="danger" onClick={() => setAction({})}>停用接收方</Button>}
    </div>
    <div className="bd col gap-3">
      <div className="small" style={{ overflowWrap: "anywhere", minWidth: 0 }}>
        接收方 ID　<code>{receiver.id}</code><br />公钥指纹　<code>{receiver.key_fingerprint}</code>
        {receiver.disabled_at && <div>已于 {fmtDate(receiver.disabled_at, true)} 停用</div>}
      </div>
      {q.error ? <ErrorState error={q.error} onRetry={q.reload} /> : !data ? <Skeleton /> :
        !data.review_counts ? <Empty title="当前服务尚不支持交付核对">请检查前端与服务端版本是否一致。</Empty> :
        total === 0 ? <Empty title="暂无新事件" /> : <>
          <div className="row wrap"><span className="small muted">投递状态</span>{Object.entries(data.counts).map(([key, n]) => <Tag key={key} tone={dispatchTone(key)}>{labels[key] ?? key} {n}</Tag>)}</div>
          <div role="group" aria-label="处理结果概览"
            style={{ display: "grid", gridTemplateColumns: "repeat(auto-fit, minmax(min(100%, 138px), 1fr))", gap: 8 }}>
            {highlights.map(k => <Button key={k} kind={review === k ? "primary" : "default"}
              aria-pressed={review === k} onClick={() => changeView(review === k ? "all" : k)}>
              {reviewLabels[k]} <strong>{data.review_counts[k]}</strong>
            </Button>)}
          </div>
          <div className="row wrap">
            <label htmlFor="delivery-review">接收端处理</label>
            <select className="select" style={{ width: 215, maxWidth: "100%" }} id="delivery-review"
              value={review} onChange={ev => changeView(ev.target.value as Review)}>
              {(Object.keys(reviewLabels) as Review[]).map(k => <option key={k} value={k}>{reviewLabels[k]}（{data.review_counts[k]}）</option>)}
            </select>
            {review !== "all" && <Button size="sm" onClick={() => changeView("all")}>清除筛选</Button>}
          </div>
          <p className="small muted" role="status">{descriptions[review]}</p>
          {data.offset !== page.offset || data.review !== review ? <Skeleton /> :
            !data.items.length ? <Empty title={data.matched ? "本页已无记录" : "没有符合条件的事件"}
              action={data.matched ? <Button onClick={() => changeView(review)}>返回第一页</Button> : undefined} /> : <>
          <div className="table-wrap"><table className="table compact responsive"><thead><tr>
            <th>事件与单据</th><th>投递状态</th><th>次数</th><th>最近签名回执</th><th>接收端处理</th><th>更新时间</th><th>操作</th>
          </tr></thead><tbody>{data.items.map((row, i) => <tr key={row.event_id ?? i}>
            <td data-label="事件与单据">{row.resource_id ? <div style={{ minWidth: 0 }}>
              {row.topic?.endsWith(".deleted") ? eventLabel(row, receiver.entity) :
                <a title={row.topic} href={recordHref(receiver.entity, row.resource_id)}>{eventLabel(row, receiver.entity)}</a>}
              <div className="xs muted" style={{ overflowWrap: "anywhere" }}>{row.event_id}</div>
            </div> : "来源受限"}</td>
            <td data-label="投递状态"><div><Tag tone={dispatchTone(row.state)}>{labels[row.state] ?? row.state}</Tag>
              {row.due && <div className="xs muted">{row.state === "claimed" ? "领取到期" : "下次可领取"} {fmtDate(new Date(row.due * 1000).toISOString(), true)}</div>}
            </div></td>
            <td data-label="投递次数">{row.attempts}</td>
            <td data-label="最近签名回执">{row.latest_receipt ? <div style={{ minWidth: 0 }}>
              <code style={{ overflowWrap: "anywhere" }}>{row.latest_receipt.receipt_id}</code>
              <div className="xs muted">{labels[row.latest_receipt.result_state]} · {fmtDate(row.latest_receipt.created_at, true)}</div></div> : "—"}</td>
            <td data-label="接收端处理"><div><Application row={row} /></div></td>
            <td data-label="更新时间">{fmtDate(row.updated_at, true)}</td>
            <td data-label="操作">{row.event_id && row.state === "confirmed" &&
              <Button size="sm" disabled={download.busy} icon={<Download size={13} />} onClick={() => void evidence(row.event_id!)}>下载凭据</Button>}
              {manage && active && row.event_id && ["dead", "blocked"].includes(row.state) &&
              <Button size="sm" onClick={() => setAction({ event: row.event_id })}>重新投递</Button>}</td>
          </tr>)}</tbody></table></div>
          <Pager {...page} total={data.matched} onChange={(offset, limit) => setPage({ offset, limit })} />
          </>}
        </>}
    </div>
    {action && <Confirm title={action.event ? "重新投递这条事件" : "停用接收方"} danger={!action.event}
      message={action.event ? "将原事件放回待领取队列，接收方仍须按原事件编号去重。" : "停用后不再接受回执，待领取、待回执和等待重试的事件将取消。签收记录保留。"}
      onClose={() => setAction(null)} onConfirm={async () => {
        const suffix = action.event ? "/events/" + action.event + "/redrive" : "/disable";
        await run(() => api.post(path + suffix, {}), { success: action.event ? "已重新排队" : "接收方已停用" });
        q.reload(); refresh();
      }} />}
  </section>;
}

