import type { ReactNode } from "react";
import { FileSearch, Hexagon, X } from "lucide-react";
import { Modal } from "../assistant/components";
import { checkLabel, stamp, statusLabel, text, title } from "./model";
import type { Row } from "./model";

export { Modal };
export function Status({ value }: { value: unknown }) { return <span className={`sc-status sc-status-${String(value || "unknown")}`}><i />{statusLabel(value)}</span>; }
export function Empty({ title: heading, children, action }: { title: string; children?: ReactNode; action?: ReactNode }) {
  return <div className="sc-empty"><Hexagon size={33} strokeWidth={1.2} /><h3>{heading}</h3>{children && <p>{children}</p>}{action}</div>;
}
export function Heading({ title: heading, description, children }: { title: string; description?: string; children?: ReactNode }) { return <div className="sc-heading"><div><h2>{heading}</h2>{description && <p>{description}</p>}</div>{children && <div className="sc-actions">{children}</div>}</div>; }
export function Panel({ title: heading, children, extra }: { title: string; children: ReactNode; extra?: ReactNode }) { return <section className="sc-panel"><header><h3>{heading}</h3>{extra}</header>{children}</section>; }
export function Data({ row, omit = [] }: { row: Row; omit?: string[] }) {
  const labels: Record<string, string> = { id: "编号", name: "名称", title: "标题", description: "说明", status: "状态", classification: "证据等级", severity: "严重程度", run_id: "运行编号", project_id: "项目编号", asset_id: "资产编号", task_id: "蜂巢任务", check_id: "检查", evidence_ids: "关联证据", finding_ids: "关联问题", evidence_type: "证据类型", asset_type: "资产类型", sha256: "SHA-256", digest: "内容摘要", hash: "内容摘要", url: "URL", canonical_url: "规范 URL", source: "来源", discovery_source: "发现来源", environment: "测试环境", grant_id: "执行授权", provider_id: "模型连接", execution: "执行方式", checks: "允许检查", assets: "资产编号", verification: "独立验证回执", verification_status: "验证状态", root_task_id: "根任务", generation: "执行代际", receipt_id: "检查回执", metrics: "实际度量", created_at: "创建时间", updated_at: "更新时间", version: "版本", error: "错误原因", summary: "摘要", request: "请求", response: "响应", method: "方法", status_code: "响应码", content_type: "内容类型", size: "大小", scope_status: "范围状态", outcome: "结果", reason: "原因", worker_id: "工蜂", operation_id: "操作编号" };
  return <dl className="sc-data">{Object.entries(row).filter(([key, value]) => !omit.includes(key) && value !== undefined && !["tenant_id", "owner_id", "user_id"].includes(key)).map(([key, value]) => <div key={key}><dt>{labels[key] || key}</dt><dd>{["created_at", "updated_at"].includes(key) ? stamp(value) : ["status", "classification", "severity", "scope_status"].includes(key) ? <Status value={value} /> : key === "check_id" ? checkLabel(value) : typeof value === "object" && value !== null ? <pre>{JSON.stringify(value, null, 2)}</pre> : text(value)}</dd></div>)}</dl>;
}
export function Detail({ title: heading, children, close }: { title: string; children: ReactNode; close: () => void }) { return <aside className="sc-detail" aria-label={heading}><header><div><FileSearch size={17} /><h3>{heading}</h3></div><button aria-label="关闭详情" onClick={close}><X size={17} /></button></header>{children}</aside>; }
export function RecordButton({ row, onClick, children }: { row: Row; onClick: () => void; children?: ReactNode }) { return <button className="sc-record" onClick={onClick}><span><strong>{title(row)}</strong>{children || <small>{text(row.description || row.id)}</small>}</span><Status value={row.status || row.classification || "unknown"} /></button>; }
export function Notice({ children, error = false }: { children: ReactNode; error?: boolean }) { return <div className={`sc-notice${error ? " sc-error" : ""}`} role={error ? "alert" : undefined}>{children}</div>; }
