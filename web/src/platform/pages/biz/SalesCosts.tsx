import { useState } from "react";
import { api } from "../../api/client.ts";
import { useAction, useApi } from "../../api/hooks.ts";
import { recordHref } from "../../app/session.tsx";
import { Button, Confirm, Drawer, Empty, ErrorState, fmtMoney, Modal, Pager, Skeleton, Tag } from "../../ui/kit.tsx";

export type CostSummary = {
  period: string; enabled: boolean; blocking: boolean; total: number; unvalued: number;
  delivered_cost: string; returned_cost: string; disposal_loss: string; net_cost: string | null;
  status: "disabled" | "unvalued" | "ready" | "balanced" | "stale" | "draft" | "pending_approval" | "approved" | "posted";
};
type CostPreview = {
  summary: CostSummary; version: number; preview: string; period_state: string;
  choices: { id: string; name: string; code: string; type: string }[];
  accounts: { cost?: string; loss?: string }; can_configure: boolean;
  voucher: { id: string; code: string; state: string } | null;
  items: { id: string; code: string; entity: string; date: string; amount: string | null; reason: string | null }[];
};
export const costLabels: Record<CostSummary["status"], string> = {
  disabled: "本期未启用", unvalued: "待核价", ready: "可制证", balanced: "无需制证", stale: "来源已变化",
  draft: "凭证草稿", pending_approval: "凭证审核中", approved: "待过账", posted: "已过账",
};

export function SalesCosts({ period, onClose, changed }: { period: string; onClose: () => void; changed: () => void }) {
  const path = "/finance/sales-costs/" + period;
  const [page, setPage] = useState({ offset: 0, limit: 20 });
  const q = useApi<CostPreview>(path, page);
  const reload = () => { q.reload(); changed(); };
  return <Drawer wide title={period + " 销售成本结转"} onClose={onClose}>
    <div className="subledger-body col gap-3">
      <div className="row wrap"><span className="grow small muted">按签收和实际退货归期，批次内按入库顺序追溯到已过账采购金额。退货使用原始成本。</span>
        <Button onClick={q.reload}>重新核对</Button></div>
      {q.error ? <ErrorState error={q.error} onRetry={q.reload} /> : q.loading || !q.data ? <Skeleton /> :
        <><Results path={path} data={q.data} reload={reload} />
          <Pager {...page} total={q.data.summary.total} onChange={(offset, limit) => setPage({ offset, limit })} /></>}
    </div>
  </Drawer>;
}

