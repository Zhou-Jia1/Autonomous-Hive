import { useCallback, useEffect, useRef, useState } from "react";
import type { FormEvent } from "react";
import { LockKeyhole, RefreshCw, Wallet } from "lucide-react";
import { enterprise, RequestError, statusLabel } from "./api";
import type { BusinessRecord, User } from "./api";
import {
  actionAvailability,
  commandFor,
  decimalLabel,
  procurementKinds,
  isReserved,
  normalizeSummary,
} from "./procurement-model";
import type {
  PendingCommand,
  ProcurementAction,
  ProcurementRecord,
  ProcurementSummary,
} from "./procurement-model";
import "./procurement.css";
import { permitted } from "./permission-model";
import { DomainCommandStatus, makeDomainCommand, useDomainCommand } from "./domain-command";
import { procurementResultValid } from "./procurement-model";

interface BudgetPage {
  items: BusinessRecord[];
  total: number;
}

async function budgetPage(
  offset: number,
  search: string,
  signal: AbortSignal,
): Promise<BudgetPage> {
  const query = new URLSearchParams({
    object_key: "budget_plan",
    status: "approved",
    offset: String(offset),
    limit: "30",
    search,
  });
  const response = await fetch(`/api/enterprise/records?${query}`, {
    credentials: "same-origin",
    signal,
  });
  const data = await response.json().catch(() => ({}));
  if (!response.ok)
    throw new RequestError(
      typeof data.detail === "string"
        ? data.detail
        : `读取预算失败（HTTP ${response.status}）`,
      response.status,
    );
  const items = Array.isArray(data) ? (data as BusinessRecord[]) : [];
  const total = Number(response.headers.get("X-Total-Count") ?? items.length);
  return { items, total: Number.isFinite(total) ? total : items.length };
}

function Metrics({ values }: { values: Array<[string, unknown]> }) {
  return (
    <div className="procurement-metrics">
      {values.map(([label, value]) => (
        <div key={label}>
          <span>{label}</span>
          <strong>{decimalLabel(value)}</strong>
        </div>
      ))}
    </div>
  );
}

export function ProcurementPanel({
  record,
  user,
  onRecordChanged,
  onAccessLost,
}: {
  record: BusinessRecord;
  user: User;
  onRecordChanged: (record: BusinessRecord) => void;
  onAccessLost?: () => void;
}) {
  if (!procurementKinds.has(record.object_key)) return null;
  if (record.access && (record.schema_snapshot || []).some((field) => !record.access!.readable_fields.includes(field.key)))
    return <section className="ent-panel"><p className="ent-note">当前权限不足以读取完整的采购领域数据。请由具备权限的业务人员接续处理。</p></section>;
  return (
    <ProcurementControls
      key={`${user.tenant_id}:${user.user_id}:${record.id}`}
      record={record}
      user={user}
      onRecordChanged={onRecordChanged}
      onAccessLost={onAccessLost}
    />
  );
}

