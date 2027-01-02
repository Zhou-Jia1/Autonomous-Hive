import { useRef, useState } from "react";
import { api } from "../../api/client.ts";
import { useAction } from "../../api/hooks.ts";
import { Button, Modal, Tag, fmtMoney } from "../../ui/kit.tsx";

type Preview = {
  preview: string; rows: number; new: number; skipped: number; saved: boolean;
  income: string; expense: string; currency: string; company_id: string;
};
const root = "/finance/bank-statements";
const template = "\ufeff流水号,日期,方向,金额,对方户名,摘要\r\n";

export function BankImport({ onClose, onDone }: { onClose: () => void; onDone: () => void }) {
  const [input, setInput] = useState<{ csv: string; key: string; data: Preview } | null>(null);
  const fileInput = useRef<HTMLInputElement>(null);
  const [filename, setFilename] = useState("");
  const [error, setError] = useState("");
  const { run, busy } = useAction();

  async function inspect(file?: File) {
    setInput(null);
    setError("");
    setFilename(file?.name ?? "");
    if (!file) return;
    try {
      await run(async () => {
        if (file.size > 4 * 1024 * 1024) throw new Error("请将流水拆分为每份不超过 4 MiB 后导入。");
        let csv: string;
        try { csv = new TextDecoder("utf-8", { fatal: true }).decode(await file.arrayBuffer()); }
        catch { throw new Error("文件读取失败，请检查文件并另存为 UTF-8 CSV。"); }
        const data = await api.post<Preview>(root + "/preview", { csv });
        setInput({ data, csv, key: api.newKey() });
      }, { silentError: true });
    } catch (err) { setError((err as Error).message); }
  }

  async function save() {
    if (!input || !input.data.new) return;
    setError("");
    try {
      const result = await run(() => api.post<Preview>(root + "/import",
        { csv: input.csv, preview: input.data.preview }, { idempotencyKey: input.key }),
        { success: r => `已导入 ${r.new} 条流水，跳过 ${r.skipped} 条相同记录`, silentError: true });
      if (result?.saved) { onDone(); onClose(); }
    } catch (err) {
      if ((err as { code?: string }).code === "PREVIEW_OUTDATED") setInput(null);
      setError((err as Error).message);
    }
  }

  return <Modal title="导入银行流水" busy={busy} onClose={onClose} footer={<>
    <Button disabled={busy} onClick={onClose}>取消</Button>
    <Button kind="primary" disabled={!input?.data.new || busy} onClick={() => void save()}>确认导入</Button>
  </>}>
    <div className="col gap-3">
      <p className="muted">导入本公司人民币流水。文件只用于内部对账，不会连接银行或发起付款。</p>
      <div className="row wrap">
        <a href={"data:text/csv;charset=utf-8," + encodeURIComponent(template)} download="银行流水模板.csv">下载空白模板</a>
        <span className="small muted">UTF-8 CSV · 日期格式 YYYY-MM-DD · 方向填收入或支出</span>
      </div>
      <div className="row wrap">
        <Button disabled={busy} onClick={() => fileInput.current?.click()}>{filename ? "重新选择文件" : "选择流水文件"}</Button>
        <span className="small muted" style={{ overflowWrap: "anywhere" }}>{filename || "尚未选择 CSV 文件"}</span>
      </div>
      <input ref={fileInput} type="file" hidden aria-label="选择流水文件" accept=".csv,text/csv"
        disabled={busy} onChange={e => { const f = e.currentTarget.files?.[0]; e.currentTarget.value = ""; void inspect(f); }} />
      <div aria-live="polite">
        {busy && <p>{input ? "正在导入整批流水…" : "正在核对文件和已有流水…"}</p>}
        {error && <div role="alert" className="banner danger">{error}</div>}
        {input && <div className="card pad col gap-2">
          <div className="row wrap"><b>导入预览</b><Tag tone={input.data.new ? "success" : "neutral"}>
            {input.data.new ? `新增 ${input.data.new} 条` : "文件内流水均已登记"}</Tag></div>
          <p>共 {input.data.rows} 条，跳过 {input.data.skipped} 条相同记录。</p>
          <div className="kv">
            <div><div className="k">新增收入</div><div className="v">{fmtMoney(input.data.income)}</div></div>
            <div><div className="k">新增支出</div><div className="v">{fmtMoney(input.data.expense)}</div></div>
          </div>
          <p className="small muted">只登记流水。导入后，从流水详情匹配已确认的收款单。</p>
        </div>}
      </div>
    </div>
  </Modal>;
}

