import { lazy, StrictMode, useEffect, useRef, useState } from "react";
import { DeferredSection } from "../zh/components/DeferredSection";
import { createRoot } from "react-dom/client";
import type { FormEvent, ReactNode } from "react";
import {
  Activity,
  ArrowLeft,
  ArrowUpRight,
  Boxes,
  Building2,
  CheckCheck,
  ChevronRight,
  FileText,
  Hexagon,
  LayoutDashboard,
  LogOut,
  Plus,
  RefreshCw,
  Search,
  Settings2,
  ShieldCheck,
  Users,
  Workflow,
  X,
} from "lucide-react";
import {
  create,
  dateLabel,
  displayValue,
  enterprise,
  formValues,
  isActiveGrant,
  listItems,
  patch,
  request,
  RequestError,
  statusLabel,
} from "./api";
import type {
  AppDefinition,
  Assignment,
  BusinessRecord,
  Catalog,
  FieldDefinition,
  Grant,
  Member,
  Organization,
  ProcessDefinition,
  ProcessInstance,
  Provider,
  RecordPage,
  Overview,
  Schema,
  User,
  RecordAccess,
} from "./api";
import { BusinessFields } from "./BusinessFields";
import { BusinessRecordHeading } from "./BusinessRecordHeading";
import { BusinessMaterialsPanel } from "./BusinessMaterialsPanel";
import { FulfillmentInbox } from "./FulfillmentPanel";
import { ReconciliationInbox } from "./ReconciliationPanel";
import { ProcurementSourcingFields } from "./ProcurementSourcingFields";
import { ProcurementSourcingPendingTray } from "./ProcurementSourcingPendingTray";
import { ProcurementPlanningPendingTray } from "./ProcurementPlanningPendingTray";
import { planningSources } from "./procurement-planning-model";
import { financeSources } from "./procurement-finance-model";
import { ProcurementFinancePendingTray } from "./ProcurementFinancePendingTray";
import { ProcurementFinanceSourceValue } from "./ProcurementFinanceSourceValue";
import { createSnapshotReadScope, currentRecordUpdate, readEnterpriseSnapshot } from "./enterprise-refresh";
import { sourcingGeneratedKinds } from "./procurement-sourcing-model";
import { ProcurementOperationsPendingTray } from "./ProcurementOperationsPendingTray";
import { operationSourceKinds } from "./procurement-operations-model";
import { ProjectReviewPendingTray } from "./ProjectReviewPendingTray";
import { ProcessTransfer } from "./ProcessTransfer";
import { canHandleApproval } from "./process-transfer";
import { PermissionPanel } from "./PermissionPanel";
import { LifecyclePanel } from "./LifecyclePanel";
import { MemberStatusPanel } from "./MemberStatusPanel";
import { activeMemberOptions, memberEnabled } from "./member-status-model";
import { editableSchema, permitted, writableValues } from "./permission-model";
import { hasDomainLocks } from "./procurement-model";
import { editingSchema } from "./record-model";
import { readSupplierAwareBusinessRecord, supplierEvidenceScope } from "./supplier-evidence-scope";
import { clearBridgeCommand } from "./tool-bridge-model";
import { SupplierSourceValue } from "./SupplierEvidence";
import { SupplierPendingTray } from "./SupplierPendingTray";
import { supplierSources } from "./supplier-governance-types";
import { SupplierProcessContext } from "./SupplierProcessSnapshot";
import { ProcessHistoryPanel } from "./ProcessHistoryPanel";
import { notifyWorkSourceAccess } from "./work-center-model";
import "./style.css";

const SupplierWorkbench = lazy(async () => ({ default: (await import("./SupplierWorkbench")).SupplierWorkbench }));
const WorkforceWorkbench = lazy(async () => ({ default: (await import("./WorkforceWorkbench")).WorkforceWorkbench }));
const ToolBridgePanel = lazy(async () => ({ default: (await import("./ToolBridgePanel")).ToolBridgePanel }));
const WorkViewsEntry = lazy(async () => ({ default: (await import("./WorkViewsEntry")).WorkViewsEntry }));
const FlowDesigner = lazy(async () => ({ default: (await import("./FlowDesigner")).FlowDesigner }));
const StartProcess = lazy(async () => ({ default: (await import("./StartProcess")).StartProcess }));
const RecordMigration = lazy(async () => ({ default: (await import("./RecordMigration")).RecordMigration }));
const SchemaDesigner = lazy(async () => ({ default: (await import("./SchemaDesigner")).SchemaDesigner }));
const RecordOperations = lazy(async () => ({ default: (await import("./RecordOperations")).RecordOperations }));

type Page =
  "overview" | "apps" | "records" | "inbox" | "processes" | "organization" | "permissions" | "suppliers" | "tool-bridge" | "work-center" | "workforce";
type Editor =
  | { type: "record"; record?: BusinessRecord }
  | { type: "start"; record: BusinessRecord }
  | { type: "definition" }
  | { type: "schema" }
  | { type: "migrate"; record: BusinessRecord; target: Schema }
  | null;
interface Snapshot {
  catalog: Catalog;
  schemas: Schema[];
  records: BusinessRecord[];
  processes: ProcessInstance[];
  definitions: ProcessDefinition[];
  inbox: ProcessInstance[];
  organization: Organization;
  grants: Grant[];
  providers: Provider[];
  recordTotal: number;
  overview: Overview;
}
const EMPTY: Snapshot = {
  catalog: { apps: [], schemas: [] },
  schemas: [],
  records: [],
  processes: [],
  definitions: [],
  inbox: [],
  organization: { units: [], positions: [], assignments: [], members: [] },
  grants: [],
  providers: [],
  recordTotal: 0,
  overview: {
    installed_apps: 0,
    business_records: 0,
    record_statuses: {},
    object_counts: {},
  },
};
const navigation = [
  { id: "work-center", label: "事项与通知", icon: CheckCheck },
  { id: "workforce", label: "人员材料与审批", icon: Users },
  { id: "tool-bridge", label: "AI 业务工作台", icon: Workflow },
  { id: "suppliers", label: "供应商工作台", icon: Users },
  { id: "overview", label: "工作概览", icon: LayoutDashboard },
  { id: "apps", label: "业务应用", icon: Boxes },
  { id: "records", label: "业务记录", icon: FileText },
  { id: "inbox", label: "我的待办", icon: CheckCheck },
  { id: "processes", label: "流程中心", icon: Workflow },
  { id: "organization", label: "组织与岗位", icon: Building2 },
  { id: "permissions", label: "业务权限", icon: ShieldCheck },
] as const;

function Empty({ children }: { children: ReactNode }) {
  return <div className="ent-empty">{children}</div>;
}
function Status({ status }: { status: string }) {
  return (
    <span className={`ent-status ent-status-${status}`}>
      {statusLabel(status)}
    </span>
  );
}
function ErrorText({ error }: { error: string }) {
  return error ? (
    <div className="ent-error" role="alert">
      {error}
    </div>
  ) : null;
}
function Dialog({
  title,
  onClose,
  children,
}: {
  title: string;
  onClose: () => void;
  children: ReactNode;
}) {
  useEffect(() => {
    const listener = (event: KeyboardEvent) => {
      if (event.key === "Escape") onClose();
    };
    document.addEventListener("keydown", listener);
    return () => document.removeEventListener("keydown", listener);
  }, [onClose]);
  return (
    <div
      className="ent-overlay"
      onClick={(event) => {
        if (event.target === event.currentTarget) onClose();
      }}
    >
      <section
        className="ent-dialog"
        role="dialog"
        aria-modal="true"
        aria-label={title}
      >
        <header>
          <h2>{title}</h2>
          <button className="ent-icon" aria-label="关闭" onClick={onClose}>
            <X size={20} />
          </button>
        </header>
        <div className="ent-dialog-body">{children}</div>
      </section>
    </div>
  );
}

