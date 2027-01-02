import { useCallback, useEffect, useRef, useState } from "react";
import type { FormEvent } from "react";
import { RefreshCw, WalletCards } from "lucide-react";
import { enterprise, RequestError } from "./api";
import type { BusinessRecord, User } from "./api";
import { decimalLabel } from "./procurement-model";
import { AcceptancePicker, RevenueRecordPicker } from "./RevenuePicker";
import {
  collectionAmount,
  entryRecordId,
  fullDomain,
  fullReadable,
  localDate,
  makeRevenueCommand,
  restoreRevenueCommand,
  revenueActions,
  revenueKinds,
  revenueSourceAllowed,
  revenueStorageKey,
} from "./revenue-model";
import type {
  BusinessMaterial,
  EntryType,
  RevenueAction,
  RevenueCommand,
  RevenueEntry,
  RevenueResult,
  RevenueSummary,
} from "./revenue-model";
import "./revenue.css";

const entryNames: Record<EntryType, string> = {
  acceptance: "交付验收",
  recognition: "应收确认",
  receipt: "人工来源收款凭据",
  match: "本地匹配",
};
const stateNames: Record<string, string> = {
  accepted: "验收有效",
  recognized: "确认有效",
  recorded_local: "本地登记",
  matched_local: "本地匹配",
  reversed: "已冲销",
  voided: "已作废",
};
const differenceNames: Record<string, string> = {
  customer: "付款主体不同",
  currency: "币种不同",
  overpayment: "超过可核对余额",
};
const metricNames: Array<[string, string]> = [
  ["contract_amount", "合同金额"],
  ["recognized_amount", "有效应收确认"],
  ["received_amount", "本地凭据金额"],
  ["matched_amount", "有效匹配金额"],
  ["unmatched_amount", "待核对凭据金额"],
  ["balance_amount", "未匹配应收余额"],
  ["difference_amount", "差异金额"],
];

export function RevenuePanel(props: {
  record: BusinessRecord;
  user: User;
  onRecordChanged: (record: BusinessRecord) => void;
}) {
  if (!revenueKinds.has(props.record.object_key)) return null;
  if (!fullReadable(props.record))
    return (
      <section className="ent-panel">
        <h2>合同履约与本地应收核对</h2>
        <p className="ent-note">
          读取完整业务数据后才能查看领域事实与金额；当前未授权合计为 —。
        </p>
      </section>
    );
  return <RevenueControls key={props.record.id} {...props} />;
}

