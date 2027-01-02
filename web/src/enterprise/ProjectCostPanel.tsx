import { useCallback, useEffect, useRef, useState } from "react";
import type { FormEvent } from "react";
import { enterprise, RequestError } from "./api";
import type { BusinessRecord, Member, User } from "./api";
import { CostDraftForm } from "./CostDraftForm";
import { RevenueRecordPicker } from "./RevenuePicker";
import { fullDomain, fullReadable } from "./revenue-model";
import type { BusinessMaterial } from "./revenue-model";
import { decimalLabel } from "./procurement-model";
import {
  DomainCommandStatus,
  makeDomainCommand,
  useDomainCommand,
} from "./domain-command";
import { costMetricNames, costSourceValid } from "./project-cost-model";
import type { CostEntry, ProjectCostSummary } from "./project-cost-model";
import "./reconciliation-cost.css";
const prefix = "/project-costs";
type Props = {
  record: BusinessRecord;
  user: User;
  members: Member[];
  installed: boolean;
  onRecordChanged: (record: BusinessRecord) => void;
  onOpenRecord: (record: BusinessRecord) => void;
  onAccessLost?: () => void;
};
export function ProjectCostPanel(props: Props) {
  if (
    !["project", "project_baseline", "project_time_entry"].includes(
      props.record.object_key,
    )
  )
    return null;
  if (!props.installed)
    return (
      <section className="ent-panel">
        <h2>项目批准基线与实际成本</h2>
        <p className="ent-note">
          请先到“业务应用”安装“项目基线与成本”，然后创建批准基线与工时来源。
        </p>
      </section>
    );
  if (!fullReadable(props.record))
    return (
      <section className="ent-panel">
        <h2>项目批准基线与实际成本</h2>
        <p className="ent-note">当前读取权限不足，预算、成本与合计未知。</p>
      </section>
    );
  return <CostDetail key={`${props.user.tenant_id}:${props.user.user_id}:${props.record.id}`} {...props} />;
}
function CostDetail({
  record,
  user,
  members,
  onRecordChanged,
  onOpenRecord,
  onAccessLost,
}: Props) {
  const [current, setCurrent] = useState(record);
  const [project, setProject] = useState<BusinessRecord | null>(
    record.object_key === "project" ? record : null,
  );
  const [summary, setSummary] = useState<ProjectCostSummary | null>(null);
  const [baseline, setBaseline] = useState<BusinessRecord | null>(
    record.object_key === "project_baseline" ? record : null,
  );
  const [budget, setBudget] = useState<BusinessRecord | null>(null);
  const [absorbChoice, setAbsorbChoice] = useState<BusinessRecord | null>(null);
  const [absorb, setAbsorb] = useState<BusinessRecord[]>([]);
  const [expense, setExpense] = useState<BusinessRecord | null>(null);
  const [time, setTime] = useState<BusinessRecord | null>(
    record.object_key === "project_time_entry" ? record : null,
  );
  const [sourceType, setSourceType] = useState<"expense" | "time">("expense");
  const [purchaseReceipt, setPurchaseReceipt] = useState<BusinessRecord | null>(
    null,
  );
  const [materials, setMaterials] = useState<BusinessMaterial[]>([]);
  const [materialId, setMaterialId] = useState("");
  const [evidence, setEvidence] = useState("");
  const [sourceSystem, setSourceSystem] = useState("");
  const [sourceReference, setSourceReference] = useState("");
  const [reverse, setReverse] = useState<CostEntry | null>(null);
  const [reason, setReason] = useState("");
  const changed = useRef(onRecordChanged);
  const sequence = useRef(0);
  changed.current = onRecordChanged;
  const load = useCallback(async () => {
    const request = ++sequence.current;
    setSummary(null); setProject(null); setMaterials([]);
    try {
      const [next, facts] = await Promise.all([
        enterprise<BusinessRecord>(`/records/${encodeURIComponent(record.id)}`),
        enterprise<ProjectCostSummary>(
          `${prefix}/summary?record_id=${encodeURIComponent(record.id)}`,
        ),
      ]);
      const nextProject = facts.project_id
        ? await enterprise<BusinessRecord>(
            `/records/${encodeURIComponent(facts.project_id)}`,
          )
        : null;
      if (request !== sequence.current) return;
      setCurrent(next);
      setSummary(facts);
      setProject(nextProject);
      if (next.version !== record.version) changed.current(next);
    } catch (cause) {
      if (request !== sequence.current) return;
      setSummary(null);
      setProject(null);
      if (cause instanceof RequestError && [401, 403].includes(cause.status)) onAccessLost?.();
      throw cause;
    }
  }, [record.id, record.version]);
  const command = useDomainCommand(
    user,
    "project-costs",
    record.id,
    prefix,
    load,
    undefined,
    project?.id,
  );
  useEffect(() => {
    void load().catch((cause) => {
      setSummary(null);
      command.setError((cause as Error).message);
    });
    return () => {
      sequence.current++;
    };
  }, [load]);
  useEffect(() => {
    setBudget(null);
    if (!baseline?.values.budget_id) return;
    let active = true;
    enterprise<BusinessRecord>(
      `/records/${encodeURIComponent(String(baseline.values.budget_id))}`,
    )
      .then((next) => {
        if (active) setBudget(next);
      })
      .catch((cause) => command.setError((cause as Error).message));
    return () => {
      active = false;
    };
  }, [baseline?.id, baseline?.version, baseline?.values.budget_id, summary]);
  const source = sourceType === "expense" ? expense : time;
  useEffect(() => {
    setMaterials([]);
    setMaterialId("");
    if (!source?.id || !fullReadable(source)) return;
    let active = true;
    enterprise<BusinessMaterial[]>(
      `/records/${encodeURIComponent(source.id)}/materials`,
    )
      .then((files) => {
        if (active) setMaterials(files.filter((file) => file.bytes > 0));
      })
      .catch((cause) => command.setError((cause as Error).message));
    return () => {
      active = false;
    };
  }, [source?.id, source?.version]);
  const disabled = command.busy || !!command.pending || !summary;
  const manage =
    record.object_key === "project" &&
    !!project &&
    fullDomain(project) &&
    project.status === "approved" &&
    !project.active_process_id;
  function activate(event: FormEvent) {
    event.preventDefault();
    if (disabled || !project || !baseline || !budget) return;
    void command.execute(
      makeDomainCommand(
        prefix,
        record.id,
        "activate",
        `${prefix}/baselines/${encodeURIComponent(baseline.id)}/activate`,
        {
          version: baseline.version,
          project_version: project.version,
          budget_version: budget.version,
          absorb_purchase_ids: absorb.map((item) => item.id),
          ...(summary?.baseline
            ? { previous_baseline_id: summary.baseline.id }
            : {}),
        },
      ),
    );
  }
  function post(event: FormEvent) {
    event.preventDefault();
    if (disabled || !project || !source || !summary?.baseline || !materialId)
      return;
    void command.execute(
      makeDomainCommand(
        prefix,
        record.id,
        sourceType,
        `${prefix}/projects/${encodeURIComponent(project.id)}/${sourceType === "expense" ? "expenses" : "times"}/${encodeURIComponent(source.id)}/post`,
        {
          version: project.version,
          source_version: source.version,
          baseline_id: summary.baseline.id,
          material_id: materialId,
          source_system: sourceSystem.trim(),
          source_reference: sourceReference.trim(),
          evidence: evidence.trim(),
          ...(sourceType === "expense" && purchaseReceipt
            ? { purchase_receipt_id: purchaseReceipt.id }
            : {}),
        },
      ),
    );
  }
  return (
    <section className="ent-panel project-cost-panel">
      <div className="ent-panel-title">
        <div>
          <h2>项目批准基线与实际成本</h2>
          <p className="ent-muted">
            批准预算分配、来源费用与精确工时成本；本地管理核对不代表银行支付或专业会计入账。
          </p>
        </div>
        <button
          className="ent-button"
          disabled={command.busy}
          onClick={() =>
            void load().catch((cause) =>
              command.setError((cause as Error).message),
            )
          }
        >
          刷新项目成本
        </button>
      </div>
      <DomainCommandStatus command={command} />
      {summary && (
        <>
          <p>
            核对币种：{summary.currency || "尚未绑定批准基线"} ·{" "}
            {summary.totals_visibility === "full"
              ? "完整可见口径"
              : "合计含隐藏来源，未知"}
          </p>
          <div className="cost-metrics">
            {costMetricNames.map(([key, label]) => (
              <div key={key}>
                <span>{label}</span>
                <strong>
                  {decimalLabel(
                    summary.totals_visibility === "full"
                      ? summary.totals[key]
                      : null,
                  )}
                </strong>
              </div>
            ))}
          </div>
          {summary.baseline ? (
            <p className="ent-note">
              当前固定批准基线{" "}
              <code>
                {summary.baseline.baseline_record_id || summary.baseline.id}
              </code>{" "}
              · {decimalLabel(summary.baseline.amount)}{" "}
              {summary.baseline.currency}
            </p>
          ) : (
            <p className="ent-note">
              项目原预算没有明确币种。请先新建并审批“项目批准基线”，明确项目、批准部门预算、分配额、币种、范围、交付和负责人，再显式启用。
            </p>
          )}
          {record.object_key !== "project" && project && (
            <p className="ent-note">
              基线与工时详情展示项目口径事实。
              <button
                className="ent-button"
                onClick={() => onOpenRecord(project)}
              >
                打开项目管理成本
              </button>
            </p>
          )}
          {!manage && record.object_key === "project" && (
            <p className="ent-note">
              项目须已批准、没有活动流程且具有完整领域操作权限，才能启用基线或登记成本。
            </p>
          )}
          {manage && (
            <>
              <CostDraftForm
                project={project!}
                user={user}
                members={members}
                onOpenRecord={onOpenRecord}
              />
              <details open={!summary.baseline}>
                <summary>
                  {summary.baseline ? "批准基线变更" : "绑定并启用批准基线"}
                </summary>
                <form className="cost-form" onSubmit={activate}>
                  <fieldset disabled={disabled}>
                    <RevenueRecordPicker
                      objectKey="project_baseline"
                      label="项目批准基线"
                      value={baseline}
                      onChange={setBaseline}
                      refreshToken={project?.version}
                    />
                    {baseline && (
                      <p className="ent-muted">
                        批准版本 v{baseline.version} · 分配{" "}
                        {decimalLabel(baseline.values.amount)}{" "}
                        {String(baseline.values.currency || "")} · 部门预算{" "}
                        {budget?.title || "正在核验"}（v{budget?.version || "—"}
                        ）
                      </p>
                    )}
                    <details>
                      <summary>将已有采购占用归入项目（显式确认）</summary>
                      <RevenueRecordPicker
                        objectKey="purchase_request"
                        required={false}
                        label="归入项目的采购占用"
                        value={absorbChoice}
                        onChange={setAbsorbChoice}
                        refreshToken={project?.version}
                      />
                      <button
                        type="button"
                        className="ent-button"
                        disabled={
                          !absorbChoice ||
                          absorb.some((item) => item.id === absorbChoice.id)
                        }
                        onClick={() => {
                          if (absorbChoice)
                            setAbsorb([...absorb, absorbChoice]);
                          setAbsorbChoice(null);
                        }}
                      >
                        加入归入清单
                      </button>
                      {absorb.map((item) => (
                        <p key={item.id}>
                          {item.title}
                          <button
                            type="button"
                            className="ent-button"
                            onClick={() =>
                              setAbsorb(
                                absorb.filter((row) => row.id !== item.id),
                              )
                            }
                          >
                            移除此采购
                          </button>
                        </p>
                      ))}
                      <p className="ent-muted">
                        明确将已存在且有效的部门采购占用归入此项目预算；服务端核验正式占用并避免重复占额度。
                      </p>
                    </details>
                    <p className="ent-muted">
                      启用会固定批准版本与预算口径；变更会显式引用当前基线。
                    </p>
                    <button
                      className="ent-button"
                      disabled={
                        !baseline ||
                        !budget ||
                        !costSourceValid(baseline) ||
                        baseline.values.project_id !== project?.id ||
                        !fullDomain(baseline) ||
                        !fullDomain(budget)
                      }
                    >
                      启用此批准基线
                    </button>
                  </fieldset>
                </form>
              </details>
              {summary.baseline && (
                <details>
                  <summary>登记来源成本（费用或工时）</summary>
                  <form className="cost-form" onSubmit={post}>
                    <fieldset disabled={disabled}>
                      <label>
                        成本来源类别
                        <select
                          aria-label="成本来源类别"
                          value={sourceType}
                          onChange={(event) =>
                            setSourceType(
                              event.target.value as "expense" | "time",
                            )
                          }
                        >
                          <option value="expense">批准费用及实际附件</option>
                          <option value="time">批准工时 × 固定精确费率</option>
                        </select>
                      </label>
                      {sourceType === "expense" ? (
                        <RevenueRecordPicker
                          objectKey="expense"
                          label="成本费用来源"
                          value={expense}
                          onChange={setExpense}
                          refreshToken={project?.version}
                        />
                      ) : (
                        <RevenueRecordPicker
                          objectKey="project_time_entry"
                          label="成本工时来源"
                          value={time}
                          onChange={setTime}
                          refreshToken={project?.version}
                        />
                      )}
                      {source && (
                        <p className="ent-note">
                          来源批准版本 v{source.version} ·{" "}
                          {sourceType === "time"
                            ? `工时 ${String(source.values.hours)} × 费率 ${String(source.values.hourly_rate)}`
                            : `来源金额 ${decimalLabel(source.values.amount)}`}{" "}
                          {String(source.values.currency || "")}
                          。金额由服务端读取批准来源计算。
                        </p>
                      )}
                      <label>
                        来源实际附件
                        <select
                          required
                          aria-label="来源实际附件"
                          value={materialId}
                          onChange={(event) =>
                            setMaterialId(event.target.value)
                          }
                        >
                          <option value="">选择来源记录上的非空实际文件</option>
                          {materials.map((file) => (
                            <option key={file.id} value={file.id}>
                              {file.name} · {file.bytes}字节
                            </option>
                          ))}
                        </select>
                      </label>
                      {source && materials.length === 0 && (
                        <p className="ent-note">
                          请在来源草稿或退回时上传真实附件，完成审批后再登记成本。
                        </p>
                      )}
                      {sourceType === "expense" && (
                        <details>
                          <summary>关联已登记采购验收（可选）</summary>
                          <RevenueRecordPicker
                            objectKey="purchase_receipt"
                            required={false}
                            label="成本采购验收"
                            value={purchaseReceipt}
                            onChange={setPurchaseReceipt}
                            refreshToken={project?.version}
                          />
                          <button
                            type="button"
                            className="ent-button"
                            onClick={() => setPurchaseReceipt(null)}
                          >
                            不关联采购验收
                          </button>
                          <p className="ent-muted">
                            服务端核验验收至采购的正式关系，避免采购占用与项目成本重复计入。
                          </p>
                        </details>
                      )}
                      <div className="recon-form-grid">
                        <label>
                          成本来源系统
                          <input
                            required
                            aria-label="成本来源系统"
                            maxLength={100}
                            value={sourceSystem}
                            onChange={(event) =>
                              setSourceSystem(event.target.value)
                            }
                          />
                        </label>
                        <label>
                          成本来源编号
                          <input
                            required
                            aria-label="成本来源编号"
                            maxLength={200}
                            value={sourceReference}
                            onChange={(event) =>
                              setSourceReference(event.target.value)
                            }
                          />
                        </label>
                      </div>
                      <label>
                        成本登记依据
                        <textarea
                          required
                          aria-label="成本登记依据"
                          value={evidence}
                          onChange={(event) => setEvidence(event.target.value)}
                          maxLength={20000}
                        />
                      </label>
                      <button
                        className="ent-button"
                        disabled={
                          !source ||
                          !costSourceValid(source, project?.id) ||
                          !fullDomain(source) ||
                          !materialId
                        }
                      >
                        追加不可变成本条目
                      </button>
                    </fieldset>
                  </form>
                </details>
              )}
            </>
          )}
          <h3>成本事实（当前可见来源）</h3>
          {summary.entries.length === 0 && (
            <p className="ent-muted">暂无可见成本条目。</p>
          )}
          {summary.entries.map((entry) => (
            <article className="cost-entry" key={entry.id}>
              <strong>
                {decimalLabel(entry.amount)} {entry.currency} ·{" "}
                {entry.active === false ? "已冲销" : "有效成本"}
              </strong>
              {entry.effective_amount !== undefined && <p>原金额 {decimalLabel(entry.amount)} · 成本修正减少 {decimalLabel(entry.adjusted_amount)} · 当前有效 {decimalLabel(entry.effective_amount)} {entry.currency}。退货贷项和撤销明细请从关联原采购的“采购退货、补验与批准变更”区核对。</p>}
              <p>
                <code>{entry.id}</code>
              </p>
              <p>
                来源{" "}
                <code>
                  {entry.source_record_id ||
                    entry.source_id ||
                    entry.expense_id ||
                    entry.time_record_id ||
                    "—"}
                </code>{" "}
                · {entry.source_system} / {entry.source_reference}
              </p>
              {entry.hours && (
                <p>
                  固定工时 {entry.hours} × 费率 {entry.hourly_rate}
                </p>
              )}
              {entry.material_id && (
                <p>
                  固定实际文件 {entry.material_name || entry.material_id}
                  <br />
                  <code>{entry.material_sha256}</code>
                </p>
              )}
              <p>{entry.evidence}</p>
              {manage && entry.active !== false && (
                <button
                  className="ent-button danger"
                  disabled={disabled}
                  onClick={() => {
                    setReverse(entry);
                    setReason("");
                  }}
                >
                  冲销此成本
                </button>
              )}
            </article>
          ))}
          {reverse && (
            <form
              className="cost-form"
              onSubmit={(event) => {
                event.preventDefault();
                if (disabled || !project || !reason.trim()) return;
                void command
                  .execute(
                    makeDomainCommand(
                      prefix,
                      record.id,
                      "reverse",
                      `${prefix}/entries/${encodeURIComponent(reverse.id)}/reverse`,
                      { version: project.version, reason: reason.trim() },
                    ),
                  )
                  .then(() => setReverse(null));
              }}
            >
              <fieldset disabled={disabled}>
                <p>
                  冲销 <code>{reverse.id}</code>，保留原成本事实。
                </p>
                <label>
                  成本冲销原因
                  <textarea
                    required
                    aria-label="成本冲销原因"
                    maxLength={2000}
                    value={reason}
                    onChange={(event) => setReason(event.target.value)}
                  />
                </label>
                <button className="ent-button danger">确认追加成本冲销</button>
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
          <details>
            <summary>基线历史与冲销记录</summary>
            {summary.baselines.map((item) => (
              <p key={item.id}>
                <code>{item.id}</code> · {decimalLabel(item.amount)}{" "}
                {item.currency} ·{" "}
                {item.active === false ? "历史版本" : "批准基线"}
              </p>
            ))}
            {summary.reversals.map((entry) => (
              <p key={entry.id}>
                <code>{entry.id}</code> · {entry.reason}
              </p>
            ))}
          </details>
        </>
      )}
      <span className="ent-muted">当前业务版本 v{current.version}</span>
    </section>
  );
}