function Login({ onLogin }: { onLogin: (user: User) => void }) {
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  async function submit(event: FormEvent) {
    event.preventDefault();
    setBusy(true);
    setError("");
    try {
      onLogin(
        await request<User>("/auth/login", {
          method: "POST",
          body: JSON.stringify({ email, password }),
        }),
      );
    } catch (cause) {
      setError((cause as Error).message);
    } finally {
      setBusy(false);
    }
  }
  return (
    <main className="ent-login">
      <section>
        <div className="ent-brand">
          <Hexagon /> HIVE <span>企业协同</span>
        </div>
        <p className="ent-kicker">业务与智能执行，在同一个工作空间</p>
        <h1>继续你的工作。</h1>
        <p>
          使用现有蜂巢账号登录，业务记录、流程和成果沿用当前团队的访问范围。
        </p>
        <form onSubmit={submit}>
          <label>
            邮箱
            <input
              type="email"
              autoComplete="username"
              required
              value={email}
              onChange={(event) => setEmail(event.target.value)}
            />
          </label>
          <label>
            密码
            <input
              type="password"
              autoComplete="current-password"
              minLength={10}
              required
              value={password}
              onChange={(event) => setPassword(event.target.value)}
            />
          </label>
          <ErrorText error={error} />
          <button className="ent-button primary" disabled={busy}>
            {busy ? "正在登录…" : "登录企业工作台"}
            <ArrowUpRight size={16} />
          </button>
        </form>
        <a href="/legacy/">创建账号或使用邀请加入团队 →</a>
      </section>
    </main>
  );
}

function RecordForm({
  schemas,
  record,
  initialObject,
  onSaved,
  onClose,
}: {
  schemas: Schema[];
  record?: BusinessRecord;
  initialObject: string;
  onSaved: (record: BusinessRecord) => void;
  onClose: () => void;
}) {
  const [key, setKey] = useState(
    record?.object_key || ((operationSourceKinds.has(initialObject) || sourcingGeneratedKinds.has(initialObject) || planningSources.has(initialObject) || (financeSources.has(initialObject) || supplierSources.has(initialObject))) ? schemas.find((item) => item.key === "purchase_request")?.key : initialObject) || schemas.find((item) => !operationSourceKinds.has(item.key) && !sourcingGeneratedKinds.has(item.key) && !planningSources.has(item.key) && !(financeSources.has(item.key) || supplierSources.has(item.key)))?.key || "",
  );
  const [title, setTitle] = useState(record?.title || "");
  const [values, setValues] = useState<Record<string, unknown>>({
    ...record?.values,
  });
  const [scope, setScope] = useState<string>(record?.scope || "private");
  const [idempotencyKey] = useState(() => crypto.randomUUID());
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const latest = schemas.find((item) => item.key === key);
  const schema = record ? editingSchema(record, latest) : latest;
  const [accessState, setAccessState] = useState<{ key: string; scope: string; access: RecordAccess } | null>(null);
  const [accessError, setAccessError] = useState("");
  useEffect(() => {
    if (record) return;
    const controller = new AbortController();
    setAccessError("");
    enterprise<RecordAccess>(`/permissions/effective?${new URLSearchParams({ object_key: key, scope })}`, { signal: controller.signal })
      .then((access) => { if (!controller.signal.aborted) setAccessState({ key, scope, access }); })
      .catch((cause) => { if (!controller.signal.aborted) setAccessError(cause.message); });
    return () => controller.abort();
  }, [key, scope, record]);
  const access = record ? record.access : accessState?.key === key && accessState.scope === scope ? accessState.access : undefined;
  const accessReady = !!record || !!access;
  const actionAllowed = access ? access.actions[record ? "update" : "create"] === true : !!record;
  async function submit(event: FormEvent) {
    event.preventDefault();
    if (!schema || !accessReady || !actionAllowed) return;
    setBusy(true);
    setError("");
    try {
      const data = writableValues(formValues(editableSchema(schema, access), values), access);
      const saved = record
        ? await patch<BusinessRecord>(
            `/records/${encodeURIComponent(record.id)}`,
            { version: record.version, title, values: data },
          )
        : await create<BusinessRecord>("/records", {
            object_key: schema.key,
            title,
            values: data,
            scope,
            idempotency_key: idempotencyKey,
          });
      onSaved(saved);
    } catch (cause) {
      setError((cause as Error).message);
    } finally {
      setBusy(false);
    }
  }
  return (
    <form onSubmit={submit}>
      <fieldset disabled={busy}>
        <div className="ent-form-grid">
          <label>
            业务类型
            <select
              aria-label="业务类型"
              disabled={!!record}
              value={key}
              onChange={(event) => {
                setKey(event.target.value);
                setValues({});
              }}
            >
              {schemas.filter((item) => !operationSourceKinds.has(item.key) && !sourcingGeneratedKinds.has(item.key) && !planningSources.has(item.key) && !(financeSources.has(item.key) || supplierSources.has(item.key))).map((item) => (
                <option key={item.key} value={item.key}>
                  {item.name}
                </option>
              ))}
            </select>
          </label>
          <label>
            记录标题
            <input
              required
              maxLength={200}
              value={title}
              onChange={(event) => setTitle(event.target.value)}
              placeholder="便于识别这条业务事项"
            />
          </label>
          {!record && (
            <label>
              可见范围
              <select
                aria-label="可见范围"
                value={scope}
                onChange={(event) => setScope(event.target.value)}
              >
                <option value="private">仅本人</option>
                <option value="team">团队共享</option>
              </select>
              <small>需要其他成员审批时，请先创建为团队共享。</small>
            </label>
          )}
          {schema && accessReady && (
            key === "supplier_quote" ? <ProcurementSourcingFields fields={schema.fields} values={values} onChange={setValues} access={access} record={record}/> : <BusinessFields
              fields={schema.fields}
              values={values}
              onChange={setValues}
              access={access}
            />
          )}
        </div>
        <ErrorText error={error} />
        <ErrorText error={accessError} />
        {!accessReady && !accessError && <p className="ent-muted">正在核对字段权限…</p>}
        {accessReady && !actionAllowed && <p className="ent-warning">当前账户无权{record ? "修改" : "创建"}此类业务记录。</p>}
        <div className="ent-form-actions">
          <button type="button" className="ent-button" onClick={onClose}>
            取消
          </button>
          <button className="ent-button primary" disabled={!schema || busy || !accessReady || !actionAllowed}>
            {busy ? "正在保存…" : record ? "保存修改" : "创建业务记录"}
          </button>
        </div>
      </fieldset>
    </form>
  );
}