function RevenueControls({
  record,
  user,
  onRecordChanged,
}: {
  record: BusinessRecord;
  user: User;
  onRecordChanged: (record: BusinessRecord) => void;
}) {
  const [current, setCurrent] = useState(record);
  const [summary, setSummary] = useState<RevenueSummary | null>(null);
  const [materials, setMaterials] = useState<BusinessMaterial[]>([]);
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [rejected, setRejected] = useState(false);
  const [pending, setPending] = useState<RevenueCommand | null>(() => {
    try {
      for (const action of revenueActions) {
        const item = restoreRevenueCommand(
          sessionStorage.getItem(revenueStorageKey(user, record.id, action)),
          record.id,
        );
        if (item) return item;
      }
    } catch {
      /* Storage may be unavailable; submission will fail closed. */
    }
    return null;
  });
  const busyRef = useRef(false);
  const mounted = useRef(true);
  const sequence = useRef(0);
  const changedRef = useRef(onRecordChanged);
  changedRef.current = onRecordChanged;
  const [contract, setContract] = useState<BusinessRecord | null>(null);
  const [obligation, setObligation] = useState<BusinessRecord | null>(null);
  const [project, setProject] = useState<BusinessRecord | null>(null);
  const [customer, setCustomer] = useState<BusinessRecord | null>(null);
  const [materialId, setMaterialId] = useState("");
  const [acceptedDate, setAcceptedDate] = useState(localDate);
  const [confirmedBy, setConfirmedBy] = useState("");
  const [acceptEvidence, setAcceptEvidence] = useState("");
  const [acceptance, setAcceptance] = useState<RevenueEntry | null>(null);
  const [recognizedDate, setRecognizedDate] = useState(localDate);
  const [recognizeEvidence, setRecognizeEvidence] = useState("");
  const [recognitionId, setRecognitionId] = useState("");
  const [sourceSystem, setSourceSystem] = useState("");
  const [sourceReference, setSourceReference] = useState("");
  const [amount, setAmount] = useState("");
  const [currency, setCurrency] = useState(
    typeof record.values.currency === "string" ? record.values.currency : "",
  );
  const [receivedDate, setReceivedDate] = useState(localDate);
  const [receiptEvidence, setReceiptEvidence] = useState("");
  const [replacesId, setReplacesId] = useState("");
  const [reverse, setReverse] = useState<{
    entry: RevenueEntry;
    type: EntryType;
  } | null>(null);
  const [reason, setReason] = useState("");
  useEffect(() => {
    mounted.current = true;
    return () => {
      mounted.current = false;
      sequence.current++;
    };
  }, []);
  const load = useCallback(async () => {
    const request = ++sequence.current;
    setLoading(true);
    try {
      const [next, nextRecord] = await Promise.all([
        enterprise<RevenueSummary>(
          `/revenue/summary?record_id=${encodeURIComponent(record.id)}`,
        ),
        enterprise<BusinessRecord>(`/records/${encodeURIComponent(record.id)}`),
      ]);
      let files: BusinessMaterial[] = [];
      if (nextRecord.object_key === "deliverable" && fullReadable(nextRecord))
        files = await enterprise<BusinessMaterial[]>(
          `/records/${encodeURIComponent(record.id)}/materials`,
        );
      if (request !== sequence.current) return;
      setSummary(next);
      setCurrent(nextRecord);
      setMaterials(files);
      if (nextRecord.version !== record.version) changedRef.current(nextRecord);
    } catch (cause) {
      if (request === sequence.current) {
        setSummary(null);
        setError((cause as Error).message);
      }
    } finally {
      if (request === sequence.current) setLoading(false);
    }
  }, [record.id, record.version]);
  useEffect(() => {
    void load();
    return () => {
      sequence.current++;
    };
  }, [load]);
  function save(command: RevenueCommand | null) {
    if (command)
      sessionStorage.setItem(
        revenueStorageKey(user, record.id, command.action),
        JSON.stringify(command),
      );
    else
      for (const action of revenueActions)
        sessionStorage.removeItem(revenueStorageKey(user, record.id, action));
    setPending(command);
  }
  async function checkPending() {
    if (busyRef.current || !pending) return;
    busyRef.current = true;
    setBusy(true);
    setError("");
    setNotice("");
    try {
      const query = new URLSearchParams({
        record_id: record.id,
        action: pending.action,
        idempotency_key: pending.body.idempotency_key,
      });
      const outcome = await enterprise<{ found: boolean; result_id?: string }>(
        `/revenue/command-status?${query}`,
      );
      if (outcome.found) {
        save(null);
        setRejected(false);
        setNotice(
          `已核对原命令确已保存${outcome.result_id ? `，事实编号 ${outcome.result_id}` : ""}；当前有效状态以最新汇总为准。`,
        );
        await load();
      } else
        setNotice(
          "尚未找到原命令。请继续保留原标识；可使用原完整请求核对并提交。",
        );
    } catch (cause) {
      setError(`原结果仍未知：${(cause as Error).message}。请保留原请求。`);
    } finally {
      busyRef.current = false;
      if (mounted.current) setBusy(false);
    }
  }
  async function execute(command: RevenueCommand) {
    if (busyRef.current) return;
    busyRef.current = true;
    setBusy(true);
    setError("");
    setNotice("");
    setRejected(false);
    try {
      save(command);
    } catch {
      setError("浏览器无法保存原始命令，本次尚未提交。请允许会话存储后重试。");
      busyRef.current = false;
      setBusy(false);
      return;
    }
    try {
      const result = await enterprise<RevenueResult>(command.path, {
        method: "POST",
        body: JSON.stringify(command.body),
      });
      if (!mounted.current) return;
      save(null);
      setCurrent(result.record);
      setSummary(result.summary);
      changedRef.current(result.record);
      setReverse(null);
      setReason("");
      setNotice(
        result.replayed
          ? "已使用原标识核对原请求；未重复登记账项。"
          : command.action === "collection"
            ? "人工来源凭据已登记。尚需显式匹配；本地登记不代表银行到账或财务入账。"
            : command.action === "reconcile"
              ? "本地匹配已登记，最新余额由服务端核对。"
              : command.action === "reverse"
                ? "冲销事实已追加，原账项仍保留。"
                : "本地业务事实已登记，关联业务版本与领域锁已更新。",
      );
      await load();
    } catch (cause) {
      if (!mounted.current) return;
      if (cause instanceof RequestError && [409, 422].includes(cause.status)) {
        try {
          const query = new URLSearchParams({
            record_id: record.id,
            action: command.action,
            idempotency_key: command.body.idempotency_key,
          });
          const outcome = await enterprise<{ found: boolean }>(
            `/revenue/command-status?${query}`,
          );
          setRejected(outcome.found === false);
        } catch {
          /* Current authorization or a changed dependency cannot prove the original command did not commit. */
        }
      }
      setError(
        `执行结果尚需核对：${(cause as Error).message}。已保留原操作、版本及标识；权限或会话失效也不能当作未发生。`,
      );
      await load();
    } finally {
      busyRef.current = false;
      if (mounted.current) setBusy(false);
    }
  }
  function submit(event: FormEvent, action: RevenueAction) {
    event.preventDefault();
    if (busyRef.current || pending || loading || !summary) return;
    try {
      if (!fullDomain(current))
        throw new Error("此操作需要完整业务读取及领域操作权限。");
      if (current.active_process_id || current.status !== "approved")
        throw new Error("请先结束审批流程并批准业务记录。");
      let values: Record<string, unknown> = {};
      if (action === "accept") {
        if (!contract || !obligation || !project || !customer || !materialId)
          throw new Error("请选择完整的正式业务关联与实际成果文件。");
        const bindings = { contract, obligation, project, customer };
        for (const source of Object.values(bindings)) {
          if (
            !revenueSourceAllowed(source) ||
            source.status !== "approved" ||
            source.active_process_id
          )
            throw new Error(
              "所有关联记录均须完整授权、已批准且没有活动流程；客户须有完整读取权限。",
            );
          if (
            source.scope !== current.scope ||
            (source.scope === "private" && source.owner_id !== current.owner_id)
          )
            throw new Error(
              "关联记录必须同可见范围；私有记录须属于同一所有者。",
            );
        }
        if (
          obligation.values.contract_id !== contract.id ||
          current.values.project_id !== project.id
        )
          throw new Error(
            "请核对正式关联：履约义务须属于所选合同，交付须属于所选项目。",
          );
        values = {
          material_id: materialId,
          accepted_date: acceptedDate,
          confirmed_by: confirmedBy.trim(),
          evidence: acceptEvidence.trim(),
        };
        for (const [key, source] of Object.entries(bindings)) {
          values[`${key}_id`] = source.id;
          values[`${key}_version`] = source.version;
        }
      } else if (action === "recognize") {
        if (!acceptance) throw new Error("请选择有效的本地交付验收。");
        values = {
          acceptance_id: acceptance.id,
          recognized_date: recognizedDate,
          evidence: recognizeEvidence.trim(),
        };
      } else if (action === "collection") {
        if (!recognitionId || !customer)
          throw new Error("请选择有效应收确认及正式付款主体记录。");
        values = {
          recognition_id: recognitionId,
          source_system: sourceSystem.trim(),
          source_reference: sourceReference.trim(),
          customer_id: customer.id,
          amount: collectionAmount(amount, currency.trim().toUpperCase()),
          currency: currency.trim().toUpperCase(),
          received_date: receivedDate,
          evidence: receiptEvidence.trim(),
          replaces_receipt_id: replacesId || null,
        };
      }
      void execute(makeRevenueCommand(current, action, values));
    } catch (cause) {
      setError((cause as Error).message);
    }
  }
  async function reconcile(entry: RevenueEntry) {
    if (busyRef.current || pending || !fullDomain(current) || loading) return;
    void execute(
      makeRevenueCommand(
        current,
        "reconcile",
        {},
        { type: "receipt", id: entry.id },
      ),
    );
  }
  function submitReverse(event: FormEvent) {
    event.preventDefault();
    if (busyRef.current || pending || !reverse || !reason.trim() || loading)
      return;
    void execute(
      makeRevenueCommand(
        current,
        "reverse",
        { reason: reason.trim() },
        { type: reverse.type, id: reverse.entry.id },
      ),
    );
  }
  const actionReason = !fullDomain(current)
    ? "领域操作需要完整读取及领域权限。"
    : current.active_process_id
      ? "流程仍在处理中，请等待流程结束。"
      : current.status !== "approved"
        ? "业务记录须先审批通过；批准状态本身不代表已验收、已确认或已收款。"
        : !summary
          ? "请先读取最新领域事实。"
          : "";
  const disabled = busy || loading || !!pending || !!actionReason;
  const recognition = summary?.recognitions.find(
    (item) => item.id === recognitionId,
  );
  const activeRecognitions =
    summary?.recognitions.filter((item) => item.active) || [];
  const voidReceipts = summary?.receipts.filter((item) => !item.active) || [];

  function ledger(type: EntryType, entries: RevenueEntry[]) {
    return (
      <div className="revenue-ledger">
        <h3>
          {entryNames[type]} <span>{entries.length}</span>
        </h3>
        {entries.length === 0 ? (
          <p className="ent-muted">当前可见范围暂无记录。</p>
        ) : (
          <ul>
            {entries.map((entry) => (
              <li key={entry.id}>
                <div className="revenue-entry-heading">
                  <strong>{stateNames[entry.status] || entry.status}</strong>
                  <span>
                    {entry.amount == null
                      ? ""
                      : `${decimalLabel(entry.amount)} ${entry.currency || ""}`}
                  </span>
                </div>
                <code>{entry.id}</code>
                <p className="ent-muted">
                  {type === "acceptance"
                    ? `交付 ${entry.deliverable_id || "—"} · ${entry.accepted_date || ""}`
                    : type === "receipt"
                      ? `${entry.source_system || ""} / ${entry.source_reference || ""} · ${entry.received_date || ""}`
                      : type === "recognition"
                        ? `应收 ${entry.receivable_id || "—"} · ${entry.recognized_date || ""}`
                        : `凭据 ${entry.receipt_id || "—"}`}
                </p>
                {entry.material_id && (
                  <p className="ent-muted">
                    固定材料：{entry.material_name || ""}
                    <code>{entry.material_id}</code>
                    {entry.material_sha256 && (
                      <code>SHA-256 {entry.material_sha256}</code>
                    )}
                  </p>
                )}
                {type === "receipt" && (
                  <p className="ent-muted">
                    付款主体：<code>{entry.payer_customer_id || "—"}</code>
                    应收客户：<code>{entry.customer_id || "—"}</code>
                  </p>
                )}
                {entry.confirmed_by && (
                  <p className="ent-muted">
                    人工确认来源：{entry.confirmed_by}
                  </p>
                )}
                {entry.evidence && (
                  <p className="revenue-evidence">依据：{entry.evidence}</p>
                )}
                {!!(entry.current_differences ?? entry.differences)?.length && (
                  <p className="ent-warning">
                    当前差异：
                    {(entry.current_differences ?? entry.differences)!
                      .map((item) => differenceNames[item] || item)
                      .join("、")}
                    ，不会自动匹配。
                  </p>
                )}
                {entry.active &&
                  entryRecordId(entry, type) === current.id &&
                  fullDomain(current) && (
                    <div className="revenue-entry-actions">
                      {type === "receipt" && (
                        <button
                          type="button"
                          className="ent-button"
                          disabled={
                            disabled ||
                            !!(entry.current_differences ?? entry.differences)
                              ?.length ||
                            summary?.matches.some(
                              (item) =>
                                item.active && item.receipt_id === entry.id,
                            )
                          }
                          onClick={() => void reconcile(entry)}
                        >
                          全额核对到本应收
                        </button>
                      )}
                      <button
                        type="button"
                        className="ent-button danger"
                        disabled={disabled}
                        onClick={() => {
                          setReverse({ entry, type });
                          setReason("");
                        }}
                      >
                        {type === "receipt" ? "作废凭据" : "冲销"}
                      </button>
                    </div>
                  )}
              </li>
            ))}
          </ul>
        )}
      </div>
    );
  }
  return (
    <section
      className="ent-panel revenue-panel"
      aria-label="合同履约与本地应收核对"
    >
      <div className="ent-panel-title">
        <div>
          <h2>
            <WalletCards size={18} />
            合同履约与本地应收核对
          </h2>
          <p className="ent-muted">
            人工来源与本地业务账项；不代表银行到账、资金划转或正式财务入账。
          </p>
        </div>
        <button
          type="button"
          className="ent-button"
          disabled={busy || loading}
          onClick={() => {
            setError("");
            void load();
          }}
        >
          <RefreshCw size={14} />
          {loading ? "正在核对" : "刷新核对"}
        </button>
      </div>
      {pending && (
        <div className="ent-warning" role="status">
          <strong>有一笔领域命令等待核对</strong>
          <p>
            原操作 {pending.action} · 原版本 {pending.body.version}
            。请先核对，不要生成新标识重复登记。
          </p>
          <code>{pending.body.idempotency_key}</code>
          <button
            type="button"
            className="ent-button"
            disabled={busy}
            onClick={() => void checkPending()}
          >
            核对原命令结果
          </button>
          <button
            type="button"
            className="ent-button"
            disabled={busy}
            onClick={() => void execute(pending)}
          >
            使用原请求核对并提交
          </button>
          {rejected && (
            <button
              type="button"
              className="ent-button"
              disabled={busy}
              onClick={() => {
                save(null);
                setRejected(false);
                setNotice(
                  "已清除被服务端拒绝的原请求，可核对最新状态后重新操作。",
                );
              }}
            >
              清除已拒绝的请求
            </button>
          )}
        </div>
      )}
      {error && (
        <p className="ent-error" role="alert">
          {error}
        </p>
      )}
      {notice && (
        <p className="revenue-success" role="status">
          {notice}
        </p>
      )}
      {!summary ? (
        <p className="ent-muted">
          {loading ? "正在读取领域事实…" : "领域状态尚未核对，请刷新。"}
        </p>
      ) : (
        <>
          <div className="revenue-metrics">
            {metricNames.map(([key, label]) => (
              <div key={key}>
                <span>
                  {label}
                  {summary.currency ? `（${summary.currency}）` : ""}
                </span>
                <strong>
                  {decimalLabel(
                    summary.totals_visibility === "restricted"
                      ? null
                      : summary.totals[key],
                  )}
                </strong>
              </div>
            ))}
          </div>
          {summary.totals_visibility === "restricted" && (
            <p className="ent-note">
              存在未获授权的关联数据。完整合计显示
              —，不表示金额为零；以下仅显示有权读取的事实。
            </p>
          )}
          {summary.totals_visibility === "full" &&
            !!Object.keys(summary.differences_by_currency || {}).length && (
              <p className="ent-note">
                按原币种保留的差异：
                {Object.entries(summary.differences_by_currency || {})
                  .map(([code, value]) => `${decimalLabel(value)} ${code}`)
                  .join("；")}
                。混合币种合计显示 —，不会自动换汇。
              </p>
            )}
          <p className="ent-note">
            {typeof summary.boundary === "string"
              ? summary.boundary
              : "仅用于人工来源本地核对，不作为银行到账或财务入账证明。"}
          </p>
          <div className="revenue-ledgers">
            {ledger("acceptance", summary.acceptances)}
            {ledger("recognition", summary.recognitions)}
            {ledger("receipt", summary.receipts)}
            {ledger("match", summary.matches)}
          </div>
          {!!summary.reversals.length && (
            <details className="revenue-history">
              <summary>查看冲销历史（{summary.reversals.length}）</summary>
              <ul>
                {summary.reversals.map((entry) => (
                  <li key={entry.id}>
                    <code>{entry.entry_id || entry.id}</code>
                    <p>{entry.reason || "—"}</p>
                  </li>
                ))}
              </ul>
            </details>
          )}
          <p className="ent-muted">
            冲销在对应交付或应收记录中操作：先冲销匹配，再作废凭据，再冲销应收确认，最后冲销验收。原事实始终保留。
          </p>
          {actionReason && <p className="ent-note">{actionReason}</p>}
          {current.object_key === "deliverable" && (
            <form onSubmit={(event) => submit(event, "accept")}>
              <h3>登记本地交付验收</h3>
              <p className="ent-muted">
                选择正式客户及已批准关联记录，固定审批前上传的实际文件。确认人和依据按人工来源保存。
              </p>
              <fieldset disabled={disabled}>
                <div className="revenue-form-grid">
                  <RevenueRecordPicker
                    objectKey="contract"
                    label="合同"
                    value={contract}
                    onChange={setContract}
                  />
                  <RevenueRecordPicker
                    objectKey="contract_obligation"
                    label="履约义务"
                    value={obligation}
                    onChange={setObligation}
                  />
                  <RevenueRecordPicker
                    objectKey="project"
                    label="项目"
                    value={project}
                    initialId={
                      typeof record.values.project_id === "string"
                        ? record.values.project_id
                        : undefined
                    }
                    onChange={setProject}
                  />
                  <RevenueRecordPicker
                    objectKey="customer"
                    label="正式客户"
                    value={customer}
                    onChange={setCustomer}
                  />
                </div>
                <label>
                  固定成果文件
                  <select
                    aria-label="固定成果文件"
                    value={materialId}
                    required
                    onChange={(event) => setMaterialId(event.target.value)}
                  >
                    <option value="">选择本交付实际上传的文件</option>
                    {materials.map((item) => (
                      <option key={item.id} value={item.id}>
                        {item.name} · SHA-256 {item.sha256.slice(0, 12)}…
                      </option>
                    ))}
                  </select>
                </label>
                <div className="revenue-form-grid">
                  <label>
                    验收日期
                    <input
                      aria-label="验收日期"
                      type="date"
                      required
                      value={acceptedDate}
                      onChange={(event) => setAcceptedDate(event.target.value)}
                    />
                  </label>
                  <label>
                    人工确认来源
                    <input
                      aria-label="人工确认来源"
                      required
                      maxLength={200}
                      value={confirmedBy}
                      onChange={(event) => setConfirmedBy(event.target.value)}
                      placeholder="确认人及角色/来源"
                    />
                  </label>
                </div>
                <label>
                  验收依据
                  <textarea
                    aria-label="验收依据"
                    required
                    maxLength={4000}
                    value={acceptEvidence}
                    onChange={(event) => setAcceptEvidence(event.target.value)}
                  />
                </label>
                <button className="ent-button primary" disabled={disabled}>
                  登记本地交付验收
                </button>
              </fieldset>
            </form>
          )}
          {current.object_key === "receivable" && (
            <>
              <form onSubmit={(event) => submit(event, "recognize")}>
                <h3>确认本地应收</h3>
                <p className="ent-muted">
                  金额、币种和到期日来自本应收批准版本；累计确认上限由服务端核对。
                </p>
                <fieldset disabled={disabled}>
                  <AcceptancePicker
                    value={acceptance}
                    onChange={setAcceptance}
                  />
                  <label>
                    应收确认日期
                    <input
                      aria-label="应收确认日期"
                      type="date"
                      required
                      value={recognizedDate}
                      onChange={(event) =>
                        setRecognizedDate(event.target.value)
                      }
                    />
                  </label>
                  <label>
                    应收确认依据
                    <textarea
                      aria-label="应收确认依据"
                      required
                      maxLength={4000}
                      value={recognizeEvidence}
                      onChange={(event) =>
                        setRecognizeEvidence(event.target.value)
                      }
                    />
                  </label>
                  <button className="ent-button primary" disabled={disabled}>
                    确认本地应收
                  </button>
                </fieldset>
              </form>
              <form onSubmit={(event) => submit(event, "collection")}>
                <h3>登记人工来源收款凭据</h3>
                <p className="ent-muted">
                  登记允许保留主体、币种或超额差异；凭据不会自动匹配应收。
                </p>
                <fieldset disabled={disabled}>
                  <label>
                    关联有效应收确认
                    <select
                      required
                      aria-label="关联有效应收确认"
                      value={recognitionId}
                      onChange={(event) => setRecognitionId(event.target.value)}
                    >
                      <option value="">请选择应收确认</option>
                      {activeRecognitions.map((entry) => (
                        <option key={entry.id} value={entry.id}>
                          {entry.id} · {decimalLabel(entry.amount)}{" "}
                          {entry.currency}
                        </option>
                      ))}
                    </select>
                  </label>
                  <RevenueRecordPicker
                    objectKey="customer"
                    label="付款主体"
                    value={customer}
                    initialId={recognition?.customer_id}
                    onChange={setCustomer}
                  />
                  <div className="revenue-form-grid">
                    <label>
                      来源系统
                      <input
                        required
                        aria-label="来源系统"
                        maxLength={100}
                        value={sourceSystem}
                        onChange={(event) =>
                          setSourceSystem(event.target.value)
                        }
                        placeholder="人工导入来源名称"
                      />
                    </label>
                    <label>
                      来源唯一编号
                      <input
                        required
                        aria-label="来源唯一编号"
                        maxLength={200}
                        value={sourceReference}
                        onChange={(event) =>
                          setSourceReference(event.target.value)
                        }
                      />
                    </label>
                    <label>
                      凭据金额
                      <input
                        required
                        aria-label="凭据金额"
                        inputMode="decimal"
                        value={amount}
                        onChange={(event) => setAmount(event.target.value)}
                        placeholder="如 400.00"
                      />
                    </label>
                    <label>
                      凭据币种
                      <input
                        required
                        aria-label="凭据币种"
                        maxLength={3}
                        value={currency}
                        onChange={(event) => setCurrency(event.target.value)}
                        placeholder="CNY"
                      />
                    </label>
                    <label>
                      来源收款日期
                      <input
                        required
                        aria-label="来源收款日期"
                        type="date"
                        value={receivedDate}
                        onChange={(event) =>
                          setReceivedDate(event.target.value)
                        }
                      />
                    </label>
                    <label>
                      显式更正原作废凭据
                      <select
                        aria-label="显式更正原作废凭据"
                        value={replacesId}
                        onChange={(event) => setReplacesId(event.target.value)}
                      >
                        <option value="">本次不是更正凭据</option>
                        {voidReceipts.map((entry) => (
                          <option key={entry.id} value={entry.id}>
                            {entry.source_system} / {entry.source_reference} ·{" "}
                            {entry.id}
                          </option>
                        ))}
                      </select>
                    </label>
                  </div>
                  <label>
                    凭据登记依据
                    <textarea
                      aria-label="凭据登记依据"
                      required
                      maxLength={4000}
                      value={receiptEvidence}
                      onChange={(event) =>
                        setReceiptEvidence(event.target.value)
                      }
                    />
                  </label>
                  <button className="ent-button primary" disabled={disabled}>
                    登记本地凭据
                  </button>
                </fieldset>
              </form>
            </>
          )}
          {reverse && (
            <form className="revenue-reverse" onSubmit={submitReverse}>
              <h3>
                {reverse.type === "receipt"
                  ? "作废人工来源凭据"
                  : `冲销${entryNames[reverse.type]}`}
              </h3>
              <p>
                <code>{reverse.entry.id}</code> · 当前业务版本 {current.version}
              </p>
              <fieldset disabled={disabled}>
                <label>
                  冲销原因
                  <textarea
                    required
                    aria-label="冲销原因"
                    maxLength={2000}
                    value={reason}
                    onChange={(event) => setReason(event.target.value)}
                  />
                </label>
                <button
                  className="ent-button danger"
                  disabled={disabled || !reason.trim()}
                >
                  确认追加冲销事实
                </button>
                <button
                  type="button"
                  className="ent-button"
                  onClick={() => setReverse(null)}
                >
                  取消
                </button>
              </fieldset>
            </form>
          )}
        </>
      )}
    </section>
  );
}
