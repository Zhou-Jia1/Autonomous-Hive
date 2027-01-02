import { useState } from "react";
import { api } from "../../api/client.ts";
import { useAction, useApi } from "../../api/hooks.ts";
import { Button, ErrorState, Modal, Skeleton, Tag } from "../../ui/kit.tsx";

interface Rule {
  company_id: string;
  version: number;
  enabled: boolean;
  accounts: Record<string, string>;
  order_tax_rate: string;
  roles: Array<{ key: string; label: string; required: boolean; choices: Array<{ id: string; code: string; name: string }> }>;
}
export type PostingKind = "sales" | "purchase";
const help = {
  sales: {
    title: "销售记账规则",
    description: "确认应收或登记到账时，按以下科目生成凭证草稿。财务人员仍需审核、过账。停用后不能新增这两类记账业务，已生成的凭证不变。",
    rate: "独立订单含税价拆分税率（%）",
    context: "独立订单按生成应收草稿时的规则拆税，合同订单沿用原合同模板税率。",
    accounts: "存在未核销余额时须设置预收款科目，使用其他收款方式前须选定对应科目。",
  },
  purchase: {
    title: "采购记账规则",
    description: "确认应付时按发票分别记入存货、进项税和应付账款。复核银行支出后核销应付，两步都会生成待审核凭证。停用不改变历史凭证。",
    rate: "采购发票默认税率（%）",
    context: "采购订单使用未税单价，登记发票时请按实际票面核对税率和合计。",
    accounts: "付款仅登记线下交易。核对支出流水前，系统不会核销应付。",
  },
};

export function PostingRules({ kind, onClose }: { kind: PostingKind; onClose: () => void }) {
  const url = "/finance/" + kind + "-posting";
  const q = useApi<Rule>(url);
  if (q.data && !q.error && !q.loading) return <Editor key={kind + q.data.company_id} kind={kind} url={url} initial={q.data} onClose={onClose} reload={q.reload} />;
  return <Modal title={help[kind].title} onClose={onClose}>
    {q.error ? <ErrorState error={q.error} onRetry={q.reload} /> : <Skeleton rows={6} />}
  </Modal>;
}

function Editor({ initial, onClose, reload, kind, url }: { initial: Rule; onClose: () => void; reload: () => void; kind: PostingKind; url: string }) {
  const copy = help[kind];
  const { version, roles } = initial;
  const [rate, setRate] = useState(initial.order_tax_rate);
  const [enabled, setEnabled] = useState(initial.enabled);
  const [mapping, setMapping] = useState(initial.accounts);
  const [error, setError] = useState("");
  const { run, busy } = useAction();
  const save = async () => {
    const accounts = Object.fromEntries(Object.entries(mapping).filter(([, value]) => value));
    try {
      await run(() => api.put(url, { version, enabled, accounts, order_tax_rate: rate.trim() }),
        { success: copy.title + "已更新", silentError: true });
      onClose();
    } catch (e) { setError((e as Error).message); }
  };
  return <Modal title={copy.title} size="wide" busy={busy} onClose={onClose} footer={<>
    <Button disabled={busy} onClick={onClose}>取消</Button>
    <Button kind="primary" loading={busy} onClick={() => void save()}>保存规则</Button>
  </>}>
    <div className="col gap-3">
      <div className="row wrap">
        <Tag tone={initial.enabled ? "success" : "muted"}>{version ? "版本 " + version : "未配置"}</Tag>
        <label className="check"><input type="checkbox" checked={enabled} disabled={busy} onChange={e => setEnabled(e.target.checked)} />启用本公司记账规则</label>
      </div>
      <p className="small">{copy.description}</p>
      <div className="form-grid">
        <div className="field"><label htmlFor="order-tax-rate">{copy.rate}</label>
          <input id="order-tax-rate" type="text" inputMode="decimal" className="input" disabled={busy} value={rate} onChange={e => setRate(e.target.value)} />
          <span className="help">{copy.context}</span>
        </div>
        {roles.map(role => <div className="field" key={role.key}>
          <label htmlFor={"posting-" + role.key}>{role.label}{(role.required || (["output_tax", "input_tax"].includes(role.key) && Number(rate) > 0)) && <span className="req"> *</span>}</label>
          <select className="select" disabled={busy} id={"posting-" + role.key} value={mapping[role.key] || ""}
            onChange={e => setMapping({ ...mapping, [role.key]: e.target.value })}>
            <option value="">不使用</option>
            {role.choices.map(a => <option key={a.id} value={a.id}>{a.code} · {a.name}</option>)}
          </select>
        </div>)}
      </div>
      <div className="small muted">仅列出本公司启用的人民币末级科目。{copy.accounts}</div>
      {error && <div className="callout warn" role="alert"><span className="grow">{error}</span><Button size="sm" onClick={reload}>重新读取</Button></div>}
    </div>
  </Modal>;
}