function ProcessCard({
  process,
  actionable,
  user,
  memberNames,
  members,
  onChanged,
  onOpenRecord,
  onAccessLost,
}: {
  process: ProcessInstance;
  actionable?: boolean;
  user: User;
  memberNames: Map<string, string>;
  members: Member[];
  onChanged: () => void;
  onOpenRecord?: (id: string) => void;
  onAccessLost?: (cause:unknown) => void;
}) {
  const [comment, setComment] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  async function action(value: string) {
    setBusy(true);
    setError("");
    try {
      const result = await create(`/processes/${encodeURIComponent(process.id)}/actions`, {
        action: value,
        version: process.version,
        comment,
      });
      if (notifyWorkSourceAccess(result,onAccessLost)) return;
      setComment("");
      onChanged();
    } catch (cause) {
      notifyWorkSourceAccess(cause,onAccessLost);
      setError((cause as Error).message);
    } finally {
      setBusy(false);
    }
  }
  const canAct = !process.restricted && actionable && canHandleApproval(process, user.user_id);
  return (
    <article className="ent-process-card">
      <div className="ent-card-heading">
        <div>
          <h3>{process.record_title || process.title || "业务流程"}</h3>
          <SupplierProcessContext process={process}/>
          <p>
            {process.definition_name || "流程实例"}
            {process.current_node ? ` · 当前节点 ${process.current_node}` : ""}
          </p>
        </div>
        <Status status={process.status} />
      </div>
      {process.assignee_ids?.length ? (
        <p className="ent-muted">
          处理人：
          {process.assignee_ids
            .map((id) => memberNames.get(id) || id)
            .join("、")}
        </p>
      ) : null}
      {process.error && <div className="ent-warning">{process.error}</div>}
      {process.ai_task_id && (
        <div className="ent-links">
          <a
            href={`/legacy/?task=${encodeURIComponent(process.ai_task_id)}`}
            target="_blank"
            rel="noreferrer"
          >
            查看工蜂执行 ↗
          </a>
          <a
            href={`/legacy/report.html?task=${encodeURIComponent(process.ai_task_id)}`}
            target="_blank"
            rel="noreferrer"
          >
            查看任务成果 ↗
          </a>
        </div>
      )}
      {canAct && (
        <fieldset disabled={busy}>
          <label>
            处理意见
            <textarea
              rows={2}
              value={comment}
              onChange={(event) => setComment(event.target.value)}
              placeholder="填写审批依据或退回原因"
            />
          </label>
          <div className="ent-form-actions">
            <button
              type="button"
              className="ent-button danger"
              onClick={() => action("reject")}
            >
              退回
            </button>
            <button
              type="button"
              className="ent-button primary"
              onClick={() => action("approve")}
            >
              同意并继续
            </button>
          </div>
        </fieldset>
      )}
      {!process.restricted && process.status === "blocked" && (
        <button
          className="ent-button"
          disabled={busy}
          onClick={() => action("retry")}
        >
          重新检查并继续
        </button>
      )}
      {canAct && <ProcessTransfer process={process} userId={user.user_id} members={members}
        disabled={busy} onChanged={onChanged} onAccessLost={onAccessLost} />}
      {process.record_id && onOpenRecord && <button className="ent-button" type="button" disabled={busy} onClick={()=>onOpenRecord(process.record_id)}>查看关联记录的当前审批与原件</button>}
      <ErrorText error={error} />
      <ProcessHistoryPanel owner={`${user.tenant_id}:${user.user_id}`} process={process} members={members} onOpenRecord={onOpenRecord}/>
    </article>
  );
}

