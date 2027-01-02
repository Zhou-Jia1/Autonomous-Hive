import { useEffect, useRef, useState } from "react";
import type { User, Organization } from "./api";
import { WorkforceForm } from "./WorkforceForms";
import type {
  WorkforceChoice,
  WorkforceField,
  WorkforceFormSpec,
} from "./WorkforceForms";
import {
  workforceIdentityLost,
  workforceRequest,
  downloadWorkforceEvidence,
} from "./workforce-api";
import {
  object,
  parseBootstrap,
  parseWorkforcePage,
  parseWorkforceSummary,
  sectionLabels,
  workforceScope,
  workforceText,
  safeSummaryLabels,
} from "./workforce-model";
import type {
  WorkforceBootstrap,
  WorkforcePage,
  WorkforceRow,
  WorkforceSection,
} from "./workforce-model";
import {
  restoreWorkforcePending,
  retainWorkforcePending,
  verifyRecoveredWorkforceReceipt,
  verifyWorkforceReceipt,
  verifyWorkforceResolution,
  workforcePendingKey,
} from "./workforce-commands";
import type { WorkforcePending } from "./workforce-commands";
import { WorkforceAvailability } from "./WorkforceAvailability";
import "./workforce.css";

type Props = {
  user: User;
  organization: Organization;
  onOpenRecord: (id: string) => void;
  onAccessLost: () => void;
};
const textField = (
  key: string,
  label: string,
  extra: Partial<WorkforceField> = {},
): WorkforceField => ({ key, label, ...extra });
const isoHelp = "ISO 时刻，含秒及偏移，例如 2026-11-12T09:00:00+08:00";
const dateFields = () => [
  textField("start_at", "申请开始时刻", { help: isoHelp }),
  textField("end_at", "申请结束时刻", { help: isoHelp }),
  textField("timezone", "业务时区", {
    value: "Asia/Shanghai",
    help: "IANA 时区；数量不按每日默认工时换算。",
  }),
];
export function WorkforceWorkbench(props: Props) {
  const [frame, setFrame] = useState<WorkforceBootstrap | null>(null),
    [error, setError] = useState(""),
    [retry, setRetry] = useState(0);
  const sequence = useRef(0),
    owner = props.user.tenant_id + ":" + props.user.user_id;
  useEffect(() => {
    const n = ++sequence.current,
      controller = new AbortController();
    setFrame(null);
    setError("");
    workforceRequest("/bootstrap", props.user, { signal: controller.signal })
      .then((v) => parseBootstrap(v, props.user))
      .then((v) => {
        if (n === sequence.current && !controller.signal.aborted) setFrame(v);
      })
      .catch((cause) => {
        if (n !== sequence.current || controller.signal.aborted) return;
        setError((cause as Error).message);
      });
    return () => {
      controller.abort();
      sequence.current++;
    };
  }, [owner, retry]);
  if (!frame)
    return (
      <section className="ent-panel wf-workbench">
        <h2>人员材料与审批</h2>
        <p role="status">{error || "正在核验当前身份与可办理范围…"}</p>
        <button
          type="button"
          className="ent-button"
          onClick={() => setRetry((v) => v + 1)}
        >
          重新核验身份
        </button>
      </section>
    );
  return (
    <WorkforceWorkspace
      key={workforceScope(frame.identity)}
      {...props}
      frame={frame}
      onIdentityLost={() => {
        setFrame(null);
        setError("当前账号或身份版本已变化，请重新核验；旧请求不会自动重放。");
      }}
    />
  );
}
function WorkforceWorkspace({
  user,
  organization,
  onOpenRecord,
  onAccessLost,
  frame,
  onIdentityLost,
}: Props & { frame: WorkforceBootstrap; onIdentityLost: () => void }) {
  const identity = frame.identity,
    storageKey = workforcePendingKey(identity);
  const [currentFrame, setCurrentFrame] = useState(frame);
  const [section, setSection] = useState<WorkforceSection>("employees"),
    [page, setPage] = useState<WorkforcePage | null>(null),
    [selected, setSelected] = useState<WorkforceRow | null>(null),
    [receipts, setReceipts] = useState<Record<string, unknown>[]>([]),
    [form, setForm] = useState<WorkforceFormSpec | null>(null);
  const [pending, setPending] = useState<WorkforcePending | null>(() => {
    try {
      return restoreWorkforcePending(
        sessionStorage.getItem(storageKey),
        identity,
      );
    } catch {
      return null;
    }
  });
  const [error, setError] = useState(""),
    [notice, setNotice] = useState(""),
    [busy, setBusy] = useState(false),
    [loading, setLoading] = useState(false),
    [result, setResult] = useState<Record<string, unknown> | null>(null);
  const sequence = useRef(0),
    alive = useRef(true),
    mutation = useRef(false),
    reads = useRef<AbortController | null>(null),
    detailRead = useRef<AbortController | null>(null);
  const members: WorkforceChoice[] = organization.members
    .filter((m) => m.enabled !== false)
    .map((m) => ({ id: m.user_id || m.id || "", name: m.name }))
    .filter((m) => !!m.id);
  const independent = members.filter((m) => m.id !== user.user_id);
  const units = organization.units
    .filter((u) => u.active !== false)
    .map((u) => ({ id: u.id, name: u.name }));
  function clearPrivate() {
    sequence.current++;
    reads.current?.abort();
    detailRead.current?.abort();
    setPage(null);
    setSelected(null);
    setReceipts([]);
    setForm(null);
    setResult(null);
  }
  function failure(cause: unknown) {
    if (!alive.current) return;
    setError((cause as Error).message);
    if (workforceIdentityLost(cause)) {
      clearPrivate();
      onIdentityLost();
    } else if (
      cause &&
      typeof cause === "object" &&
      "status" in cause &&
      [401, 403, 404].includes(Number(cause.status))
    ) {
      setPage(null);
      setSelected(null);
      setReceipts([]);
      setForm(null);
      setResult(null);
      if (Number(cause.status) === 401) onAccessLost();
    }
  }
  async function load(after?: string) {
    const n = ++sequence.current,
      controller = new AbortController();
    reads.current?.abort();
    detailRead.current?.abort();
    reads.current = controller;
    setLoading(true);
    setError("");
    setSelected(null);
    setReceipts([]);
    setResult(null);
    setPage(null);
    try {
      const current = parseBootstrap(
        await workforceRequest("/bootstrap", identity, {
          signal: controller.signal,
        }),
        identity,
      );
      const target = after ? (page?.items.length ?? 0) + 30 : 30,
        items: WorkforceRow[] = [],
        seen = new Set<string>();
      let cursor: string | null = null,
        next: WorkforcePage;
      do {
        const query = new URLSearchParams({
          section,
          limit: "30",
          ...(cursor ? { after_id: cursor } : {}),
        });
        next = parseWorkforcePage(
          await workforceRequest("/inbox?" + query, identity, {
            signal: controller.signal,
          }),
          section,
          identity.identity_version,
        );
        for (const row of next.items) {
          if (items.some((previous) => previous.id === row.id))
            throw new Error("当前列表已变化，请重新读取。");
          items.push(row);
        }
        cursor = next.next_cursor;
        if (cursor) {
          if (seen.has(cursor)) throw new Error("分页游标重复，请重新读取。");
          seen.add(cursor);
        }
      } while (next.has_more && items.length < target);
      if (n !== sequence.current || !alive.current || controller.signal.aborted)
        return false;
      setCurrentFrame(current);
      setPage({ ...next, items });
      return true;
    } catch (cause) {
      if (n === sequence.current && !controller.signal.aborted) {
        setPage(null);
        failure(cause);
      }
      return false;
    } finally {
      if (n === sequence.current && alive.current) setLoading(false);
    }
  }
  useEffect(() => {
    alive.current = true;
    return () => {
      alive.current = false;
      sequence.current++;
      reads.current?.abort();
      detailRead.current?.abort();
    };
  }, []);
  useEffect(() => {
    setForm(null);
    void load();
    const focus = () => {
      if (!mutation.current && document.visibilityState !== "hidden")
        void load();
    };
    window.addEventListener("focus", focus);
    document.addEventListener("visibilitychange", focus);
    return () => {
      window.removeEventListener("focus", focus);
      document.removeEventListener("visibilitychange", focus);
    };
  }, [section]);
  function remember(value: WorkforcePending | null) {
    if (value) sessionStorage.setItem(storageKey, JSON.stringify(value));
    else sessionStorage.removeItem(storageKey);
    setPending(value);
  }
  async function send(spec: WorkforceFormSpec, body: Record<string, unknown>) {
    if (mutation.current || pending) return;
    mutation.current = true;
    setBusy(true);
    setError("");
    setNotice("");
    let command: WorkforcePending | null = null;
    try {
      command = retainWorkforcePending(identity, spec.action, spec.label);
      remember(command);
      const receipt = verifyWorkforceReceipt(
        command,
        await workforceRequest(spec.path, identity, {
          method: spec.method ?? "POST",
          body: JSON.stringify({ ...body, idempotency_key: command.key }),
        }),
      );
      if (!alive.current) return;
      remember(null);
      setForm(null);
      const loaded = await load();
      if (loaded && alive.current) {
        setResult(receipt);
        setNotice(spec.label + "已保存；当前业务状态以重新读取结果为准。");
      }
    } catch (cause) {
      if (alive.current) {
        failure(cause);
        setNotice(
          command
            ? "原请求已保留。请先核对原结果，再决定后续办理。"
            : "浏览器未能保存原请求，本次未提交。",
        );
      }
    } finally {
      mutation.current = false;
      if (alive.current) setBusy(false);
    }
  }
  async function recover() {
    if (!pending || mutation.current) return;
    mutation.current = true;
    setBusy(true);
    setError("");
    try {
      const response = await workforceRequest(
        "/commands/" + encodeURIComponent(pending.key),
        identity,
      );
      if (!alive.current) return;
      const value = object(response);
      if (value.found === true && value.state === "known_abandoned") {
        await finishResolution(verifyWorkforceResolution(pending, value));
        return;
      }
      const receipt = verifyRecoveredWorkforceReceipt(pending, response);
      if (!receipt) {
        setNotice(
          "尚未找到原请求结果，仍不能排除请求正在途中。原标识继续保留；可再次核对，或明确取消尚未提交的原请求。",
        );
      } else {
        remember(null);
        setForm(null);
        const loaded = await load();
        if (loaded && alive.current) {
          setResult(receipt);
          setNotice("已按原请求标识核对结果，没有再次执行。");
        }
      }
    } catch (cause) {
      failure(cause);
    } finally {
      mutation.current = false;
      if (alive.current) setBusy(false);
    }
  }
  async function finishResolution(
    state: "known_abandoned" | "known_committed",
  ) {
    if (!alive.current) return;
    remember(null);
    setForm(null);
    const loaded = await load();
    if (loaded && alive.current)
      setNotice(
        state === "known_abandoned"
          ? "原请求已被服务端永久取消，迟到的原请求不能再提交。请核对当前资料后再办理新操作。"
          : "已确认原请求已提交。本次确认没有撤销业务；当前资料已按现有权限重新读取。",
      );
  }
  async function resolvePending() {
    if (!pending || mutation.current) return;
    if (
      !window.confirm(
        "确认原请求结果，或永久取消尚未提交的原请求？如果原请求已经提交，将保留业务结果，不会撤销业务。",
      )
    )
      return;
    mutation.current = true;
    setBusy(true);
    setError("");
    try {
      const response = await workforceRequest(
        "/commands/" + encodeURIComponent(pending.key) + "/abandon",
        identity,
        { method: "POST" },
      );
      if (!alive.current) return;
      await finishResolution(verifyWorkforceResolution(pending, response));
    } catch (cause) {
      failure(cause);
    } finally {
      mutation.current = false;
      if (alive.current) setBusy(false);
    }
  }
  async function select(row: WorkforceRow) {
    detailRead.current?.abort();
    const controller = new AbortController();
    detailRead.current = controller;
    const n = sequence.current;
    setSelected(null);
    setReceipts([]);
    setForm(null);
    setError("");
    setNotice("");
    try {
      if (section === "summaries" || section === "approvals") {
        const value = parseWorkforceSummary(
          await workforceRequest(
            "/summaries/" + encodeURIComponent(row.id),
            identity,
            { signal: controller.signal },
          ),
        );
        if (
          controller.signal.aborted ||
          sequence.current !== n ||
          !alive.current
        )
          return;
        if (
          value.summary_id !== row.id ||
          !Number.isSafeInteger(value.version) ||
          !value.actions
        )
          throw new Error("审批摘要响应不完整。");
        setSelected(value);
      } else {
        setSelected(row);
        if (section.startsWith("grants_")) {
          const value = object(
            await workforceRequest(
              "/evidence-grants/" + encodeURIComponent(row.id) + "/receipts",
              identity,
              { signal: controller.signal },
            ),
          );
          if (!Array.isArray(value.items))
            throw new Error("核验记录响应不完整。");
          if (
            !controller.signal.aborted &&
            sequence.current === n &&
            alive.current
          )
            setReceipts(value.items.map(object));
        }
      }
    } catch (cause) {
      if (!controller.signal.aborted && sequence.current === n) {
        setSelected(null);
        setReceipts([]);
        failure(cause);
      }
    }
  }
  function simple(
    label: string,
    action: string,
    path: string,
    row: WorkforceRow,
    fixed?: Record<string, unknown>,
  ) {
    setForm({ label, action, path, version: row.version, fields: [], fixed });
  }
  function newEmployee() {
    setForm({
      label: "登记独立人员",
      action: "employee.create",
      path: "/employees",
      version: 0,
      fields: [
        textField("employee_code", "独立人员编号"),
        textField("display_name", "姓名"),
        textField("unit_id", "所属单位", { type: "select", options: units }),
      ],
    });
  }
  function bind(row: WorkforceRow) {
    setForm({
      label: "提议账号绑定",
      action: "binding.propose",
      path: "/employees/" + encodeURIComponent(row.id) + "/bindings",
      version: row.version,
      fields: [
        textField("account_id", "实际账号", {
          type: "select",
          options: members,
        }),
        textField("start_date", "绑定生效日", { type: "date" }),
        textField("end_date", "绑定截止日（含当日）", {
          type: "date",
          required: false,
        }),
        textField("timezone", "绑定日期时区", { value: "Asia/Shanghai" }),
      ],
    });
  }
  function createEvidence(row: WorkforceRow) {
    setForm({
      label: "创建私有原件容器",
      action: "evidence.create",
      path: "/evidence-records",
      version: 0,
      fixed: {
        employee_id: row.id,
        binding_id: row.binding_id,
        employee_version: row.version,
        binding_version: row.binding_version,
      },
      fields: [
        textField("title", "材料名称"),
        textField("description", "私有材料说明", {
          type: "textarea",
          required: false,
          help: "仅原件所有者可读；主管审批页不会显示这段说明。",
        }),
      ],
    });
  }
  function grant(row: WorkforceRow, material: Record<string, unknown>) {
    setForm({
      label: "授权单份材料核验",
      action: "grant.create",
      path: "/evidence-grants",
      version: 0,
      fixed: {
        record_id: row.id,
        material_id: material.id,
        source_version: row.version,
        material_version: material.version,
        purpose: "workforce.evidence.verify",
      },
      fields: [
        textField("employee_id", "独立人员标识", {
          value: String(row.employee_id ?? ""),
        }),
        textField("binding_id", "已本人确认的绑定标识", {
          value: String(row.binding_id ?? ""),
        }),
        textField("verifier_user_id", "指定实际核验人", {
          type: "select",
          options: independent,
        }),
        textField("rule_version", "双方核对规则版本"),
        textField("starts_at", "授权开始时刻", { help: isoHelp }),
        textField("expires_at", "原件读取到期时刻", { help: isoHelp }),
      ],
    });
  }
  function verify(row: WorkforceRow) {
    setForm({
      label: "记录人工核验",
      action: "evidence.verify",
      path: "/evidence-grants/" + encodeURIComponent(row.id) + "/verify",
      version: row.version,
      fields: [
        textField("result", "本人实际核对结论", {
          type: "select",
          options: [
            { id: "checked", name: "已核对" },
            { id: "insufficient", name: "材料不足" },
          ],
        }),
        textField("rule_version", "本次实际核验规则版本", {
          value: String(row.rule_version ?? ""),
        }),
      ],
    });
  }
  function publish(row: WorkforceRow, receipt: Record<string, unknown>) {
    setForm({
      label: "发布安全审批摘要",
      action: "summary.publish",
      path: "/summaries",
      version: 0,
      fixed: { grant_id: row.id, receipt_id: receipt.receipt_id },
      fields: [
        textField("employee_id", "独立人员标识", {
          value: String(row.employee_id ?? ""),
        }),
        textField("binding_id", "已确认绑定标识", {
          value: String(row.binding_id ?? ""),
        }),
        ...dateFields(),
        textField("unit", "申请计量单位", {
          type: "select",
          options: [
            { id: "hours", name: "小时" },
            { id: "days", name: "天" },
          ],
        }),
        textField("quantity", "实际申请数量", {
          help: "正十进制字符串，例如 0.5。天与小时不自动换算。",
        }),
        textField("rule_version", "人工核验规则版本", {
          value: String(receipt.rule_version ?? ""),
        }),
        textField("approver_user_ids", "独立审批主管", {
          type: "multi",
          options: independent,
        }),
        textField("availability_user_ids", "只接收忙闲的计划人员", {
          type: "multi",
          options: members,
          required: false,
        }),
        textField("release_expires_at", "摘要及忙闲使用到期时刻", {
          help: isoHelp,
        }),
      ],
    });
  }
  function summaryAction(
    row: WorkforceRow,
    action: "approve" | "reject" | "transfer",
  ) {
    const label = {
        approve: "本人批准摘要",
        reject: "本人退回摘要",
        transfer: "转交给已授权主管",
      }[action],
      allowed = Array.isArray(row.approver_user_ids)
        ? independent.filter((m) =>
            (row.approver_user_ids as unknown[]).includes(m.id),
          )
        : [];
    setForm({
      label,
      action: "summary." + action,
      path: "/summaries/" + encodeURIComponent(row.id) + "/actions",
      version: row.version,
      fixed: { process_version: row.process_version, action },
      fields: [
        textField("comment", "本人办理说明", {
          type: "textarea",
          help: "说明仅保留在本次私有办理记录；共享流程历史使用固定动作摘要。",
        }),
        ...(action === "transfer"
          ? [
              textField("target_user_id", "已授权的实际主管", {
                type: "select",
                options: allowed,
              }),
            ]
          : []),
      ],
    });
  }
  async function download(row: WorkforceRow) {
    if (mutation.current) return;
    mutation.current = true;
    setBusy(true);
    setError("");
    const n = sequence.current,
      controller = new AbortController();
    detailRead.current?.abort();
    detailRead.current = controller;
    try {
      const value = await downloadWorkforceEvidence(
        row.id,
        identity,
        controller.signal,
      );
      if (!alive.current || controller.signal.aborted || sequence.current !== n)
        return;
      const url = URL.createObjectURL(value.blob),
        a = document.createElement("a");
      a.href = url;
      a.download = "核验原件.bin";
      a.click();
      URL.revokeObjectURL(url);
      setNotice(
        "原件字节已核对 SHA-256：" +
          value.sha256 +
          "。请实际审阅后再记录人工结论。",
      );
    } catch (cause) {
      if (!controller.signal.aborted) failure(cause);
    } finally {
      mutation.current = false;
      if (alive.current) setBusy(false);
    }
  }
  return (
    <div className="wf-workbench">
      <section className="ent-panel wf-intro">
        <p className="ent-kicker">
          私有原件 → 本人授权 → 人工核验 → 安全摘要 → 真实审批
        </p>
        <h2>人员材料与审批</h2>
        <p>
          材料由本人保管。主管只读取明确分享的申请区间、数量及核验状态，计划人员只读取获授权的忙闲区间。
        </p>
        <div className="wf-buttons">
          {currentFrame.actions.register_employee && (
            <button
              type="button"
              className="ent-button primary"
              disabled={busy || !!pending}
              onClick={newEmployee}
            >
              登记独立人员
            </button>
          )}
          <button
            type="button"
            className="ent-button"
            disabled={busy || loading}
            onClick={() => void load()}
          >
            重新读取当前资料
          </button>
        </div>
      </section>
      {error && (
        <p className="ent-error" role="alert">
          {error}
        </p>
      )}
      {notice && (
        <p className="ent-note" role="status">
          {notice}
        </p>
      )}
      {pending && (
        <section className="wf-pending" aria-label="待核对原请求">
          <h3>{pending.label} · 结果待核对</h3>
          <p>
            原请求标识：<code>{pending.key}</code>
          </p>
          <p>
            仅保留当前身份的原请求标识；不在浏览器存储私有原文、材料或审批说明。
          </p>
          <button
            type="button"
            className="ent-button primary"
            disabled={busy}
            onClick={() => void recover()}
          >
            按原标识核对结果
          </button>
          <button
            type="button"
            className="ent-button"
            disabled={busy}
            onClick={() => void resolvePending()}
          >
            确认原结果或取消未提交请求
          </button>
        </section>
      )}
      {result && (
        <section className="wf-receipt" aria-label="本次办理回执">
          <h3>本次办理已核对</h3>
          {[
            "employee_id",
            "binding_id",
            "record_id",
            "grant_id",
            "receipt_id",
            "summary_id",
            "availability_grant_id",
            "id",
            "version",
            "state",
            "approval_status",
          ]
            .filter((k) => result[k] !== undefined)
            .map((k) => (
              <p key={k}>
                {
                  (
                    {
                      employee_id: "人员标识",
                      binding_id: "绑定标识",
                      record_id: "私有容器标识",
                      grant_id: "核验授权标识",
                      receipt_id: "核验记录标识",
                      summary_id: "安全摘要标识",
                      availability_grant_id: "忙闲授权标识",
                      id: "本次对象标识",
                      version: "保存版本",
                      state: "当前状态",
                      approval_status: "审批状态",
                    } as Record<string, string>
                  )[k]
                }
                ：{workforceText(result[k])}
              </p>
            ))}
          {typeof result.record_id === "string" && (
            <button
              className="ent-button"
              type="button"
              onClick={() => onOpenRecord(result.record_id as string)}
            >
              打开私有容器并上传原文件
            </button>
          )}
        </section>
      )}
      <nav className="wf-tabs" aria-label="人员工作区">
        {currentFrame.inbox_sections.map((s) => (
          <button
            type="button"
            key={s}
            aria-pressed={section === s}
            className={section === s ? "active" : ""}
            disabled={busy}
            onClick={() => {
              if (s === section) {
                void load();
                return;
              }
              clearPrivate();
              setSection(s);
            }}
          >
            {sectionLabels[s]}
          </button>
        ))}
      </nav>
      <div className="wf-layout">
        <section className="ent-panel wf-list" aria-busy={loading}>
          <h3>{sectionLabels[section]}</h3>
          <p className="ent-muted">
            仅显示当前有权读取的记录；已加载数量不代表完整总数。
          </p>
          {!page?.items.length && (
            <p>
              {loading
                ? "正在读取当前可见资料…"
                : "当前没有可见记录。先办理上游人员绑定、材料或授权，再回到这里读取。"}
            </p>
          )}
          {page?.items.map((row) => (
            <button
              className={
                "wf-row" + (selected?.id === row.id ? " selected" : "")
              }
              key={row.id}
              type="button"
              onClick={() => void select(row)}
            >
              <strong>
                {String(
                  row.display_name ??
                    row.title ??
                    (row.employee && object(row.employee).display_name) ??
                    sectionLabels[section],
                )}
              </strong>
              <span>
                {workforceText(
                  row.approval_status ??
                    row.current_evidence ??
                    row.state ??
                    "",
                )}{" "}
                · 版本 {row.version}
              </span>
              <code>{row.id}</code>
            </button>
          ))}
          {page?.has_more && (
            <button
              className="ent-button"
              type="button"
              disabled={loading || busy}
              onClick={() => void load(page.next_cursor!)}
            >
              继续读取可见记录
            </button>
          )}
        </section>
        <section className="ent-panel wf-detail" aria-label="当前人员资料">
          {selected ? (
            <>
              <h3>{sectionLabels[section]}详情</h3>
              <p className="ent-muted">
                对象标识：<code>{selected.id}</code> · 当前版本{" "}
                {selected.version}
              </p>
              {section === "employees" && (
                <>
                  <p>
                    {workforceText(selected.employee_code)} ·{" "}
                    {workforceText(selected.display_name)}
                  </p>
                  <p>
                    所属单位：
                    {units.find((u) => u.id === selected.unit_id)?.name ??
                      String(selected.unit_id)}
                  </p>
                  <p>
                    已确认绑定：
                    {selected.binding_id
                      ? String(selected.binding_id)
                      : "尚未绑定账号"}
                  </p>
                  <div className="wf-buttons">
                    {currentFrame.actions.propose_binding && (
                      <>
                        <button
                          type="button"
                          className="ent-button"
                          disabled={busy || !!pending}
                          onClick={() => bind(selected)}
                        >
                          提议账号绑定
                        </button>
                        <button
                          type="button"
                          className="ent-button"
                          disabled={busy || !!pending}
                          onClick={() =>
                            setForm({
                              label: "编辑人员资料",
                              action: "employee.edit",
                              path:
                                "/employees/" + encodeURIComponent(selected.id),
                              method: "PATCH",
                              version: selected.version,
                              fixed: { employee_code: selected.employee_code },
                              fields: [
                                textField("display_name", "姓名", {
                                  value: String(selected.display_name),
                                }),
                                textField("unit_id", "所属单位", {
                                  type: "select",
                                  value: String(selected.unit_id),
                                  options: units,
                                }),
                              ],
                            })
                          }
                        >
                          编辑人员资料
                        </button>
                      </>
                    )}
                    {selected.actions?.create_evidence && (
                      <button
                        type="button"
                        className="ent-button"
                        disabled={busy || !!pending}
                        onClick={() => createEvidence(selected)}
                      >
                        创建私有原件容器
                      </button>
                    )}
                  </div>
                </>
              )}
              {section === "bindings_pending" && (
                <>
                  <p>
                    请本人核对：
                    {workforceText(object(selected.employee).display_name)}
                  </p>
                  <p>
                    {workforceText(selected.start_date)} 至{" "}
                    {selected.end_date
                      ? workforceText(selected.end_date)
                      : "未指定截止日"}
                    （{workforceText(selected.timezone)}）
                  </p>
                  <button
                    className="ent-button primary"
                    type="button"
                    disabled={busy || !!pending}
                    onClick={() =>
                      simple(
                        "本人确认账号绑定",
                        "binding.confirm",
                        "/bindings/" +
                          encodeURIComponent(selected.id) +
                          "/confirm",
                        selected,
                      )
                    }
                  >
                    本人确认账号绑定
                  </button>
                </>
              )}
              {section === "evidence" && (
                <>
                  <p>{workforceText(selected.title)}</p>
                  <button
                    className="ent-button"
                    type="button"
                    onClick={() => onOpenRecord(selected.id)}
                  >
                    打开私有原件与文件上传
                  </button>
                  {Array.isArray(selected.materials) &&
                    selected.materials.map((raw) => {
                      const m = object(raw);
                      return (
                        <article className="wf-material" key={String(m.id)}>
                          <strong>{workforceText(m.name)}</strong>
                          <p>
                            {String(m.bytes)} 字节 · 文件版本{" "}
                            {String(m.version)}
                          </p>
                          <code>SHA-256 {String(m.sha256)}</code>
                          <button
                            className="ent-button"
                            type="button"
                            disabled={busy || !!pending}
                            onClick={() => grant(selected, m)}
                          >
                            授权此文件给指定核验人
                          </button>
                        </article>
                      );
                    })}
                </>
              )}
              {section.startsWith("grants_") && (
                <>
                  <p>用途：人工核对单份原件</p>
                  <p>
                    原件当前状态：{workforceText(selected.current_evidence)}
                  </p>
                  <p>读取授权截止：{workforceText(selected.expires_at)}</p>
                  <div className="wf-buttons">
                    {selected.actions?.download && (
                      <button
                        className="ent-button"
                        type="button"
                        disabled={busy}
                        onClick={() => void download(selected)}
                      >
                        下载原件并核对 SHA-256
                      </button>
                    )}
                    {selected.actions?.verify && (
                      <button
                        className="ent-button primary"
                        type="button"
                        disabled={busy || !!pending}
                        onClick={() => verify(selected)}
                      >
                        记录人工核验
                      </button>
                    )}
                    {selected.actions?.revoke && (
                      <button
                        className="ent-button danger"
                        type="button"
                        disabled={busy || !!pending}
                        onClick={() =>
                          simple(
                            "撤销此核验授权",
                            "grant.revoke",
                            "/evidence-grants/" +
                              encodeURIComponent(selected.id) +
                              "/revoke",
                            selected,
                          )
                        }
                      >
                        撤销此核验授权
                      </button>
                    )}
                  </div>
                  <h4>人工核验记录</h4>
                  {!receipts.length && (
                    <p>
                      当前没有可读的核验记录。需由指定核验人实际读取材料并记录结论。
                    </p>
                  )}
                  {receipts.map((r) => (
                    <article className="wf-material" key={String(r.receipt_id)}>
                      <p>
                        {workforceText(r.result)} ·{" "}
                        {workforceText(r.observed_at)}
                      </p>
                      <p>
                        核验记录：<code>{String(r.receipt_id)}</code>
                      </p>
                      <p>
                        规则：{workforceText(r.rule_version)} ·
                        人工核验不代表官方或医疗认证。
                      </p>
                      {section === "grants_sent" &&
                        r.result === "checked" &&
                        selected.current_evidence === "usable" && (
                          <button
                            className="ent-button"
                            type="button"
                            disabled={busy || !!pending}
                            onClick={() => publish(selected, r)}
                          >
                            依据此记录发布安全摘要
                          </button>
                        )}
                    </article>
                  ))}
                </>
              )}
              {(section === "summaries" || section === "approvals") && (
                <>
                  <p>
                    审批：{workforceText(selected.approval_status)} · 证明当前：
                    {workforceText(selected.current_verification)}
                  </p>
                  <dl className="wf-values">
                    {Object.entries(safeSummaryLabels).map(([key, label]) => (
                      <div key={key}>
                        <dt>{label}</dt>
                        <dd>{workforceText(object(selected.values)[key])}</dd>
                      </div>
                    ))}
                  </dl>
                  <p className="ent-note">
                    此页只显示安全摘要。私有说明和证明原文不会交给审批人；证明未知时不等于缺勤，也不会抹除历史审批。
                  </p>
                  <div className="wf-buttons">
                    {selected.actions?.submit && (
                      <button
                        className="ent-button primary"
                        type="button"
                        disabled={busy || !!pending}
                        onClick={() =>
                          setForm({
                            label: "本人提交真实审批",
                            action: "summary.submit",
                            path:
                              "/summaries/" +
                              encodeURIComponent(selected.id) +
                              "/submit",
                            version: selected.version,
                            fields: [
                              textField(
                                "definition_id",
                                "明确主管的人工审批流程",
                                {
                                  type: "select",
                                  options: currentFrame.definition_options.map(
                                    (d) => ({
                                      id: d.id,
                                      name: d.name + " · 版本 " + d.version,
                                    }),
                                  ),
                                },
                              ),
                            ],
                          })
                        }
                      >
                        本人提交真实审批
                      </button>
                    )}
                    {(["approve", "reject", "transfer"] as const)
                      .filter((a) => selected.actions?.[a])
                      .map((a) => (
                        <button
                          key={a}
                          type="button"
                          className="ent-button"
                          disabled={busy || !!pending}
                          onClick={() => summaryAction(selected, a)}
                        >
                          {
                            {
                              approve: "本人批准摘要",
                              reject: "本人退回摘要",
                              transfer: "转交给已授权主管",
                            }[a]
                          }
                        </button>
                      ))}
                    {selected.actions?.revoke && (
                      <button
                        className="ent-button danger"
                        type="button"
                        disabled={busy || !!pending}
                        onClick={() =>
                          simple(
                            "撤销摘要后续使用",
                            "summary.revoke",
                            "/summaries/" +
                              encodeURIComponent(selected.id) +
                              "/revoke",
                            selected,
                          )
                        }
                      >
                        撤销摘要后续使用
                      </button>
                    )}
                    {selected.availability_grant_state === "active" &&
                      typeof selected.availability_grant_id === "string" && (
                        <button
                          className="ent-button"
                          type="button"
                          disabled={busy || !!pending}
                          onClick={() =>
                            simple(
                              "撤销忙闲后续使用",
                              "availability.revoke",
                              "/availability-grants/" +
                                encodeURIComponent(
                                  String(selected.availability_grant_id),
                                ) +
                                "/revoke",
                              {
                                id: String(selected.availability_grant_id),
                                version: Number(
                                  selected.availability_grant_version,
                                ),
                              },
                            )
                          }
                        >
                          撤销忙闲后续使用
                        </button>
                      )}
                  </div>
                  {selected.actions?.submit &&
                    !currentFrame.definition_options.length && (
                      <p className="ent-warning">
                        尚无适用人工流程，请在流程中心创建明确独立主管的人员摘要审批流程后重新读取。
                      </p>
                    )}
                </>
              )}
            </>
          ) : (
            <p>选择左侧可见记录，核对来源、当前权限并办理。</p>
          )}
          {form && (
            <WorkforceForm
              key={form.action + form.path + form.version}
              spec={form}
              busy={busy || !!pending}
              onSend={send}
              onCancel={() => setForm(null)}
            />
          )}
        </section>
      </div>
      <WorkforceAvailability identity={identity} onFailure={failure} />
    </div>
  );
}
