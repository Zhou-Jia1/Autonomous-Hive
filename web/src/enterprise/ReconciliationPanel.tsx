import { useCallback, useEffect, useRef, useState } from "react";
import type { FormEvent } from "react";
import { enterprise, dateLabel } from "./api";
import type { BusinessRecord, Member, User } from "./api";
import { memberEnabled } from "./member-status-model";
import { fulfillmentMemberId } from "./fulfillment-model";
import { RevenueRecordPicker } from "./RevenuePicker";
import {
  collectionAmount,
  fullDomain,
  fullReadable,
  localDate,
  revenueKinds,
} from "./revenue-model";
import type { RevenueSummary } from "./revenue-model";
import { decimalLabel } from "./procurement-model";
import {
  DomainCommandStatus,
  makeDomainCommand,
  useDomainCommand,
} from "./domain-command";
import {
  findingNames,
  reconciliationActions,
  reconciliationCanResolve,
  reconciliationKinds,
  reconciliationStates,
} from "./reconciliation-model";
import type {
  ReconciliationAction,
  ReconciliationCase,
} from "./reconciliation-model";
import "./reconciliation-cost.css";
import { ReconciliationPendingTray } from "./ReconciliationPendingTray";

const prefix = "/reconciliation";
type People = { user: User; members: Member[] };
function CaseCard({
  item,
  user,
  members,
  reload,
  onOpenRecord,
}: People & {
  item: ReconciliationCase;
  reload: () => Promise<void>;
  onOpenRecord?: (id: string) => void;
}) {
  const [action, setAction] = useState<ReconciliationAction>("comment");
  const [evidence, setEvidence] = useState("");
  const [target, setTarget] = useState("");
  const [disposition, setDisposition] = useState("corrected");
  const command = useDomainCommand(
    user,
    `reconciliation-case-${item.id}`,
    item.record_id,
    prefix,
    reload,
  );
  const candidate = item.origin.candidate;
  const assignee = members.find(
    (member) => fulfillmentMemberId(member) === item.assignee_id,
  );
  const actions: ReconciliationAction[] =
    item.state === "resolved"
      ? ["comment", "assign", "reopen"]
      : ["comment", "start", "assign", "resolve"];
  const selected = actions.includes(action) ? action : actions[0];
  function submit(event: FormEvent) {
    event.preventDefault();
    if (!evidence.trim() || command.busy || command.pending) return;
    if (
      selected === "resolve" &&
      !reconciliationCanResolve(item, disposition, evidence)
    ) {
      command.setError(
        "当前差异仍存在；请先修正事实。非重复来源解释须至少20字复核依据。",
      );
      return;
    }
    void command.execute(
      makeDomainCommand(
        prefix,
        item.record_id,
        "action",
        `${prefix}/cases/${encodeURIComponent(item.id)}/actions`,
        {
          version: item.version,
          action: selected,
          evidence: evidence.trim(),
          ...(selected === "assign" ? { assignee_id: target } : {}),
          ...(selected === "resolve" ? { disposition } : {}),
        },
      ),
    );
  }
  return (
    <article className="recon-case">
      <div className="ent-card-heading">
        <h3>{reconciliationKinds[item.kind] || "对账复核"}</h3>
        <span>
          {reconciliationStates[item.state] || item.state} · v{item.version}
        </span>
      </div>
      <p>
        负责人：
        {assignee?.name ||
          (item.assignee_id === user.user_id ? user.name : item.assignee_id)}
      </p>
      <p className="ent-muted">
        工作编号 <code>{item.id}</code>
      </p>
      {candidate.source_reference && (
        <p>
          固定来源：{candidate.source_system} / {candidate.source_reference} ·{" "}
          {decimalLabel(candidate.amount)} {candidate.currency}
        </p>
      )}
      {candidate.evidence && <p>原候选依据：{candidate.evidence}</p>}
      {item.origin.receipt_id && (
        <p className="ent-muted">
          固定原凭据 <code>{item.origin.receipt_id}</code>
        </p>
      )}
      {candidate.payer_customer_id && (
        <p className="ent-muted">
          付款主体 <code>{candidate.payer_customer_id}</code> · 应收主体{" "}
          <code>{candidate.customer_id}</code>
        </p>
      )}
      {item.current.as_of && (
        <p>
          核对截至 {item.current.as_of}（
          {item.current.timezone || item.origin.timezone}） · 到期{" "}
          {item.current.due_date || "—"} · 未达{" "}
          {decimalLabel(item.current.balance_amount)} {item.current.currency}
        </p>
      )}
      <p className={item.current.findings.length ? "ent-warning" : "ent-note"}>
        当前核验：
        {item.current.findings.length
          ? item.current.findings
              .map((finding) => findingNames[finding] || finding)
              .join("、")
          : "当前差异已消除，仍须负责人核验关闭"}
      </p>
      <p className="ent-muted">
        仅填写说明会保留问题；先在关联应收中匹配、作废或替换凭据，再刷新核验。
      </p>
      {onOpenRecord && (
        <button
          className="ent-button"
          onClick={() => onOpenRecord(item.record_id)}
        >
          打开关联应收并修正
        </button>
      )}
      <DomainCommandStatus command={command} />
      {item.can_manage && (
        <form className="recon-form" onSubmit={submit}>
          <fieldset disabled={command.busy || !!command.pending}>
            <label>
              工作处理方式
              <select
                aria-label="工作处理方式"
                value={selected}
                onChange={(event) =>
                  setAction(event.target.value as ReconciliationAction)
                }
              >
                {actions.map((key) => (
                  <option key={key} value={key}>
                    {reconciliationActions[key]}
                  </option>
                ))}
              </select>
            </label>
            {selected === "assign" && (
              <label>
                转交负责人
                <select
                  required
                  aria-label="转交负责人"
                  value={target}
                  onChange={(event) => setTarget(event.target.value)}
                >
                  <option value="">选择有效成员</option>
                  {members
                    .filter(memberEnabled)
                    .filter(
                      (member) =>
                        fulfillmentMemberId(member) &&
                        fulfillmentMemberId(member) !== item.assignee_id,
                    )
                    .map((member) => (
                      <option
                        key={fulfillmentMemberId(member)}
                        value={fulfillmentMemberId(member)}
                      >
                        {member.name}
                      </option>
                    ))}
                </select>
              </label>
            )}
            {selected === "resolve" && (
              <label>
                关闭依据
                <select
                  aria-label="关闭依据"
                  value={disposition}
                  onChange={(event) => setDisposition(event.target.value)}
                >
                  <option value="corrected">差异已由事实修正</option>
                  {item.kind === "duplicate_source" && (
                    <option value="documented_not_duplicate">
                      经复核有据认定非重复（保留原账项）
                    </option>
                  )}
                </select>
              </label>
            )}
            <label>
              处理依据
              <textarea
                required
                aria-label="处理依据"
                value={evidence}
                maxLength={20000}
                onChange={(event) => setEvidence(event.target.value)}
              />
            </label>
            <button
              className="ent-button"
              disabled={
                !evidence.trim() ||
                (selected === "resolve" &&
                  !reconciliationCanResolve(item, disposition, evidence))
              }
            >
              {reconciliationActions[selected]}
            </button>
          </fieldset>
        </form>
      )}
      <details>
        <summary>处理记录（{item.history.length}）</summary>
        {item.history.map((entry, index) => (
          <p key={index}>
            {dateLabel(entry.at)} ·{" "}
            {reconciliationActions[entry.action as ReconciliationAction] ||
              {
                discovered: "发现问题",
                facts_changed: "事实变化",
                reopened_by_facts: "事实变化后自动重开",
              }[entry.action] ||
              entry.action}{" "}
            · {entry.evidence || "已记录来源事实"}
          </p>
        ))}
      </details>
    </article>
  );
}