function ProcurementControls({
  record,
  user,
  onRecordChanged,
  onAccessLost,
}: {
  record: BusinessRecord;
  user: User;
  onRecordChanged: (record: BusinessRecord) => void;
  onAccessLost?: () => void;
}) {
  const [current, setCurrent] = useState<ProcurementRecord>(record);
  const [summary, setSummary] = useState<ProcurementSummary | null>(null);
  const [purchase, setPurchase] = useState<ProcurementRecord | null>(null);
  const [budgetId, setBudgetId] = useState("");
  const [budgetQuery, setBudgetQuery] = useState("");
  const [budgetOffset, setBudgetOffset] = useState(0);
  const [budgets, setBudgets] = useState<BudgetPage>({ items: [], total: 0 });
  const [budgetLoading, setBudgetLoading] = useState(false);
  const [budgetRevision, setBudgetRevision] = useState(0);
  const [budgetError, setBudgetError] = useState("");
  const [reason, setReason] = useState("");
  const [loading, setLoading] = useState(true);
  const mountedRef = useRef(true);
  const sequence = useRef(0);
  const onChangeRef = useRef(onRecordChanged);
  onChangeRef.current = onRecordChanged;
  const canManage = permitted(current, "domain");
  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
    };
  }, []);

  const load = useCallback(async () => {
    const requestId = ++sequence.current;
    setLoading(true);
    setSummary(null); setPurchase(null);
    try {
      const [nextSummary, nextRecord] = await Promise.all([
        enterprise<ProcurementSummary>(
          `/procurement/summary?record_id=${encodeURIComponent(record.id)}`,
        ),
        enterprise<ProcurementRecord>(
          `/records/${encodeURIComponent(record.id)}`,
        ),
      ]);
      let nextPurchase: ProcurementRecord | null = null;
      if (nextSummary.kind === "receipt" && nextSummary.purchase_id)
        nextPurchase = await enterprise<ProcurementRecord>(
          `/records/${encodeURIComponent(nextSummary.purchase_id)}`,
        );
      if (!mountedRef.current || requestId !== sequence.current) return;
      setSummary(normalizeSummary(nextSummary));
      setCurrent(nextRecord);
      setPurchase(nextPurchase);
      if (nextRecord.version !== record.version)
        onChangeRef.current(nextRecord);
    } catch (cause) {
      if (requestId === sequence.current) {
        setSummary(null);
        setPurchase(null); setBudgets({ items: [], total: 0 }); setBudgetId("");
        setError((cause as Error).message);
        if (cause instanceof RequestError && [401, 403].includes(cause.status)) onAccessLost?.();
      }
      throw cause;
    } finally {
      if (requestId === sequence.current) setLoading(false);
    }
  }, [record.id, record.version]);

  const command = useDomainCommand(user, "procurement", record.id, "/procurement", load, undefined, undefined, procurementResultValid);
  const { busy, pending, setError } = command;

  useEffect(() => {
    void load().catch((cause) => { if (mountedRef.current) setError(cause.message); });
    return () => {
      sequence.current++;
    };
  }, [load]);

  useEffect(() => {
    if (record.object_key !== "purchase_request") return;
    const abort = new AbortController();
    setBudgetLoading(true);
    const timer = setTimeout(() => {
      budgetPage(budgetOffset, budgetQuery.trim(), abort.signal)
        .then((data) => {
          if (!abort.signal.aborted) {
            setBudgets(data);
            setBudgetError("");
          }
        })
        .catch((cause) => {
          if (!abort.signal.aborted) {
            setBudgets({ items: [], total: 0 }); setBudgetId("");
            setBudgetError((cause as Error).message);
          }
        })
        .finally(() => {
          if (!abort.signal.aborted) setBudgetLoading(false);
        });
    }, 250);
    return () => {
      clearTimeout(timer);
      abort.abort();
    };
  }, [record.object_key, budgetOffset, budgetQuery, budgetRevision]);

  function execute(item: PendingCommand) {
    return command.execute(makeDomainCommand("/procurement", record.id, item.action, item.path, item.body, item.body.idempotency_key));
  }
  function submit(event: FormEvent, action: ProcurementAction) {
    event.preventDefault();
    if (busy || pending) return;
    const unavailable = actionAvailability(current, summary, action, canManage);
    if (unavailable) {
      setError(unavailable);
      return;
    }
    if (action === "post" && purchase?.status !== "approved") {
      setError("关联采购申请须先审批通过。");
      return;
    }
    if (action === "post" && purchase && !permitted(purchase, "domain")) {
      setError("需要关联采购申请的领域办理权限。");
      return;
    }
    try {
      void execute(commandFor(current, action, { budgetId, reason }));
    } catch (cause) {
      setError((cause as Error).message);
    }
  }

  const currency =
    summary?.currency ||
    (typeof current.values.currency === "string"
      ? current.values.currency
      : "");
  const reservation = summary?.reservation;
  const validBudgets = budgets.items.filter(
    (item) => item.status === "approved" && item.values.currency === currency,
  );
  const reserveReason = actionAvailability(
    current,
    summary,
    "reserve",
    canManage,
  );
  const releaseReason = actionAvailability(
    current,
    summary,
    "release",
    canManage,
  );
  const postReason =
    actionAvailability(current, summary, "post", canManage) ||
    (purchase?.status !== "approved"
      ? "关联采购申请须先审批通过。"
      : purchase && !permitted(purchase, "domain")
        ? "需要关联采购申请的领域办理权限。"
        : null);

  return (
    <section
      className="ent-panel procurement-panel"
      aria-label="采购预算与验收"
    >
      <div className="ent-panel-title">
        <div>
          <h2>
            <Wallet size={18} />
            {current.object_key === "budget_plan"
              ? "预算额度与占用"
              : current.object_key === "purchase_request"
                ? "采购预算与履约"
                : "验收登记"}
          </h2>
          <p className="ent-muted">
            额度和累计数量由业务服务核算；本页不会提交付款或生成外部订单。
          </p>
        </div>
        <button
          type="button"
          className="ent-button"
          disabled={busy || loading}
          onClick={() => {
            setError("");
            setBudgetRevision((value) => value + 1);
            void load().catch((cause) => setError(cause.message));
          }}
        >
          <RefreshCw size={14} />
          {loading ? "正在核对" : "刷新核对"}
        </button>
      </div>
      <DomainCommandStatus command={command}/>
      {!summary ? (
        <p className="ent-muted">
          {loading
            ? "正在读取最新业务状态…"
            : "暂时无法核对业务状态，请保留输入并刷新。"}
        </p>
      ) : (
        <>
          {summary.allocation_managed && <p className="ent-note">{summary.receipt_route_reason || "此需求已纳入采购分配，请从执行批次统一办理。"} 原预算和历史验收仍在此核对；本页不再新建单份履约操作。</p>}
          {summary.kind === "budget" && (
            <>
              <p className="ent-muted">
                币种：{currency || "未填写"} · 预算状态：
                {statusLabel(current.status)}
              </p>
              <Metrics
                values={[
                  ["批准预算", summary.planned_amount],
                  [
                    summary.balance_visibility === "visible_reservations"
                      ? "您可见的占用"
                      : "当前占用",
                    summary.balance_visibility === "visible_reservations"
                      ? summary.visible_reserved_amount
                      : summary.reserved_amount,
                  ],
                  ["可用额度", summary.available_amount],
                ]}
              />
              {summary.balance_visibility === "visible_reservations" && (
                <div className="ent-note">
                  仅显示您有权查看的占用；完整余额限预算负责人或管理员。未获授权的余额显示为“—”，不表示额度为零。
                </div>
              )}
              {current.status !== "approved" && (
                <div className="ent-note">
                  预算需审批通过后，才可由采购申请占用。
                </div>
              )}
              {!!summary.reservations?.length && (
                <div className="ent-table-wrap">
                  <table>
                    <thead>
                      <tr>
                        <th>占用记录</th>
                        <th>金额</th>
                        <th>状态</th>
                      </tr>
                    </thead>
                    <tbody>
                      {summary.reservations.map((item) => (
                        <tr key={item.id}>
                          <td>
                            <code>
                              {item.purchase_id ||
                                item.purchase_record_id ||
                                item.id}
                            </code>
                          </td>
                          <td>
                            {decimalLabel(item.amount)}{" "}
                            {item.currency || currency}
                          </td>
                          <td>
                            {item.status === "active" ||
                            item.status === "reserved"
                              ? "占用中"
                              : item.status === "released"
                                ? "已释放"
                                : item.status}
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              )}
            </>
          )}
          {summary.kind === "purchase" && (
            <>
              <Metrics
                values={[
                  [
                    `原申请预算${currency ? `（${currency}）` : ""}`,
                    current.values.budget,
                  ],
                  ["当前有效采购数量", summary.ordered_quantity],
                  ["原累计合格", summary.gross_accepted_quantity ?? summary.accepted_quantity],
                  ["实际退回", summary.returned_quantity],
                  ["净合格", summary.net_accepted_quantity],
                  ["剩余待验", summary.remaining_quantity],
                ]}
              />
              {isReserved(reservation) ? (
                <>
                  <div className="procurement-lock">
                    <LockKeyhole size={17} />
                    <div>
                      <strong>
                        预算已锁定：{decimalLabel(reservation.amount)}{" "}
                        {reservation.currency || currency}
                      </strong>
                      <p>
                        预算记录：
                        <code>
                          {reservation.budget_record_id ||
                            reservation.budget_id ||
                            "—"}
                        </code>
                      </p>
                      <p>
                        占用期间不能修改采购金额；草稿或已退回状态可释放后修改。
                      </p>
                    </div>
                  </div>
                  {canManage && (
                    <form onSubmit={(event) => submit(event, "release")}>
                      <fieldset disabled={busy || !!pending || !!releaseReason}>
                        <label>
                          释放原因
                          <textarea
                            aria-label="释放原因"
                            rows={2}
                            maxLength={2000}
                            value={reason}
                            onChange={(event) => setReason(event.target.value)}
                            placeholder="说明本次释放预算的原因"
                          />
                        </label>
                        <button
                          className="ent-button"
                          disabled={
                            !reason.trim() ||
                            busy ||
                            !!pending ||
                            !!releaseReason
                          }
                        >
                          {busy ? "正在处理…" : "释放预算"}
                        </button>
                      </fieldset>
                      {releaseReason && (
                        <p className="ent-muted">{releaseReason}</p>
                      )}
                    </form>
                  )}
                </>
              ) : (
                <form onSubmit={(event) => submit(event, "reserve")}>
                  <fieldset disabled={busy || !!pending || !!reserveReason}>
                    <div className="procurement-budget-picker">
                      <label>
                        查找预算
                        <input
                          aria-label="查找预算"
                          type="search"
                          value={budgetQuery}
                          onChange={(event) => {
                            setBudgetQuery(event.target.value);
                            setBudgetOffset(0);
                          }}
                          placeholder="输入预算标题或部门"
                        />
                      </label>
                      <label>
                        选择已批准预算
                        <select
                          aria-label="选择已批准预算"
                          value={budgetId}
                          onChange={(event) => setBudgetId(event.target.value)}
                        >
                          <option value="">请选择同币种预算</option>
                          {budgetId &&
                            !validBudgets.some(
                              (item) => item.id === budgetId,
                            ) && (
                              <option value={budgetId}>
                                已选择预算 · {budgetId}
                              </option>
                            )}
                          {validBudgets.map((item) => (
                            <option key={item.id} value={item.id}>
                              {item.title} ·{" "}
                              {decimalLabel(item.values.planned_amount)}{" "}
                              {String(item.values.currency || "")}
                            </option>
                          ))}
                        </select>
                      </label>
                    </div>
                    <div className="procurement-budget-pages">
                      <span>
                        {budgetLoading
                          ? "正在读取预算…"
                          : `已批准预算共 ${budgets.total} 条 · 本页可选同币种 ${validBudgets.length} 条`}
                      </span>
                      <button
                        type="button"
                        className="ent-button"
                        disabled={budgetOffset === 0 || budgetLoading}
                        onClick={() =>
                          setBudgetOffset((value) => Math.max(0, value - 30))
                        }
                      >
                        上一页预算
                      </button>
                      <button
                        type="button"
                        className="ent-button"
                        disabled={
                          budgetOffset + 30 >= budgets.total || budgetLoading
                        }
                        onClick={() => setBudgetOffset((value) => value + 30)}
                      >
                        下一页预算
                      </button>
                    </div>
                    <p className="ent-muted">
                      本次占用金额来自当前有效批准承诺{" "}
                      {decimalLabel(summary.effective?.budget ?? (summary.effective === undefined ? current.values.budget : null))} {currency}
                      ，实际可用额由服务端检查。
                    </p>
                    <button
                      className="ent-button primary"
                      disabled={
                        !budgetId || busy || !!pending || !!reserveReason
                      }
                    >
                      {busy ? "正在处理…" : "占用预算"}
                    </button>
                  </fieldset>
                  {reserveReason && (
                    <p className="ent-muted">{reserveReason}</p>
                  )}
                  {budgetError && (
                    <div className="ent-error" role="alert">
                      {budgetError}
                    </div>
                  )}
                </form>
              )}
            </>
          )}
          {summary.kind === "receipt" && (
            <>
              <Metrics
                values={[
                  ["本次合格", current.values.accepted_quantity],
                  ["本次不合格", current.values.rejected_quantity ?? 0],
                  ["采购原累计合格", summary.gross_accepted_quantity ?? summary.accepted_quantity],
                  ["采购实际退回", summary.returned_quantity],
                  ["采购净合格", summary.net_accepted_quantity],
                  ["采购剩余待验", summary.remaining_quantity],
                ]}
              />
              <p className="ent-muted">
                关联采购：{purchase?.title || summary.purchase_id || "未关联"} ·{" "}
                {purchase ? statusLabel(purchase.status) : "尚未核对"}
              </p>
              <form onSubmit={(event) => submit(event, "post")}>
                <button
                  className="ent-button primary"
                  disabled={busy || loading || !!pending || !!postReason}
                >
                  {busy ? "正在登记…" : "登记本次验收"}
                </button>
                {postReason && <p className="ent-muted">{postReason}</p>}
              </form>
              {!!summary.postings?.length && (
                <div className="ent-table-wrap">
                  <table>
                    <thead>
                      <tr>
                        <th>验收记录</th>
                        <th>合格数量</th>
                        <th>不合格数量</th>
                      </tr>
                    </thead>
                    <tbody>
                      {summary.postings.map((item) => (
                        <tr key={item.id}>
                          <td>
                            <code>{item.receipt_id || item.id}</code>
                          </td>
                          <td>{decimalLabel(item.accepted_quantity)}</td>
                          <td>{decimalLabel(item.rejected_quantity)}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              )}
            </>
          )}
        </>
      )}
    </section>
  );
}
