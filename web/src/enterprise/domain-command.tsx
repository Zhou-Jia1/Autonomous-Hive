import { useEffect, useRef, useState } from "react";
import { enterprise, RequestError } from "./api";
import type { User } from "./api";
import { assertSafeFinanceCommand, containsFinanceSecret } from "./finance-request-policy";
import { restoreSupplierCommand } from "./supplier-command-model";

export interface DomainCommand {
  record_id: string;
  action: string;
  path: string;
  status_path: string;
  body: Record<string, unknown> & { idempotency_key: string };
}
export function domainStorageKey(user: User, domain: string, recordId: string) {
  return `hive:${domain}:${user.tenant_id}:${user.user_id}:${recordId}`;
}
export const domainCommandChanged = "hive:domain-command-change";
export function restoreDomainCommand(
  raw: string | null,
  recordId: string,
  prefix: string,
): DomainCommand | null {
  if (!raw) return null;
  if(prefix==='/supplier-governance')return restoreSupplierCommand(raw,recordId);
  try {
    let item = JSON.parse(raw) as DomainCommand;
    const purpose = prefix === "/procurement-settlement/purpose-corrections";
    const finance = prefix === "/procurement-settlement" || purpose;
    if(purpose&&typeof item.status_path==="string"&&item.status_path.split("?")[0]===`${prefix}/status`&&typeof item.action==="string"){
      const params=new URLSearchParams(item.status_path.split("?")[1]);
      if(!params.has("action")){params.set("action",item.action);item={...item,status_path:`${prefix}/status?${params}`};}
    }
    if (prefix === "/procurement" && !item.record_id && typeof item.action === "string" && ["reserve", "release", "post"].includes(item.action) && item.body?.idempotency_key) {
      const expected = item.action === "post" ? `/procurement/receipts/${encodeURIComponent(recordId)}/post` : `/procurement/${encodeURIComponent(recordId)}/${item.action}`;
      if (item.path !== expected || Object.keys(item.body).some((key) => !["version", "idempotency_key", "budget_record_id", "reason"].includes(key))) return null;
      item = makeDomainCommand(prefix, recordId, item.action, item.path, item.body, item.body.idempotency_key);
    }
    const routes: Record<string, Record<string, RegExp>> = {
      "/procurement-settlement/purpose-corrections": {
        purpose_correction_create: /^\/procurement-settlement\/purpose-corrections$/,
        purpose_correction_apply: /^\/procurement-settlement\/purpose-corrections\/[^/?#]+\/apply$/,
      },
      "/procurement-settlement": {
        buyer_create: /^\/procurement-settlement\/buyer-profiles$/, buyer_apply: /^\/procurement-settlement\/buyer-profiles\/[^/?#]+\/apply$/,
        supplier_profile_create: /^\/procurement-settlement\/supplier-profiles$/, supplier_profile_apply: /^\/procurement-settlement\/supplier-profiles\/[^/?#]+\/apply$/,
        account_create: /^\/procurement-settlement\/accounts$/, account_apply: /^\/procurement-settlement\/accounts\/[^/?#]+\/apply$/,
        invoice_create: /^\/procurement-settlement\/invoices$/, invoice_register: /^\/procurement-settlement\/invoices\/[^/?#]+\/register$/,
        invoice_match_create: /^\/procurement-settlement\/invoice-matches$/, invoice_match_apply: /^\/procurement-settlement\/invoice-matches\/[^/?#]+\/apply$/,
        legacy_link_create: /^\/procurement-settlement\/legacy-links$/, legacy_link_apply: /^\/procurement-settlement\/legacy-links\/[^/?#]+\/apply$/,
        capacity_create: /^\/procurement-settlement\/invoice-capacities$/, capacity_apply: /^\/procurement-settlement\/invoice-capacities\/[^/?#]+\/apply$/,
        invoice_correction_create: /^\/procurement-settlement\/invoice-corrections$/, invoice_correction_apply: /^\/procurement-settlement\/invoice-corrections\/[^/?#]+\/apply$/,
        schedule_create: /^\/procurement-settlement\/schedules$/, schedule_apply: /^\/procurement-settlement\/schedules\/[^/?#]+\/apply$/,
        payment_request_create: /^\/procurement-settlement\/payment-requests$/, payment_request_apply: /^\/procurement-settlement\/payment-requests\/[^/?#]+\/apply$/,
        manual_payment_create: /^\/procurement-settlement\/manual-payments$/, manual_payment_apply: /^\/procurement-settlement\/manual-payments\/[^/?#]+\/apply$/,
        settlement_create: /^\/procurement-settlement\/settlements$/, settlement_apply: /^\/procurement-settlement\/settlements\/[^/?#]+\/apply$/,
        payment_correction_create: /^\/procurement-settlement\/corrections$/, payment_correction_apply: /^\/procurement-settlement\/corrections\/[^/?#]+\/apply$/,
        execution_observation_create: /^\/procurement-settlement\/execution-observations$/, execution_observation_apply: /^\/procurement-settlement\/execution-observations\/[^/?#]+\/apply$/,
        advance_create: /^\/procurement-settlement\/advances$/, advance_apply: /^\/procurement-settlement\/advances\/[^/?#]+\/apply$/,
        advance_transfer_create: /^\/procurement-settlement\/advance-transfers$/, advance_transfer_apply: /^\/procurement-settlement\/advance-transfers\/[^/?#]+\/apply$/,
        payment_case_assign: /^\/procurement-settlement\/payment-cases\/[^/?#]+\/actions$/, payment_case_close: /^\/procurement-settlement\/payment-cases\/[^/?#]+\/actions$/, payment_case_reopen: /^\/procurement-settlement\/payment-cases\/[^/?#]+\/actions$/,
        economic_transition_create: /^\/procurement-settlement\/economic-transitions$/, economic_transition_apply: /^\/procurement-settlement\/economic-transitions\/[^/?#]+\/apply$/,
      },
      "/reconciliation": {
        submit: /^\/reconciliation\/receipts$/,
        scan: /^\/reconciliation\/scan$/,
        action: /^\/reconciliation\/cases\/[^/?#]+\/actions$/,
      },
      "/project-costs": {
        activate: /^\/project-costs\/baselines\/[^/?#]+\/activate$/,
        expense:
          /^\/project-costs\/projects\/[^/?#]+\/expenses\/[^/?#]+\/post$/,
        time: /^\/project-costs\/projects\/[^/?#]+\/times\/[^/?#]+\/post$/,
        reverse: /^\/project-costs\/entries\/[^/?#]+\/reverse$/,
      },
      "/record-create": { create: /^\/records$/ },
      "/project-execution": {
        create_plan: /^\/project-execution\/plans$/,
        publish: /^\/project-execution\/plans\/[^/?#]+\/publish$/,
        capacity: /^\/project-execution\/capacity$/,
        work: /^\/project-execution\/work-items\/[^/?#]+\/actions$/,
        issue_create: /^\/project-execution\/issues$/,
        issue_action: /^\/project-execution\/issues\/[^/?#]+\/actions$/,
        create_change: /^\/project-execution\/changes$/,
        create_closeout: /^\/project-execution\/closeouts$/,
        handoff_accept: /^\/project-execution\/closeouts\/[^/?#]+\/accept$/,
        close: /^\/project-execution\/closeouts\/[^/?#]+\/close$/,
        handoff_complete: /^\/project-execution\/handoffs\/[^/?#]+\/actions$/,
      },
      "/project-reviews": {
        review_create: /^\/project-reviews$/,
        review_ack: /^\/project-reviews\/[^/?#]+\/acknowledgements$/,
        review_apply: /^\/project-reviews\/[^/?#]+\/apply$/,
      },
      "/procurement-sourcing": {
        order_create: /^\/procurement-sourcing\/orders$/,
        order_issue: /^\/procurement-sourcing\/orders\/[^/?#]+\/issue$/,
        order_map: /^\/procurement-sourcing\/orders\/[^/?#]+\/external-mapping$/,
      },
      "/procurement-planning": {
        plan_create: /^\/procurement-planning\/plans$/,
        plan_apply: /^\/procurement-planning\/plans\/[^/?#]+\/apply$/,
        lot_order_create: /^\/procurement-planning\/lot-orders$/,
        lot_order_issue: /^\/procurement-planning\/lot-orders\/[^/?#]+\/issue$/,
        receipt_prepare: /^\/procurement-planning\/receipt-batches$/,
        receipt_post: /^\/procurement-planning\/receipt-batches\/[^/?#]+\/post$/,
      },
      "/procurement-operations": {
        return_create: /^\/procurement-operations\/returns$/,
        return_confirm: /^\/procurement-operations\/returns\/[^/?#]+\/confirm$/,
        change_create: /^\/procurement-operations\/changes$/,
        change_apply: /^\/procurement-operations\/changes\/[^/?#]+\/apply$/,
        adjustment_create: /^\/procurement-operations\/cost-adjustments$/,
        adjustment_apply: /^\/procurement-operations\/cost-adjustments\/[^/?#]+\/apply$/,
        adjustment_reverse: /^\/procurement-operations\/cost-adjustments\/[^/?#]+\/reverse$/,
      },
      "/procurement": {
        reserve: /^\/procurement\/[^/?#]+\/reserve$/,
        release: /^\/procurement\/[^/?#]+\/release$/,
        post: /^\/procurement\/receipts\/[^/?#]+\/post$/,
      },
    };
    return item.record_id === recordId &&
      typeof item.action === "string" &&
      typeof item.path === "string" &&
      (item.path.startsWith(`${prefix}/`) ||
        (purpose && item.path === prefix) ||
        (prefix === "/project-reviews" && item.path === prefix) ||
        (prefix === "/record-create" && item.path === "/records")) &&
      !!routes[prefix]?.[item.action]?.test(item.path) &&
      (!finance || !containsFinanceSecret(item.body)) &&
      (finance && item.action.endsWith("_create")
        ? !containsFinanceSecret(item.body) && typeof item.body?.reason === "string" && !!item.body.reason.trim() && (!purpose || (item.body.anchor_id === recordId && Number.isInteger(item.body.version) && (item.body.version as number) > 0 && typeof item.body.expected_state_digest === "string" && !!item.body.expected_state_digest && Array.isArray(item.body.targets) && item.body.targets.length > 0))
        : prefix === "/project-execution" && item.action === "capacity"
        ? typeof item.body?.member_id === "string" &&
          Array.isArray(item.body?.days) &&
          item.body.days.length > 0 &&
          item.body.days.every(
            (day: { version?: unknown }) =>
              Number.isInteger(day?.version) && (day.version as number) >= 0,
          )
        : item.action === "scan"
          ? item.body?.record_id === recordId
          : item.action === "create"
            ? ["project_baseline", "project_time_entry", "purchase_receipt"].includes(
                String(item.body?.object_key),
              )
            : Number.isInteger(item.body?.version) &&
              (item.body.version as number) > 0) &&
      !/[?#]/.test(item.path) &&
      typeof item.status_path === "string" &&
      item.status_path.startsWith(
        purpose ? `${prefix}/status?` : prefix === "/record-create"
          ? "/record-create-status?"
          : `${prefix}/command-status?`,
      ) &&
      typeof item.body?.idempotency_key === "string" &&
      !!item.body.idempotency_key &&
      new URLSearchParams(item.status_path.split("?")[1]).get(
        "idempotency_key",
      ) === item.body.idempotency_key &&
      new URLSearchParams(item.status_path.split("?")[1]).get(purpose ? "anchor" : "record_id") ===
        recordId &&
      new URLSearchParams(item.status_path.split("?")[1]).get("action") ===
        item.action
      ? item
      : null;
  } catch {
    return null;
  }
}
export function makeDomainCommand(
  prefix: string,
  recordId: string,
  action: string,
  path: string,
  body: Record<string, unknown>,
  key: string = crypto.randomUUID(),
): DomainCommand {
  if (prefix === "/procurement-settlement" || prefix === "/procurement-settlement/purpose-corrections") assertSafeFinanceCommand(body);
  const query = new URLSearchParams({
    record_id: recordId,
    action,
    idempotency_key: key,
  });
  return {
    record_id: recordId,
    action,
    path,
    status_path: prefix === "/procurement-settlement/purpose-corrections" ? `${prefix}/status?${new URLSearchParams({anchor:recordId,idempotency_key:key,action})}` : `${prefix === "/record-create" ? "/record-create-status" : `${prefix}/command-status`}?${query}`,
    body: { ...body, idempotency_key: key },
  };
}
export function commandCanRelease(status: number, found: boolean | undefined) {
  return [409, 422].includes(status) && found === false;
}
export function domainStatusPath(command: DomainCommand, recordId?: string) {
  if (!recordId) return command.status_path;
  const [path, query] = command.status_path.split("?");
  const params = new URLSearchParams(query);
  params.set(path === "/procurement-settlement/purpose-corrections/status" || path === '/supplier-governance/command-status' ? "anchor" : "record_id", recordId);
  return `${path}?${params}`;
}
/** Dedicated purpose status already is the result envelope; legacy status wraps it. */
export function domainStatusResult(command:DomainCommand,status:{result?:unknown;[key:string]:unknown}):unknown {
  return command.path === "/procurement-settlement/purpose-corrections" || command.path.startsWith("/procurement-settlement/purpose-corrections/") || command.path.startsWith('/supplier-governance/') ? status : status.result || status;
}
/** Report a current scope denial without changing or cancelling the saved command. */
export function notifyDomainAccessLost(cause:unknown,onAccessLost?:((cause:RequestError)=>void)):boolean {
  if(!onAccessLost||!(cause instanceof RequestError)||![401,403].includes(cause.status))return false;
  onAccessLost(cause);return true;
}

export function useDomainCommand(
  user: User,
  domain: string,
  recordId: string,
  prefix: string,
  reload: () => Promise<void>,
  onResult?: (result: unknown) => void,
  statusRecordId?: string,
  validateResult?: (command: DomainCommand, result: unknown) => boolean,
  onAccessLost?: (cause: RequestError) => void,
) {
  const storageKey = domainStorageKey(user, domain, recordId);
  const identity = useRef(storageKey);
  identity.current = storageKey;
  const mounted = useRef(true);
  useEffect(() => { mounted.current = true; return () => { mounted.current = false; }; }, []);
  const isCurrent = () => mounted.current && identity.current === storageKey;
  const [pending, setPending] = useState<DomainCommand | null>(() => {
    try {
      return restoreDomainCommand(
        sessionStorage.getItem(storageKey),
        recordId,
        prefix,
      );
    } catch {
      return null;
    }
  });
  const [busy, setBusy] = useState(false);
  const guard = useRef(false);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [rejected, setRejected] = useState(false);
  useEffect(() => {
    const sync = () => {
      try {
        const next = restoreDomainCommand(
          sessionStorage.getItem(storageKey),
          recordId,
          prefix,
        );
        setPending(next);
        if (!next) setRejected(false);
      } catch {
        /* Storage access cannot establish that a pending command did not commit. */
      }
    };
    window.addEventListener(domainCommandChanged, sync);
    return () => window.removeEventListener(domainCommandChanged, sync);
  }, [storageKey, recordId, prefix]);
  function save(command: DomainCommand | null) {
    if (command) sessionStorage.setItem(storageKey, JSON.stringify(command));
    else sessionStorage.removeItem(storageKey);
    setPending(command);
    window.dispatchEvent(new Event(domainCommandChanged));
  }
  async function refresh() {
    if (!isCurrent()) return false;
    try {
      await reload();
      return isCurrent();
    } catch (cause) {
      if(isCurrent())notifyDomainAccessLost(cause,onAccessLost);
      setError(
        `当前事实无法重新读取：${(cause as Error).message}。未授权金额与来源已隐藏；请保留仍待核对的原请求。`,
      );
      return false;
    }
  }
  function statusPath(command: DomainCommand) {
    return domainStatusPath(command, statusRecordId);
  }
  async function check() {
    if (guard.current || !pending) return;
    guard.current = true;
    setBusy(true);
    setError("");
    try {
      const status = await enterprise<{
        found: boolean;
        record?: unknown;
        result?: unknown;
      }>(statusPath(pending));
      if (!isCurrent()) return;
      if (status.found) {
        if (validateResult && !validateResult(pending, domainStatusResult(pending,status)))
          throw new Error("响应事实不完整，原命令结果仍未知。");
        save(null);
        setRejected(false);
        const refreshed = await refresh();
        if (!isCurrent()) return;
        setNotice(
          refreshed
            ? "原命令已保存，已重新读取当前事实。"
            : "原命令已保存；当前事实仍需重新读取。",
        );
        onResult?.(status.record || status.result);
      } else {
        setNotice("尚未找到原命令，继续保留完整请求与原标识。");
        await refresh();
      }
    } catch (cause) {
      if (!isCurrent()) return;
      setError(`原结果仍未知：${(cause as Error).message}`);
      if(notifyDomainAccessLost(cause,onAccessLost))return;
      await refresh();
    } finally {
      guard.current = false;
      setBusy(false);
    }
  }
  async function execute(command: DomainCommand) {
    if (
      guard.current ||
      (pending && pending.body.idempotency_key !== command.body.idempotency_key)
    )
      return;
    guard.current = true;
    setBusy(true);
    setError("");
    setNotice("");
    setRejected(false);
    try {
      save(command);
    } catch {
      setError("无法保存原始请求，本次尚未提交。请允许会话存储后重试。");
      guard.current = false;
      setBusy(false);
      return;
    }
    try {
      const result = await enterprise(command.path, {
        method: "POST",
        body: JSON.stringify(command.body),
      });
      if (!isCurrent()) return;
      if (validateResult && !validateResult(command, result))
        throw new Error("响应事实不完整，原命令结果仍未知。");
      save(null);
      const refreshed = await refresh();
      if (!isCurrent()) return;
      setNotice(
        refreshed
          ? "操作已保存，当前事实与业务版本已刷新。"
          : "操作已保存；当前事实仍需重新读取。",
      );
      onResult?.(result);
      return result;
    } catch (cause) {
      if (!isCurrent()) return;
      if(notifyDomainAccessLost(cause,onAccessLost)){setError(`当前来源权限不足，原操作、版本及标识已保留：${(cause as Error).message}`);return;}
      if (cause instanceof RequestError && [409, 422].includes(cause.status)) {
        try {
          const status = await enterprise<{
            found: boolean;
            record?: unknown;
            result?: unknown;
          }>(statusPath(command));
          if (!isCurrent()) return;
          if (status.found) {
            if (
              validateResult &&
              !validateResult(command, domainStatusResult(command,status))
            )
              throw new Error("响应事实不完整，原命令结果仍未知。");
            save(null);
            await refresh();
            if (!isCurrent()) return;
            setNotice("原命令已保存，已核对结果。");
            onResult?.(status.record || status.result);
            return;
          }
          setRejected(commandCanRelease(cause.status, status.found));
        } catch (statusCause) {
          if(isCurrent()&&notifyDomainAccessLost(statusCause,onAccessLost))return;
          /* A failed status request cannot establish that a command did not commit. */
        }
      }
      setError(
        `结果尚需核对：${(cause as Error).message}。原操作、版本及标识已保留；网络失败不代表未提交。`,
      );
      await refresh();
    } finally {
      guard.current = false;
      setBusy(false);
    }
  }
  return {
    pending,
    busy,
    error,
    notice,
    rejected,
    execute,
    check,
    setError,
    release: () => {
      if (rejected && !guard.current) {
        save(null);
        setRejected(false);
        setNotice("服务端已明确拒绝且未找到原命令，可使用最新事实重新填写。");
      }
    },
  };
}
export function DomainCommandStatus({
  command,
}: {
  command: ReturnType<typeof useDomainCommand>;
}) {
  return (
    <>
      {command.error && (
        <p className="ent-error" role="alert">
          {command.error}
        </p>
      )}
      {command.notice && (
        <p className="ent-note" role="status">
          {command.notice}
        </p>
      )}
      {command.pending && (
        <div className="ent-note">
          <strong>有原请求等待核对</strong>
          <p>
            原操作：
            {{
              submit: "登记来源候选",
              scan: "核对逾期",
              action: "处理对账工作",
              activate: "启用批准基线",
              expense: "登记费用成本",
              time: "登记工时成本",
              reverse: "冲销成本",
              create: "创建来源草稿",
              create_plan: "创建工作包计划草稿",
              publish: "发布批准计划",
              capacity: "更新成员日容量",
              work: "更新工作包执行",
              issue_create: "登记项目风险或问题",
              issue_action: "处理项目风险或问题",
              create_change: "创建变更审批来源",
              create_closeout: "创建结项审批来源",
              handoff_accept: "确认接收剩余事项",
              close: "应用批准结项",
              handoff_complete: "完成接收事项",
              review_create: "创建项目闭档复核草稿",
              review_ack: "本人确认新接收事项",
              review_apply: "应用批准的项目闭档复核",
              return_create: "创建退货审批草稿",
              return_confirm: "本人确认实际退回",
              change_create: "创建采购变更审批草稿",
              change_apply: "应用批准采购变更",
              adjustment_create: "创建退货成本贷项草稿",
              adjustment_apply: "应用批准成本贷项",
              adjustment_reverse: "撤销成本贷项",
              reserve: "占用采购预算",
              plan_create: "创建需求分配审批来源",
              plan_apply: "应用批准份额与覆盖处置",
              lot_order_create: "创建批次订单审批来源",
              lot_order_issue: "发行批次多行订单",
              receipt_prepare: "准备逐原需求验收草稿",
              receipt_post: "原子登记批次全部验收",
              release: "释放采购预算",
              post: "登记实际验收或补验",
              supplier_governance_create: "生成供应商治理审批来源",
              supplier_governance_apply: "应用当前已批准供应商治理来源",
              supplier_governance_case_action: "处理实际供应商治理事项",
              purpose_correction_create: "生成用途更正审批来源",
              purpose_correction_apply: "应用批准的用途更正与原额度恢复",
            }[command.pending.action] || "原登记操作"}{" "}
            {!command.pending.action.startsWith("purpose_correction_") && !command.pending.action.startsWith("supplier_governance_") && <>· 原标识 <code>{command.pending.body.idempotency_key}</code></>}
          </p>
          <div className="revenue-entry-actions">
            <button
              className="ent-button"
              disabled={command.busy}
              onClick={() => void command.check()}
            >
              核对原结果
            </button>
            <button
              className="ent-button"
              disabled={command.busy}
              onClick={() => void command.execute(command.pending!)}
            >
              按原完整请求重试
            </button>
            {command.rejected && (
              <button
                className="ent-button"
                disabled={command.busy}
                onClick={command.release}
              >
                清除已明确拒绝的请求
              </button>
            )}
          </div>
        </div>
      )}
    </>
  );
}