function CaseList({
  recordId,
  user,
  members,
  onOpenRecord,
}: People & { recordId?: string; onOpenRecord?: (id: string) => void }) {
  const [items, setItems] = useState<ReconciliationCase[]>([]);
  const [total, setTotal] = useState(0);
  const [offset, setOffset] = useState(0);
  const [search, setSearch] = useState("");
  const [state, setState] = useState("");
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");
  const sequence = useRef(0);
  const load = useCallback(async () => {
    const request = ++sequence.current;
    setLoading(true);
    const query = new URLSearchParams({
      record_id: recordId || "",
      search,
      status: state,
      offset: String(offset),
      limit: "20",
      ...(!recordId ? { assignee_id: user.user_id } : {}),
    });
    try {
      const result = await enterprise<{
        items: ReconciliationCase[];
        total: number;
      }>(`${prefix}/cases?${query}`);
      if (request === sequence.current) {
        setItems(result.items);
        setTotal(result.total);
        setError("");
      }
    } catch (cause) {
      if (request === sequence.current) {
        setItems([]);
        setTotal(0);
        setError((cause as Error).message);
      }
    } finally {
      if (request === sequence.current) setLoading(false);
    }
  }, [recordId, search, state, offset, user.user_id]);
  useEffect(() => {
    const timer = setTimeout(() => void load(), 200);
    return () => {
      clearTimeout(timer);
      sequence.current++;
    };
  }, [load]);
  return (
    <>
      <div className="recon-filters">
        <label>
          查找对账工作
          <input
            type="search"
            value={search}
            onChange={(event) => {
              setSearch(event.target.value);
              setOffset(0);
            }}
          />
        </label>
        <label>
          工作状态
          <select
            value={state}
            onChange={(event) => {
              setState(event.target.value);
              setOffset(0);
            }}
          >
            <option value="">全部可见工作</option>
            {Object.entries(reconciliationStates).map(([key, text]) => (
              <option key={key} value={key}>
                {text}
              </option>
            ))}
          </select>
        </label>
        <button
          className="ent-button"
          disabled={loading}
          onClick={() => void load()}
        >
          刷新对账工作
        </button>
      </div>
      {error && (
        <p className="ent-error" role="alert">
          {error}
        </p>
      )}
      {!loading && !error && items.length === 0 && (
        <p className="ent-muted">当前可见范围暂无对账工作。</p>
      )}
      <div className="recon-cases">
        {items.map((item) => (
          <CaseCard
            key={item.id}
            item={item}
            user={user}
            members={members}
            reload={load}
            onOpenRecord={onOpenRecord}
          />
        ))}
      </div>
      <div className="revenue-pagination">
        <span>{loading ? "正在核对…" : `共 ${total} 项`}</span>
        <button
          className="ent-button"
          disabled={loading || offset === 0}
          onClick={() => setOffset(Math.max(0, offset - 20))}
        >
          上一页
        </button>
        <button
          className="ent-button"
          disabled={loading || offset + 20 >= total}
          onClick={() => setOffset(offset + 20)}
        >
          下一页
        </button>
      </div>
    </>
  );
}
export function ReconciliationInbox(
  props: People & { onOpenRecord: (id: string) => void },
) {
  const [revision, setRevision] = useState(0);
  const reload = useCallback(async () => {
    setRevision((value) => value + 1);
  }, []);
  return (
    <section className="ent-panel reconciliation-panel">
      <h2>我的对账差异工作</h2>
      <ReconciliationPendingTray
        user={props.user}
        onOpenRecord={props.onOpenRecord}
        reload={reload}
      />
      <p className="ent-muted">
        按当前权限显示分配给你的工作；可记录进展、转交并核验关闭。
      </p>
      <CaseList key={revision} {...props} />
    </section>
  );
}
export function ReconciliationPanel(
  props: People & {
    record: BusinessRecord;
    onRecordChanged: (record: BusinessRecord) => void;
    onOpenRecord: (id: string) => void;
  },
) {
  if (!revenueKinds.has(props.record.object_key)) return null;
  if (!fullReadable(props.record))
    return (
      <section className="ent-panel">
        <h2>对账差异与逾期未达</h2>
        <p className="ent-note">当前读取权限不足，来源与合计未知。</p>
      </section>
    );
  return <ReconciliationDetail key={props.record.id} {...props} />;
}
function ReconciliationDetail({
  record,
  user,
  members,
  onRecordChanged,
  onOpenRecord,
}: People & {
  record: BusinessRecord;
  onRecordChanged: (record: BusinessRecord) => void;
  onOpenRecord: (id: string) => void;
}) {
  const [current, setCurrent] = useState(record);
  const [summary, setSummary] = useState<RevenueSummary | null>(null);
  const sequence = useRef(0);
  const [revision, setRevision] = useState(0);
  const changed = useRef(onRecordChanged);
  changed.current = onRecordChanged;
  const [asOf, setAsOf] = useState(localDate);
  const [zone, setZone] = useState("Asia/Shanghai");
  const [recognition, setRecognition] = useState("");
  const [customer, setCustomer] = useState<BusinessRecord | null>(null);
  const [sourceSystem, setSourceSystem] = useState("");
  const [sourceReference, setSourceReference] = useState("");
  const [amount, setAmount] = useState("");
  const [currency, setCurrency] = useState("CNY");
  const [receivedDate, setReceivedDate] = useState(localDate);
  const [evidence, setEvidence] = useState("");
  const load = useCallback(async () => {
    const request = ++sequence.current;
    try {
      const [next, facts] = await Promise.all([
        enterprise<BusinessRecord>(`/records/${encodeURIComponent(record.id)}`),
        enterprise<RevenueSummary>(
          `/revenue/summary?record_id=${encodeURIComponent(record.id)}`,
        ),
      ]);
      if (request !== sequence.current) return;
      setCurrent(next);
      setSummary(facts);
      setRevision((value) => value + 1);
      if (next.version !== record.version) changed.current(next);
    } catch (cause) {
      if (request !== sequence.current) return;
      setSummary(null);
      throw cause;
    }
  }, [record.id, record.version]);
  const command = useDomainCommand(
    user,
    "reconciliation",
    record.id,
    prefix,
    load,
  );
  useEffect(() => {
    void load().catch((cause) => command.setError((cause as Error).message));
    return () => {
      sequence.current++;
    };
  }, [load]);
  const disabled = command.busy || !!command.pending || !summary;
  function submit(event: FormEvent) {
    event.preventDefault();
    if (disabled || !customer) return;
    try {
      void command.execute(
        makeDomainCommand(prefix, record.id, "submit", `${prefix}/receipts`, {
          version: current.version,
          recognition_id: recognition,
          customer_id: customer.id,
          source_system: sourceSystem.trim(),
          source_reference: sourceReference.trim(),
          amount: collectionAmount(amount, currency),
          currency,
          received_date: receivedDate,
          evidence: evidence.trim(),
        }),
      );
    } catch (cause) {
      command.setError((cause as Error).message);
    }
  }
  return (
    <section className="ent-panel reconciliation-panel">
      <h2>对账差异与逾期未达</h2>
      <ReconciliationPendingTray
        user={user}
        onOpenRecord={onOpenRecord}
        reload={load}
      />
      <p className="ent-muted">
        人工来源凭据和本地业务核对。重复来源进入工作队列，不覆盖原凭据。
      </p>
      <DomainCommandStatus command={command} />
      <form
        className="recon-form"
        onSubmit={(event) => {
          event.preventDefault();
          if (!disabled)
            void command.execute(
              makeDomainCommand(prefix, record.id, "scan", `${prefix}/scan`, {
                record_id: record.id,
                as_of: asOf,
                timezone: zone,
              }),
            );
        }}
      >
        <fieldset disabled={disabled}>
          <div className="recon-form-grid">
            <label>
              核对截至日期
              <input
                aria-label="核对截至日期"
                type="date"
                required
                value={asOf}
                onChange={(event) => setAsOf(event.target.value)}
              />
            </label>
            <label>
              核对时区
              <input
                aria-label="核对时区"
                required
                value={zone}
                onChange={(event) => setZone(event.target.value)}
              />
            </label>
          </div>
          <button className="ent-button">发现逾期未达工作</button>
        </fieldset>
      </form>
      {current.object_key === "receivable" &&
        fullDomain(current) &&
        current.status === "approved" &&
        !current.active_process_id && (
          <details>
            <summary>登记正式来源对账候选（包括重复来源）</summary>
            <form className="recon-form" onSubmit={submit}>
              <fieldset disabled={disabled}>
                <label>
                  候选对应应收确认
                  <select
                    required
                    aria-label="候选对应应收确认"
                    value={recognition}
                    onChange={(event) => setRecognition(event.target.value)}
                  >
                    <option value="">选择有效确认</option>
                    {summary?.recognitions
                      .filter(
                        (item) =>
                          item.active && item.receivable_id === current.id,
                      )
                      .map((item) => (
                        <option key={item.id} value={item.id}>
                          {item.id} · {decimalLabel(item.amount)}{" "}
                          {item.currency}
                        </option>
                      ))}
                  </select>
                </label>
                <RevenueRecordPicker
                  objectKey="customer"
                  label="候选付款主体"
                  value={customer}
                  onChange={setCustomer}
                />
                <div className="recon-form-grid">
                  <label>
                    候选来源系统
                    <input
                      aria-label="候选来源系统"
                      required
                      maxLength={100}
                      value={sourceSystem}
                      onChange={(event) => setSourceSystem(event.target.value)}
                    />
                  </label>
                  <label>
                    候选来源编号
                    <input
                      aria-label="候选来源编号"
                      required
                      maxLength={200}
                      value={sourceReference}
                      onChange={(event) =>
                        setSourceReference(event.target.value)
                      }
                    />
                  </label>
                  <label>
                    候选金额
                    <input
                      aria-label="候选金额"
                      required
                      inputMode="decimal"
                      value={amount}
                      onChange={(event) => setAmount(event.target.value)}
                    />
                  </label>
                  <label>
                    候选币种
                    <select
                      aria-label="候选币种"
                      value={currency}
                      onChange={(event) => setCurrency(event.target.value)}
                    >
                      {["CNY", "USD", "EUR", "HKD", "JPY"].map((key) => (
                        <option key={key}>{key}</option>
                      ))}
                    </select>
                  </label>
                  <label>
                    候选收到日期
                    <input
                      aria-label="候选收到日期"
                      required
                      type="date"
                      value={receivedDate}
                      onChange={(event) => setReceivedDate(event.target.value)}
                    />
                  </label>
                </div>
                <label>
                  候选来源依据
                  <textarea
                    aria-label="候选来源依据"
                    required
                    maxLength={20000}
                    value={evidence}
                    onChange={(event) => setEvidence(event.target.value)}
                  />
                </label>
                <button className="ent-button">登记来源候选并核验</button>
              </fieldset>
            </form>
          </details>
        )}
      {summary && (
        <CaseList
          key={revision}
          recordId={record.id}
          user={user}
          members={members}
          onOpenRecord={onOpenRecord}
        />
      )}
    </section>
  );
}