function Results({ path, data, reload }: { path: string; data: CostPreview; reload: () => void }) {
  const { summary: s, voucher, version, choices } = data;
  const [edit, setEdit] = useState(!version);
  const [enabled, setEnabled] = useState(s.enabled);
  const [cost, setCost] = useState(data.accounts.cost || "");
  const [loss, setLoss] = useState(data.accounts.loss || "");
  const [operation, setOperation] = useState<"reverse" | "prepare" | null>(null);
  const [trace, setTrace] = useState<CostPreview["items"][number] | null>(null);
  const { run, busy } = useAction();
  const open = data.period_state === "open";
  const save = async () => {
    const result = await run(() => api.put(path, { version, enabled, accounts: { cost, loss } }), { success: "本期成本规则已更新" });
    if (result) reload();
  };
  const submit = async (reason: string) => {
    const result = await run(() => api.post(path + "/" + operation, {
      preview: data.preview, confirmed: true, ...(operation === "reverse" ? { reason } : {}),
    }), { success: operation === "reverse" ? "已撤销本期成本结转" : "已生成成本凭证草稿" });
    if (result) reload();
  };
  return <>
    <section className="card pad col gap-3" aria-label="结转汇总">
      <div className="row wrap between"><h3>结转汇总</h3>
        <Tag tone={s.blocking ? "warning" : s.enabled ? "success" : "muted"}>{costLabels[s.status]}</Tag>
      </div>
      <div className="kv">{[
        ["签收成本", fmtMoney(s.delivered_cost)], ["退货成本", fmtMoney(s.returned_cost)],
        ["其中报废损失", fmtMoney(s.disposal_loss)], ["净销售成本", s.net_cost === null ? "待核价" : fmtMoney(s.net_cost)],
        ["来源单据", s.total], ["待核价", s.unvalued],
      ].map(([title, value]) => <div key={title}><div className="k">{title}</div><div className="v">{value}</div></div>)}</div>
      {!!s.unvalued && <p className="callout warn">分项仅统计有完整依据的单据。待核价单据不会按零成本结转。</p>}
      {s.status === "stale" && <p className="callout warn">原结转后有新变动。审核中的凭证须先撤回，再撤销原结转并重新制证。</p>}
      <div className="row wrap">
        {voucher && <a href={recordHref("fin.voucher", voucher.id)}>查看凭证 {voucher.code}</a>}
        {open && !voucher && data.can_configure && version > 0 && <Button size="sm" onClick={() => setEdit(!edit)}>{edit ? "收起规则" : "配置本期规则"}</Button>}
        {open && !edit && s.status === "ready" && <Button kind="primary" disabled={busy} onClick={() => setOperation("prepare")}>生成成本凭证</Button>}
        {open && voucher && voucher.state !== "pending_approval" &&
          <Button kind="danger" disabled={busy} onClick={() => setOperation("reverse")}>撤销结转</Button>}
      </div>
    </section>
    {edit && open && !voucher && data.can_configure && <section className="card pad col gap-3" aria-label="本期成本规则">
      <h3>本期成本规则</h3>
      <p className="small muted">启用后，月结将检查本期所有签收和退货。存货科目沿用原采购凭证。结转凭证仍需独立审核并过账。</p>
      <label className="check"><input type="checkbox" checked={enabled} onChange={e => setEnabled(e.target.checked)} />启用本期销售成本核对</label>
      <div className="form-grid">
        <div className="field"><label htmlFor="cost-account">销售成本科目</label>
          <select className="select" id="cost-account" value={cost} onChange={e => setCost(e.target.value)}>
            <option value="">请选择成本或费用科目</option>
            {choices.map(a => <option key={a.id} value={a.id}>{a.code} · {a.name}</option>)}
          </select></div>
        <div className="field"><label htmlFor="loss-account">退货报废科目</label>
          <select className="select" id="loss-account" value={loss} onChange={e => setLoss(e.target.value)}>
            <option value="">请选择独立费用科目</option>
            {choices.filter(a => a.type === "expense").map(a => <option key={a.id} value={a.id}>{a.code} · {a.name}</option>)}
          </select></div>
      </div>
      {cost && cost === loss && <span className="err">两个科目需要分别核算</span>}
      <div className="row"><Button kind="primary" loading={busy} disabled={!cost || !loss || cost === loss || (!version && !enabled)}
        onClick={() => void save().catch(() => {})}>保存本期规则</Button></div>
    </section>}
    {!data.items.length ? <Empty title="本期暂无签收或退货" /> : <div className="table-wrap">
      <table className="table compact responsive"><thead><tr><th>来源单据</th><th>业务日期</th><th>类型</th><th className="num">成本变动</th><th>依据</th></tr></thead>
        <tbody>{data.items.map(row => <tr key={row.id}>
          <td data-label="来源单据"><a href={recordHref(row.entity, row.id)}>{row.code}</a></td>
          <td data-label="业务日期">{row.date}</td>
          <td data-label="类型">{row.entity === "erp.delivery" ? "签收" : "退货"}</td>
          <td data-label="成本变动" className={row.amount === null ? "small" : "num"}>{row.amount === null ? row.reason : fmtMoney(row.amount)}</td>
          <td data-label="依据">{row.amount !== null && <Button size="sm" onClick={() => setTrace(row)}>查看来源</Button>}</td>
        </tr>)}</tbody>
      </table>
    </div>}
    {trace && <CostOrigins path={path} row={trace} preview={data.preview} onClose={() => setTrace(null)} />}
    {operation && <Confirm title={operation === "prepare" ? "生成成本凭证" : "撤销结转"}
      message={operation === "prepare" ? "请核对本期全部单据和成本。确认后生成凭证草稿，须另行审核、过账。"
        : "未过账凭证将作废。已过账凭证按原记账日期在本期生成反向凭证。原始凭证和实际操作时间保留。"}
      reason={operation === "reverse"} danger={operation === "reverse"} onClose={() => setOperation(null)} onConfirm={submit} />}
  </>;
}

type Source = { id: string; code: string };
type Allocation = {
  receipt: Source; lot: string; qty: string; kind: "sale" | "return" | "loss"; cost: string;
  documents: { invoice: Source; voucher: Source }[];
};

function CostOrigins({ path, row, preview, onClose }: {
  path: string; row: CostPreview["items"][number]; preview: string; onClose: () => void;
}) {
  const [page, setPage] = useState({ offset: 0, limit: 10 });
  const q = useApi<{ items: Allocation[]; total: number }>(
    path + "/sources/" + row.entity + "/" + row.id, { ...page, preview });
  return <Modal title={"成本来源 · " + row.code} size="wide" onClose={onClose}>
    {q.error ? <ErrorState error={q.error} onRetry={q.reload} /> : q.loading || !q.data ? <Skeleton /> :
      <div className="cost-sources">
        <div className="small muted">同一收货行有多张采购发票时，按已过账的不含税金额分摊，最后一份数量承担舍入尾差。</div>
        {q.data.items.map((source, i) => <section className="card pad" key={i}>
          <div className="row wrap between">
            <h3>批次 {source.lot}</h3>
            <Tag tone={source.kind === "loss" ? "warning" : "info"}>
              {{ sale: "签收", return: "退货", loss: "报废" }[source.kind]} {fmtMoney(source.cost)}
            </Tag>
          </div>
          <div className="row wrap mt-2"><span>分摊数量 {source.qty}</span>
            <a href={recordHref("erp.receipt", source.receipt.id)}>收货单 {source.receipt.code}</a></div>
          {source.documents.map(doc => <div className="row wrap origin-links" key={doc.invoice.id}>
            <a href={recordHref("fin.ap_invoice", doc.invoice.id)}>采购发票 {doc.invoice.code}</a>
            <a href={recordHref("fin.voucher", doc.voucher.id)}>采购凭证 {doc.voucher.code}</a>
          </div>)}
        </section>)}
        <Pager {...page} total={q.data.total} onChange={(offset, limit) => setPage({ offset, limit })} />
      </div>}
  </Modal>;
}