function OrganizationPanel({
  organization,
  admin,
  onChanged,
}: {
  organization: Organization;
  admin: boolean;
  onChanged: () => void;
}) {
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const [unitName, setUnitName] = useState("");
  const [unitType, setUnitType] = useState("department");
  const [parentId, setParentId] = useState("");
  const [positionName, setPositionName] = useState("");
  const [unitId, setUnitId] = useState("");
  const [memberId, setMemberId] = useState("");
  const [positionId, setPositionId] = useState("");
  const memberIdOf = (member: Member) => member.id || member.user_id || "";
  async function submit(
    event: FormEvent,
    type: "unit" | "position" | "assignment",
  ) {
    event.preventDefault();
    setError("");
    setBusy(true);
    try {
      if (type === "unit") {
        await create("/organization/units", {
          name: unitName,
          type: unitType,
          ...(parentId ? { parent_id: parentId } : {}),
        });
        setUnitName("");
      } else if (type === "position") {
        await create("/organization/positions", {
          name: positionName,
          unit_id: unitId,
        });
        setPositionName("");
      } else {
        await create("/organization/assignments", {
          user_id: memberId,
          position_id: positionId,
        });
      }
      onChanged();
    } catch (cause) {
      setError((cause as Error).message);
    } finally {
      setBusy(false);
    }
  }
  const units = new Map(organization.units.map((unit) => [unit.id, unit]));
  const positions = new Map(
    organization.positions.map((position) => [position.id, position]),
  );
  const members = new Map(
    organization.members.map((member) => [memberIdOf(member), member]),
  );
  return (
    <>
      <ErrorText error={error} />
      <div className="ent-columns">
        <section className="ent-panel">
          <div className="ent-panel-title">
            <h2>公司与部门</h2>
            <span>{organization.units.length}</span>
          </div>
          {organization.units.length ? (
            organization.units.map((unit) => (
              <div className="ent-organization-item" key={unit.id}>
                <Building2 size={18} />
                <div>
                  <strong>{unit.name}</strong>
                  <small>
                    {unit.type === "company" ? "公司" : "部门"}
                    {unit.parent_id
                      ? ` · 上级 ${units.get(unit.parent_id)?.name || unit.parent_id}`
                      : " · 顶级单位"}
                    {unit.active === false ? " · 已停用" : ""}
                  </small>
                  <code>{unit.id}</code>
                </div>
              </div>
            ))
          ) : (
            <Empty>尚未建立组织单位。</Empty>
          )}
          {admin && (
            <form onSubmit={(event) => submit(event, "unit")}>
              <fieldset disabled={busy}>
                <h3>新增组织单位</h3>
                <label>
                  名称
                  <input
                    required
                    value={unitName}
                    onChange={(event) => setUnitName(event.target.value)}
                  />
                </label>
                <div className="ent-form-grid">
                  <label>
                    类型
                    <select
                      aria-label="类型"
                      value={unitType}
                      onChange={(event) => setUnitType(event.target.value)}
                    >
                      <option value="department">部门</option>
                      <option value="company">公司</option>
                    </select>
                  </label>
                  <label>
                    上级单位
                    <select
                      aria-label="上级单位"
                      value={parentId}
                      onChange={(event) => setParentId(event.target.value)}
                    >
                      <option value="">无上级单位</option>
                      {organization.units
                        .filter((unit) => unit.active !== false)
                        .map((unit) => (
                          <option value={unit.id} key={unit.id}>
                            {unit.name}
                          </option>
                        ))}
                    </select>
                  </label>
                </div>
                <button className="ent-button" disabled={busy}>
                  新增单位
                </button>
              </fieldset>
            </form>
          )}
        </section>
        <section className="ent-panel">
          <div className="ent-panel-title">
            <h2>岗位与任职</h2>
            <span>{organization.positions.length} 岗位</span>
          </div>
          {organization.positions.length ? (
            organization.positions.map((position) => (
              <div className="ent-organization-item" key={position.id}>
                <Users size={18} />
                <div>
                  <strong>{position.name}</strong>
                  <small>
                    {units.get(position.unit_id)?.name || "所属单位"}
                  </small>
                  {organization.assignments
                    .filter((item) => item.position_id === position.id)
                    .map((item) => (
                      <div className="ent-assignment" key={item.id}>
                        {members.get(item.user_id)?.name || item.user_id}
                        {item.end_date ? ` · 至 ${item.end_date}` : ""}
                        {item.active === false ? " · 已停用" : ""}
                      </div>
                    ))}
                </div>
              </div>
            ))
          ) : (
            <Empty>岗位建立后可配置成员任职。</Empty>
          )}
          {admin && (
            <>
              <form onSubmit={(event) => submit(event, "position")}>
                <fieldset disabled={busy}>
                  <h3>新增岗位</h3>
                  <label>
                    岗位名称
                    <input
                      required
                      value={positionName}
                      onChange={(event) => setPositionName(event.target.value)}
                    />
                  </label>
                  <label>
                    所属单位
                    <select
                      aria-label="所属单位"
                      required
                      value={unitId}
                      onChange={(event) => setUnitId(event.target.value)}
                    >
                      <option value="">请选择单位</option>
                      {organization.units
                        .filter((unit) => unit.active !== false)
                        .map((unit) => (
                          <option value={unit.id} key={unit.id}>
                            {unit.name}
                          </option>
                        ))}
                    </select>
                  </label>
                  <button className="ent-button" disabled={busy || !unitId}>
                    新增岗位
                  </button>
                </fieldset>
              </form>
              <form onSubmit={(event) => submit(event, "assignment")}>
                <fieldset disabled={busy}>
                  <h3>配置任职</h3>
                  <label>
                    成员
                    <select
                      aria-label="成员"
                      required
                      value={memberId}
                      onChange={(event) => setMemberId(event.target.value)}
                    >
                      <option value="">请选择成员</option>
                      {activeMemberOptions(organization.members).map((member) => (
                        <option
                          value={memberIdOf(member)}
                          key={memberIdOf(member)}
                        >
                          {member.name}
                        </option>
                      ))}
                    </select>
                  </label>
                  <label>
                    岗位
                    <select
                      aria-label="岗位"
                      required
                      value={positionId}
                      onChange={(event) => setPositionId(event.target.value)}
                    >
                      <option value="">请选择岗位</option>
                      {organization.positions
                        .filter((position) => position.active !== false)
                        .map((position) => (
                          <option value={position.id} key={position.id}>
                            {position.name}
                          </option>
                        ))}
                    </select>
                  </label>
                  <button
                    className="ent-button"
                    disabled={busy || !memberId || !positionId}
                  >
                    保存任职
                  </button>
                </fieldset>
              </form>
            </>
          )}
        </section>
      </div>
      <section className="ent-panel">
        <div className="ent-panel-title">
          <h2>团队成员</h2>
          <a href="/legacy/">管理邀请与成员 ↗</a>
        </div>
        <div className="ent-table-wrap">
          <table>
            <thead>
              <tr>
                <th>姓名</th>
                <th>邮箱</th>
                <th>角色</th>
                <th>账号状态</th>
                <th>成员 ID</th>
              </tr>
            </thead>
            <tbody>
              {organization.members.map((member) => (
                <tr key={memberIdOf(member)}>
                  <td>{member.name}</td>
                  <td>{member.email || "—"}</td>
                  <td>{member.role === "admin" ? "管理员" : "成员"}</td>
                  <td><span className={`ent-status ${memberEnabled(member) ? "ent-status-approved" : "ent-status-cancelled"}`}>
                    {memberEnabled(member) ? "已启用" : "已停用"}</span></td>
                  <td>
                    <code>{memberIdOf(member)}</code>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </section>
    </>
  );
}

function EnterpriseApp() {
  const [user, setUser] = useState<User | null>(null);
  const workOwnerRef = useRef("");
  workOwnerRef.current = user ? `${user.tenant_id}:${user.user_id}` : "";
  const [initializing, setInitializing] = useState(true);
  const [snapshot, setSnapshot] = useState<Snapshot>(EMPTY);
  const [snapshotReads] = useState(createSnapshotReadScope);
  const [recordReads] = useState(createSnapshotReadScope);
  const [recordLoading, setRecordLoading] = useState(false);
  const [page, setPage] = useState<Page>(() => location.hash.startsWith("#work-center") ? "work-center" : location.hash.startsWith("#tool-bridge") ? "tool-bridge" : "overview");
  const [objectKey, setObjectKey] = useState("");
  const [query, setQuery] = useState("");
  const [search, setSearch] = useState("");
  const [offset, setOffset] = useState(0);
  const [selected, setSelected] = useState<BusinessRecord | null>(null);
  const [materialBlock, setMaterialBlock] = useState<{ recordId: string; blocked: boolean } | null>(null);
  const [editor, setEditor] = useState<Editor>(null);
  const [loading, setLoading] = useState(false);
  const [loadErrors, setLoadErrors] = useState<string[]>([]);
  const [mutationError, setMutationError] = useState("");
  const [installing, setInstalling] = useState("");
  const [exporting, setExporting] = useState(false);
  const [revision, setRevision] = useState(0);
  useEffect(() => {
    request<User>("/auth/me")
      .then(setUser)
      .catch(() => {})
      .finally(() => setInitializing(false));
  }, []);
  const supplierSelection = useRef<{sourceId:string|null;reopen:(id:string)=>Promise<void>}>({sourceId:null,reopen:async()=>{}});
  supplierSelection.current.sourceId=user&&selected&&supplierSources.has(selected.object_key)?selected.id:null;
  useEffect(()=>supplierEvidenceScope.subscribe(()=>{const current=supplierSelection.current;if(current.sourceId)void current.reopen(current.sourceId);}),[]);
  const refresh = () => {setRevision((value) => value + 1);if(supplierSelection.current.sourceId)supplierEvidenceScope.invalidate();};
  // Official work-item links open the actual record through the existing current-read path.
  const workRecordLink = useRef("");
  useEffect(()=>{
    if(!user){workRecordLink.current="";return;}
    const identifier=new URLSearchParams(location.search).get("record");
    if(!identifier||identifier.length>160||/\s/.test(identifier))return;
    const stamp=JSON.stringify([user.tenant_id,user.user_id,identifier]);
    if(workRecordLink.current===stamp)return;
    workRecordLink.current=stamp;void openCurrentRecord(identifier);
  },[user?.tenant_id,user?.user_id]);
  const accessLost = () => {
    // The selected source is no longer a recheck target. Refresh only the visible list.
    supplierSelection.current.sourceId=null;
    snapshotReads.invalidate();
    recordReads.invalidate();
    setRecordLoading(false);
    setSnapshot(EMPTY);
    setSelected(null);
    setEditor(null);
    setMaterialBlock(null);
    setPage("records");
    setLoadErrors([]);
    setMutationError("来源读取权限已变化，旧业务数据已清除；请重新核验当前可见记录。");
    setLoading(true);
    refresh();
  };
  useEffect(() => {
    const timer = setTimeout(() => {
      setSearch(query.trim());
      setOffset(0);
    }, 300);
    return () => clearTimeout(timer);
  }, [query]);
  useEffect(() => {
    if (!user) return;
    let active = true;
    const snapshotRead = snapshotReads.begin();
    setLoading(true);
    readEnterpriseSnapshot(offset, objectKey, search, snapshotRead.signal, () => {
      if (!active || !snapshotRead.isCurrent()) return;
      snapshotReads.invalidate(); recordReads.invalidate();
      setSnapshot(EMPTY); setSelected(null); setEditor(null); setMaterialBlock(null);
      setRecordLoading(false); setLoading(false); setUser(null);
    })
      .then((results) => {
        if (!active || !snapshotRead.isCurrent()) return;
        if (
          results.some(
            (result) =>
              result.status === "rejected" &&
              result.reason instanceof RequestError &&
              result.reason.status === 401,
          )
        ) {
          setUser(null);
          return;
        }
        const labels = [
          "应用目录",
          "业务模型",
          "业务记录",
          "流程实例",
          "流程定义",
          "我的待办",
          "组织岗位",
          "长期授权",
          "模型连接",
          "业务统计",
        ];
        setLoadErrors(
          results.flatMap((result, index) =>
            result.status === "rejected"
              ? [
                  `${labels[index]}：${result.reason instanceof Error ? result.reason.message : "读取失败"}`,
                ]
              : [],
          ),
        );
        setSnapshot((previous) => {
          if (!active || !snapshotRead.isCurrent()) return previous;
          const output = { ...previous };
          if (results[0].status === "fulfilled")
            output.catalog = results[0].value as Catalog;
          if (results[1].status === "fulfilled")
            output.schemas = listItems<Schema>(results[1].value);
          if (results[2].status === "fulfilled") {
            const result = results[2].value as RecordPage;
            output.records = result.items;
            output.recordTotal = result.total;
          }
          if (results[3].status === "fulfilled")
            output.processes = listItems<ProcessInstance>(results[3].value);
          if (results[4].status === "fulfilled")
            output.definitions = listItems<ProcessDefinition>(results[4].value);
          if (results[5].status === "fulfilled")
            output.inbox = listItems<ProcessInstance>(results[5].value);
          if (results[6].status === "fulfilled")
            output.organization = results[6].value as Organization;
          if (results[7].status === "fulfilled")
            output.grants = listItems<Grant>(results[7].value);
          if (results[8].status === "fulfilled")
            output.providers = listItems<Provider>(results[8].value);
          if (results[9].status === "fulfilled")
            output.overview = results[9].value as Overview;
          return output;
        });
      })
      .finally(() => {
        if (active && snapshotRead.isCurrent()) setLoading(false);
      });
    return () => {
      active = false;
      snapshotRead.abort();
    };
  }, [user, revision, objectKey, search, offset]);
  useEffect(() => {
    if (!user || editor || selected || loading || page === "suppliers") return;
    const timer = setInterval(() => {
      if (!document.hidden) setRevision((value) => value + 1);
    }, 20000);
    return () => clearInterval(timer);
  }, [user, editor, selected, loading, page]);
  if (initializing)
    return (
      <main className="ent-loading">
        <Hexagon />
        正在连接企业工作台…
      </main>
    );
  if (!user)
    return (
      <Login
        onLogin={(nextUser) => {
          setSnapshot(EMPTY);
          setSelected(null);
          setEditor(null);
          setPage(location.hash.startsWith("#work-center") ? "work-center" : location.hash.startsWith("#tool-bridge") ? "tool-bridge" : "overview");
          setObjectKey("");
          setQuery("");
          setSearch("");
          setOffset(0);
          setMutationError("");
          setLoadErrors([]);
          setUser(nextUser);
        }}
      />
    );
  const admin = user.role === "admin";
  const schemaByKey = new Map(
    snapshot.schemas.map((schema) => [schema.key, schema]),
  );
  const names = new Map(
    snapshot.organization.members.map((member) => [
      member.id || member.user_id || "",
      member.name,
    ]),
  );
  const current = navigation.find((item) => item.id === page)!;
  const filteredRecords = snapshot.records;
  const activeProcesses = snapshot.processes.filter(
    (process) =>
      !["completed", "rejected", "cancelled"].includes(process.status),
  );
  const navigate = (value: Page) => {
    recordReads.invalidate();
    setRecordLoading(false);
    setPage(value);
    setSelected(null);
    setMutationError("");
  };
  async function openCurrentRecord(id: string) {
    const ticket = recordReads.begin();
    setSelected(null); setMaterialBlock(null); setPage("records"); setRecordLoading(true); setMutationError("");
    try {
      const record = await readSupplierAwareBusinessRecord(id, ticket.signal);
      if (ticket.isCurrent()) setSelected(record);
    } catch (cause) {
      if (!ticket.isCurrent()) return;
      if (cause instanceof RequestError && [401,403].includes(cause.status)) accessLost();
      else setMutationError((cause as Error).message);
    } finally { if (ticket.isCurrent()) setRecordLoading(false); }
  }
  supplierSelection.current={sourceId:selected&&supplierSources.has(selected.object_key)?selected.id:null,reopen:openCurrentRecord};
  function recordChanged(updated: BusinessRecord) {
    setSelected(current => currentRecordUpdate(current, updated)); refresh();
  }
  const selectObject = (key: string) => {
    setObjectKey(key);
    setQuery("");
    setSearch("");
    setOffset(0);
    navigate("records");
  };
  async function install(app: AppDefinition) {
    setInstalling(app.key);
    setMutationError("");
    try {
      await create(`/apps/${encodeURIComponent(app.key)}/install`, {});
      refresh();
    } catch (cause) {
      setMutationError((cause as Error).message);
    } finally {
      setInstalling("");
    }
  }
  async function archive(record: BusinessRecord) {
    if (!confirm(`将“${record.title}”归档？归档后不能再发起流程。`)) return;
    setMutationError("");
    try {
      await enterprise(
        `/records/${encodeURIComponent(record.id)}?version=${record.version}`,
        { method: "DELETE" },
      );
      setSelected(null);
      refresh();
    } catch (cause) {
      setMutationError((cause as Error).message);
    }
  }
  async function exportRecords() {
    if (exporting) return;
    setExporting(true); setMutationError("");
    try {
      const response = await fetch(`/api/enterprise/record-export?${new URLSearchParams({ object_key: objectKey })}`, { credentials: "same-origin" });
      if (!response.ok) {
        const data = await response.json().catch(() => ({}));
        throw new Error(typeof data.detail === "string" ? data.detail : `导出失败（HTTP ${response.status}）`);
      }
      if (!response.headers.get("Content-Type")?.includes("text/csv")) throw new Error("导出服务返回的文件类型不正确，请刷新后重试。");
      const url = URL.createObjectURL(await response.blob());
      const link = document.createElement("a");
      link.href = url; link.download = `${objectKey || "business-records"}.csv`;
      link.click();
      setTimeout(() => URL.revokeObjectURL(url), 1000);
    } catch (cause) { setMutationError((cause as Error).message); }
    finally { setExporting(false); }
  }
  return (
    <div className="ent-shell">
      <aside className="ent-sidebar">
        <a className="ent-brand" href="/enterprise">
          <Hexagon size={28} />
          <span>
            HIVE<small>企业协同工作台</small>
          </span>
        </a>
        <div className="ent-account">
          <span>{user.name.slice(0, 1)}</span>
          <div>
            <strong>{user.name}</strong>
            <small>{admin ? "团队管理员" : "团队成员"}</small>
          </div>
        </div>
        <nav aria-label="企业工作台导航">
          {navigation.filter((item) => item.id !== "permissions" || admin).map(({ id, label, icon: Icon }) => (
            <button
              key={id}
              aria-label={label}
              className={page === id ? "active" : ""}
              aria-current={page === id ? "page" : undefined}
              onClick={() => navigate(id)}
            >
              <Icon size={18} />
              {label}
              {id === "inbox" && snapshot.inbox.length > 0 && (
                <b>{snapshot.inbox.length}</b>
              )}
            </button>
          ))}
        </nav>
        <div className="ent-sidebar-links">
          <a href="/console/">
            <Activity size={16} />
            蜂巢运行中心
            <ArrowUpRight size={14} />
          </a>
          <a href="/legacy/report.html">
            <FileText size={16} />
            任务报告中心
            <ArrowUpRight size={14} />
          </a>
          <a href="/legacy/">
            <Settings2 size={16} />
            模型、工具与授权
            <ArrowUpRight size={14} />
          </a>
        </div>
        <button
          className="ent-logout"
          onClick={async () => {
            try {
              await request("/auth/logout", { method: "POST" });
              clearBridgeCommand();
              recordReads.invalidate();
              snapshotReads.invalidate();
              setUser(null);
              setSnapshot(EMPTY);
            } catch (cause) {
              setMutationError((cause as Error).message);
            }
          }}
        >
          <LogOut size={16} />
          退出登录
        </button>
      </aside>
      <main className="ent-main">
        <header className="ent-topbar">
          <div>
            <p className="ent-kicker">企业业务 · 流程协同 · 蜂巢执行</p>
            <h1>{selected ? selected.title : current.label}</h1>
          </div>
          <button className="ent-button" disabled={loading} onClick={refresh}>
            <RefreshCw size={15} className={loading ? "spinning" : ""} />
            {loading ? "正在刷新" : "刷新数据"}
          </button>
        </header>
        <ErrorText error={mutationError} />
        {recordLoading && <p role="status">正在读取当前业务记录与审批版本…</p>}
        <ProjectReviewPendingTray user={user} onChanged={refresh} onOpenRecord={openCurrentRecord}/>
        <ProcurementOperationsPendingTray user={user} onChanged={refresh} onOpenRecord={openCurrentRecord}/>
        <ProcurementSourcingPendingTray user={user} onChanged={refresh} onOpenRecord={openCurrentRecord}/>
        <ProcurementPlanningPendingTray user={user} onChanged={refresh} onOpenRecord={openCurrentRecord}/>
        <ProcurementFinancePendingTray user={user} onChanged={refresh} onOpenRecord={openCurrentRecord} onAccessLost={accessLost}/>
        <SupplierPendingTray user={user} onChanged={refresh} onOpen={openCurrentRecord} onAccessLost={accessLost}/>
        <DeferredSection key={page} name="业务工作区">
          {page === "suppliers" && <SupplierWorkbench user={user} installed={snapshot.catalog.apps.some(app=>app.key === "supplier_governance" && app.installed)} onOpen={openCurrentRecord} onAccessLost={accessLost}/>}
          {page === "workforce" && <WorkforceWorkbench key={`${user.tenant_id}:${user.user_id}`} user={user} organization={snapshot.organization} onOpenRecord={openCurrentRecord} onAccessLost={accessLost}/>}
          {page === "tool-bridge" && <ToolBridgePanel key={`${user.tenant_id}:${user.user_id}`} user={user} grants={snapshot.grants} providers={snapshot.providers} revision={revision}/>}
          {page === "work-center" && <WorkViewsEntry key={`${user.tenant_id}:${user.user_id}`} owner={`${user.tenant_id}:${user.user_id}`} identity={{tenant_id:user.tenant_id,user_id:user.user_id}} revision={revision}
            members={activeMemberOptions(snapshot.organization.members).map(member=>({id:member.id||member.user_id||"",name:member.name})).filter(member=>!!member.id)}
            onOpenRecord={id=>void openCurrentRecord(id)} onSessionLost={()=>{if(workOwnerRef.current!==`${user.tenant_id}:${user.user_id}`)return;snapshotReads.invalidate();recordReads.invalidate();setSnapshot(EMPTY);setSelected(null);setEditor(null);setMaterialBlock(null);setUser(null);}}
            renderProcess={(process,onAccessLost)=><ProcessCard key={`${process.id}:${process.version}`} process={process} actionable user={user} memberNames={names} members={snapshot.organization.members} onOpenRecord={openCurrentRecord} onChanged={refresh} onAccessLost={onAccessLost}/>}/>}
        </DeferredSection>
        {loadErrors.length > 0 && (
          <details className="ent-error">
            <summary>部分数据暂时无法读取（{loadErrors.length}）</summary>
            {loadErrors.map((error) => (
              <p key={error}>{error}</p>
            ))}
          </details>
        )}
        {page === "overview" && (
          <>
            <div className="ent-welcome">
              <div>
                <span className="ent-kicker">工作正在这里汇合</span>
                <h2>从业务事项出发，连接人员与工蜂。</h2>
                <p>业务记录、人工审批和 AI 执行分别跟踪，结果有据可查。</p>
              </div>
              <button
                className="ent-button primary"
                onClick={() =>
                  navigate(snapshot.schemas.length ? "records" : "apps")
                }
              >
                {snapshot.schemas.length ? "进入业务记录" : "配置业务应用"}
                <ArrowUpRight size={16} />
              </button>
            </div>
            <div className="ent-metrics">
              {[
                {
                  label: "已安装应用",
                  value: snapshot.catalog.apps.filter((app) => app.installed)
                    .length,
                },
                {
                  label: "可见业务记录",
                  value: snapshot.overview.business_records,
                },
                { label: "我的待办", value: snapshot.inbox.length },
                { label: "进行中流程", value: activeProcesses.length },
              ].map((item) => (
                <div key={item.label}>
                  <span>{item.label}</span>
                  <strong>{item.value}</strong>
                </div>
              ))}
            </div>
            <div className="ent-columns">
              <section className="ent-panel">
                <div className="ent-panel-title">
                  <h2>需要我处理</h2>
                  <button
                    className="ent-link"
                    onClick={() => navigate("inbox")}
                  >
                    全部待办 <ChevronRight size={14} />
                  </button>
                </div>
                {snapshot.inbox.length ? (
                  snapshot.inbox.slice(0, 4).map((process) => (
                    <div className="ent-list-item" key={process.id}>
                      <CheckCheck size={19} />
                      <div>
                        <strong>{process.record_title || process.title}</strong>
                        <small>
                          {process.definition_name} ·{" "}
                          {statusLabel(process.status)}
                        </small>
                      </div>
                      <button
                        className="ent-button"
                        onClick={() => navigate("inbox")}
                      >
                        处理
                      </button>
                    </div>
                  ))
                ) : (
                  <Empty>当前没有需要你审批的业务流程。</Empty>
                )}
              </section>
              <section className="ent-panel">
                <div className="ent-panel-title">
                  <h2>业务类型</h2>
                  <button className="ent-link" onClick={() => navigate("apps")}>
                    应用管理 <ChevronRight size={14} />
                  </button>
                </div>
                {snapshot.schemas.length ? (
                  snapshot.schemas.slice(0, 8).map((schema) => (
                    <button
                      className="ent-object-link"
                      key={schema.key}
                      onClick={() => selectObject(schema.key)}
                    >
                      <FileText size={17} />
                      <span>{schema.name}</span>
                      <small>
                        {snapshot.overview.object_counts[schema.key] || 0} 条
                      </small>
                      <ChevronRight size={14} />
                    </button>
                  ))
                ) : (
                  <Empty>
                    {admin
                      ? "先安装适合团队的业务应用，再创建真实业务记录。"
                      : "管理员安装业务应用后，可在这里处理业务。"}
                  </Empty>
                )}
              </section>
            </div>
          </>
        )}
        {page === "apps" && (
          <>
            <div className="ent-section-intro">
              <h2>按业务需要启用应用</h2>
              <p>
                {snapshot.catalog.delivery_note ||
                  "当前应用提供业务台账、表单校验、版本记录与流程关联；专业系统需另行接入。"}
              </p>
            </div>
            {admin && (
              <div className="ent-toolbar">
                <button
                  className="ent-button primary"
                  onClick={() => setEditor({ type: "schema" })}
                >
                  <Plus size={16} />
                  自定义业务对象 / 发布版本
                </button>
                <span className="ent-muted">
                  业务模型独立版本化，旧记录保持原字段定义。
                </span>
              </div>
            )}
            <div className="ent-app-grid">
              {snapshot.catalog.apps.map((app) => (
                <article className="ent-app-card" key={app.key}>
                  <div className="ent-app-icon">
                    <Boxes size={23} />
                  </div>
                  <small>{app.category}</small>
                  <h2>{app.name}</h2>
                  <p>{app.description}</p>
                  {app.capability_scope && (
                    <p className="ent-capability-scope">
                      {app.capability_scope}
                    </p>
                  )}
                  <div className="ent-app-objects">
                    {app.object_keys.map((key) => (
                      <span key={key}>{schemaByKey.get(key)?.name || key}</span>
                    ))}
                  </div>
                  <footer>
                    {app.installed ? (
                      <>
                        <span className="ent-status ent-status-approved">
                          已安装
                        </span>
                        <button
                          className="ent-button"
                          onClick={() => selectObject(app.object_keys[0] || "")}
                        >
                          进入应用
                          <ArrowUpRight size={14} />
                        </button>
                      </>
                    ) : admin ? (
                      <button
                        className="ent-button primary"
                        disabled={!!installing}
                        onClick={() => install(app)}
                      >
                        {installing === app.key ? "正在安装…" : "安装应用"}
                      </button>
                    ) : (
                      <span className="ent-muted">请管理员安装</span>
                    )}
                  </footer>
                </article>
              ))}
            </div>
            {!snapshot.catalog.apps.length && !loading && (
              <Empty>尚无可读取的应用目录。请检查上方连接信息后重试。</Empty>
            )}
          </>
        )}
        {page === "records" && !recordLoading &&
          (selected ? (
            <>
              <button
                className="ent-link ent-back"
                onClick={() => setSelected(null)}
              >
                <ArrowLeft size={16} />
                返回业务记录
              </button>
              <section className="ent-panel">
                <BusinessRecordHeading record={selected} objectName={schemaByKey.get(selected.object_key)?.name || selected.object_key}/>
                <dl className="ent-record-values">
                  {(
                    selected.schema_snapshot ||
                    schemaByKey.get(selected.object_key)?.fields ||
                    Object.keys(selected.values).map((key) => ({
                      key,
                      label: key,
                    }))
                  ).filter((field) => !selected.access || selected.access.readable_fields.includes(field.key)).map((field) => (
                    <div key={field.key}>
                      <dt>{field.label}</dt>
                      <dd>{supplierSources.has(selected.object_key) ? <SupplierSourceValue record={selected} field={field.key} members={snapshot.organization.members} onOpen={openCurrentRecord}/> : <ProcurementFinanceSourceValue record={selected} field={field.key} members={snapshot.organization.members}/>}</dd>
                    </div>
                  ))}
                </dl>
                <div className="ent-record-meta">
                  创建：{dateLabel(selected.created_at)} · 更新：
                  {dateLabel(selected.updated_at)}
                  <br />
                  {!planningSources.has(selected.object_key) && !(financeSources.has(selected.object_key) || supplierSources.has(selected.object_key)) && <code>{selected.id}</code>}
                </div>
                <div className="ent-form-actions">
                  {(selected.owner_id === user.user_id || admin) && (
                    <>
                      {["draft", "rejected"].includes(selected.status) &&
                        !selected.active_process_id && (
                          <>
                            {selected.object_key !== "project_review" && !operationSourceKinds.has(selected.object_key) && !sourcingGeneratedKinds.has(selected.object_key) && !planningSources.has(selected.object_key) && !(financeSources.has(selected.object_key) || supplierSources.has(selected.object_key)) && permitted(selected, "update") && <button
                              className="ent-button"
                              disabled={hasDomainLocks(selected)}
                              title={
                                hasDomainLocks(selected)
                                  ? "此记录已有领域操作锁，请先处理关联占用或登记。"
                                  : undefined
                              }
                              onClick={() =>
                                setEditor({ type: "record", record: selected })
                              }
                            >
                              编辑记录
                            </button>}
                            {selected.object_key !== "project_review" && !operationSourceKinds.has(selected.object_key) && !sourcingGeneratedKinds.has(selected.object_key) && !planningSources.has(selected.object_key) && !(financeSources.has(selected.object_key) || supplierSources.has(selected.object_key)) && !hasDomainLocks(selected) && permitted(selected, "update") &&
                              (!selected.access || (selected.schema_snapshot || []).every((field) =>
                                selected.access!.readable_fields.includes(field.key) && selected.access!.writable_fields.includes(field.key))) &&
                              (schemaByKey.get(selected.object_key)?.revision ||
                                0) > selected.schema_revision && (
                                <button
                                  className="ent-button"
                                  onClick={() =>
                                    setEditor({
                                      type: "migrate",
                                      record: selected,
                                      target: schemaByKey.get(
                                        selected.object_key,
                                      )!,
                                    })
                                  }
                                >
                                  迁移到新版模型
                                </button>
                              )}
                            <button
                              className="ent-button primary"
                              disabled={materialBlock?.recordId === selected.id && materialBlock.blocked || !permitted(selected, "submit") || !!selected.access && (selected.schema_snapshot || []).some((field) => !selected.access!.readable_fields.includes(field.key))}
                              title={materialBlock?.recordId === selected.id && materialBlock.blocked ? "材料上传或原上传结果仍待核对，请完成后再发起审批。" : "流程提交需要读取完整业务数据并具备发起权限"}
                              onClick={() =>
                                setEditor({ type: "start", record: selected })
                              }
                            >
                              发起流程
                              <Workflow size={15} />
                            </button>
                          </>
                        )}
                      {!selected.active_process_id &&
                        selected.status !== "archived" &&
                        !hasDomainLocks(selected) && (
                          <button
                            className="ent-button danger"
                            disabled={!permitted(selected, "archive")}
                            onClick={() => archive(selected)}
                          >
                            归档记录
                          </button>
                        )}
                    </>
                  )}
                </div>
              </section>
              {selected.access && selected.access.readable_fields.length < (selected.schema_snapshot || []).length &&
                <p className="ent-note">部分字段按权限隐藏。审批、模型迁移与领域操作需要完整业务数据。</p>}
              <BusinessMaterialsPanel
                record={selected}
                user={user}
                onMutationBlocked={(recordId, blocked) => setMaterialBlock((old) => old?.recordId === recordId && old.blocked === blocked ? old : { recordId, blocked })}
                onRecordChanged={(updated) => {
                  setSelected(current => currentRecordUpdate(current, updated));
                  refresh();
                }}
              />
              <DeferredSection key={selected.id} name="单据处理">
                <RecordOperations record={selected} user={user} members={snapshot.organization.members}
                  grants={snapshot.grants} providers={snapshot.providers} catalog={snapshot.catalog}
                  onOpen={openCurrentRecord} onChanged={recordChanged} onAccessLost={accessLost} />
              </DeferredSection>
              <section className="ent-panel">
                <h2>关联业务流程</h2>
                {snapshot.processes
                  .filter((process) => process.record_id === selected.id)
                  .map((process) => (
                    <ProcessCard
                      key={`${process.id}-${process.version}`}
                      process={process}
                      onOpenRecord={openCurrentRecord}
                      user={user}
                      memberNames={names}
                      members={snapshot.organization.members}
                      onChanged={() => {
                        setSelected(null);
                        refresh();
                      }}
                    />
                  ))}
                {!snapshot.processes.some(
                  (process) => process.record_id === selected.id,
                ) && <Empty>尚未发起业务流程。</Empty>}
              </section>
            </>
          ) : (
            <>
              <div className="ent-toolbar">
                <label className="ent-search">
                  <Search size={17} />
                  <input
                    type="search"
                    aria-label="搜索业务记录"
                    placeholder="搜索标题或业务内容"
                    value={query}
                    onChange={(event) => setQuery(event.target.value)}
                  />
                </label>
                <select
                  aria-label="业务类型筛选"
                  value={objectKey}
                  onChange={(event) => {
                    setObjectKey(event.target.value);
                    setOffset(0);
                  }}
                >
                  <option value="">全部业务类型</option>
                  {snapshot.schemas.map((schema) => (
                    <option key={schema.key} value={schema.key}>
                      {schema.name}
                    </option>
                  ))}
                </select>
                <button
                  className="ent-button primary"
                  disabled={!snapshot.schemas.length}
                  onClick={() => setEditor({ type: "record" })}
                >
                  <Plus size={16} />
                  新建业务记录
                </button>
                <button type="button" className="ent-button" disabled={exporting || !objectKey} title="请选择业务类型后导出该类型的全部可见记录" onClick={exportRecords}>
                  {exporting ? "正在导出…" : "导出可见记录 CSV"}
                </button>
              </div>
              <section className="ent-panel">
                <div className="ent-panel-title">
                  <h2>业务记录</h2>
                  <span>
                    共 {snapshot.recordTotal} 条匹配记录 · 当前页{" "}
                    {filteredRecords.length} 条
                  </span>
                </div>
                {filteredRecords.length ? (
                  <div className="ent-table-wrap">
                    <table>
                      <thead>
                        <tr>
                          <th>标题</th>
                          <th>业务类型</th>
                          <th>状态</th>
                          <th>范围</th>
                          <th>更新时间</th>
                          <th></th>
                        </tr>
                      </thead>
                      <tbody>
                        {filteredRecords.map((record) => (
                          <tr key={record.id}>
                            <td>
                              <button
                                className="ent-record-title"
                                onClick={() => void openCurrentRecord(record.id)}
                              >
                                {record.title}
                              </button>
                            </td>
                            <td>
                              {schemaByKey.get(record.object_key)?.name ||
                                record.object_key}
                            </td>
                            <td>
                              <Status status={record.status} />
                            </td>
                            <td>
                              {record.scope === "private" ? "仅本人" : "团队"}
                            </td>
                            <td>{dateLabel(record.updated_at)}</td>
                            <td>
                              <button
                                className="ent-icon"
                                aria-label={`查看${record.title}`}
                                onClick={() => void openCurrentRecord(record.id)}
                              >
                                <ChevronRight size={18} />
                              </button>
                            </td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                ) : (
                  <Empty>
                    {snapshot.schemas.length
                      ? "尚无匹配的业务记录，可创建记录或调整筛选。"
                      : "先到业务应用中安装应用，建立业务模型。"}
                  </Empty>
                )}
                <div className="ent-pagination">
                  <span>
                    第 {Math.floor(offset / 100) + 1} /{" "}
                    {Math.max(1, Math.ceil(snapshot.recordTotal / 100))} 页
                  </span>
                  <button
                    className="ent-button"
                    disabled={loading || offset === 0}
                    onClick={() =>
                      setOffset((value) => Math.max(0, value - 100))
                    }
                  >
                    上一页
                  </button>
                  <button
                    className="ent-button"
                    disabled={loading || offset + 100 >= snapshot.recordTotal}
                    onClick={() => setOffset((value) => value + 100)}
                  >
                    下一页
                  </button>
                </div>
              </section>
            </>
          ))}
        {page === "inbox" && (
          <>
            <FulfillmentInbox user={user} members={snapshot.organization.members} onOpenRecord={openCurrentRecord} />
            <ReconciliationInbox user={user} members={snapshot.organization.members} onOpenRecord={openCurrentRecord} />
            <div className="ent-section-intro">
              <h2>等待你的处理</h2>
              <p>
                这里只显示当前分配给你的人工事项。AI节点在后台执行，审批与工蜂状态分别保存。
              </p>
            </div>
            {snapshot.inbox.map((process) => (
              <ProcessCard
                key={`${process.id}-${process.version}`}
                process={process}
                      onOpenRecord={openCurrentRecord}
                actionable
                user={user}
                memberNames={names}
                members={snapshot.organization.members}
                onChanged={refresh}
              />
            ))}
            {!snapshot.inbox.length && (
              <section className="ent-panel">
                <Empty>当前没有待处理事项。</Empty>
              </section>
            )}
          </>
        )}
        {page === "processes" && (
          <>
            <section className="ent-panel">
              <div className="ent-panel-title">
                <div>
                  <h2>流程定义</h2>
                  <p className="ent-muted">
                    人工节点、规则判断与蜂巢任务可以组合，发起实例后固定定义版本。
                  </p>
                </div>
                {admin && (
                  <button
                    className="ent-button primary"
                    onClick={() => setEditor({ type: "definition" })}
                  >
                    <Plus size={16} />
                    新建流程定义
                  </button>
                )}
              </div>
              {snapshot.definitions.length ? (
                snapshot.definitions.map((definition) => (
                  <details className="ent-definition" key={definition.id}>
                    <summary>
                      <Workflow size={17} />
                      <strong>{definition.name}</strong>
                      <small>
                        {definition.object_key
                          ? schemaByKey.get(definition.object_key)?.name ||
                            definition.object_key
                          : "全部业务类型"}{" "}
                        · v{definition.version} · {definition.nodes.length} 节点
                      </small>
                    </summary>
                    <pre>{JSON.stringify(definition.nodes, null, 2)}</pre>
                  </details>
                ))
              ) : (
                <Empty>
                  {admin
                    ? "尚无流程定义。创建人工审批或带AI节点的流程后，可从业务记录发起。"
                    : "管理员尚未发布可使用的流程定义。"}
                </Empty>
              )}
            </section>
            <div className="ent-section-intro">
              <h2>可见流程实例</h2>
              <p>业务审批、AI执行和阻塞原因分别呈现。</p>
            </div>
            {snapshot.processes.map((process) => (
              <ProcessCard
                key={`${process.id}-${process.version}`}
                process={process}
                      onOpenRecord={openCurrentRecord}
                user={user}
                memberNames={names}
                members={snapshot.organization.members}
                onChanged={refresh}
              />
            ))}
            {!snapshot.processes.length && (
              <section className="ent-panel">
                <Empty>尚无可见流程实例。</Empty>
              </section>
            )}
          </>
        )}
        {page === "organization" && (
          <>
            <div className="ent-section-intro">
              <h2>组织关系与业务责任</h2>
              <p>
                公司、部门、岗位与任职分别管理；组织关系不会自动开放个人私有任务或记忆。
              </p>
            </div>
            <OrganizationPanel
              organization={snapshot.organization}
              admin={admin}
              onChanged={refresh}
            />
            {admin && <MemberStatusPanel key={`${user.tenant_id}-${user.user_id}`} user={user}
              members={snapshot.organization.members} onChanged={refresh} />}
            {admin && <LifecyclePanel key={`${user.tenant_id}-${user.user_id}`} user={user}
              members={snapshot.organization.members} onChanged={refresh} />}
          </>
        )}
        {page === "permissions" && admin && <PermissionPanel schemas={snapshot.schemas}
          organization={snapshot.organization} onChanged={refresh} />}
        <footer className="ent-footer">
          HIVE · 业务事实、流程责任与智能执行各自可追溯
          <span>仅展示当前账户可见数据</span>
        </footer>
      </main>
      {editor && (
        <Dialog
          title={
            editor.type === "record"
              ? editor.record
                ? "编辑业务记录"
                : "新建业务记录"
              : editor.type === "start"
                ? "发起业务流程"
                : editor.type === "schema"
                  ? "业务对象设计与版本发布"
                  : editor.type === "migrate"
                    ? "迁移业务记录"
                    : "新建流程定义"
          }
          onClose={() => setEditor(null)}
        >
          <DeferredSection key={editor.type} name="编辑表单">
          {editor.type === "record" ? (
            <RecordForm
              schemas={snapshot.schemas}
              record={editor.record}
              initialObject={objectKey}
              onClose={() => setEditor(null)}
              onSaved={(record) => {
                setEditor(null);
                setSelected(record);
                setPage("records");
                refresh();
              }}
            />
          ) : editor.type === "start" ? (
            <StartProcess
              key={`${user.tenant_id}:${user.user_id}:${editor.record.id}`}
              owner={`${user.tenant_id}:${user.user_id}`}
              record={editor.record}
              definitions={snapshot.definitions}
              grants={snapshot.grants}
              providers={snapshot.providers}
              onClose={() => setEditor(null)}
              onStarted={() => {
                setEditor(null);
                setSelected(null);
                setPage("processes");
                refresh();
              }}
            />
          ) : editor.type === "schema" ? (
            <SchemaDesigner
              schemas={snapshot.schemas}
              onClose={() => setEditor(null)}
              onSaved={() => {
                setEditor(null);
                refresh();
              }}
            />
          ) : editor.type === "migrate" ? (
            <RecordMigration
              record={editor.record}
              target={editor.target}
              onClose={() => setEditor(null)}
              onSaved={(updated) => {
                setEditor(null);
                setSelected(current => currentRecordUpdate(current, updated));
                refresh();
              }}
            />
          ) : (
            <FlowDesigner
              schemas={snapshot.schemas}
              members={activeMemberOptions(snapshot.organization.members)}
              user={user}
              onClose={() => setEditor(null)}
              onSaved={() => {
                setEditor(null);
                refresh();
              }}
            />
          )}
          </DeferredSection>
        </Dialog>
      )}
    </div>
  );
}

document.body.classList.add("enterprise-page");
createRoot(document.getElementById("root")!).render(
  <StrictMode>
    <EnterpriseApp />
  </StrictMode>,
);
