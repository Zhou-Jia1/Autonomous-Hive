// Shared metadata model. Entity definitions, lifecycles, access rules and the
// generated API contract all derive from these types, so the UI, the contract
// mock and the OpenAPI document cannot silently disagree.

export type SystemKey =
  | "core" | "iam" | "mdm" | "lowcode" | "oa" | "hr" | "crm" | "shop" | "erp" | "mes"
  | "sched" | "fin" | "pm" | "svc" | "office" | "mobile" | "device" | "ext";

export type Scope = "private" | "department" | "company" | "tenant" | "shared";
export type DataScope = "self" | "department" | "department_tree" | "company" | "tenant" | "custom";
export type Tone = "neutral" | "info" | "progress" | "success" | "warning" | "danger" | "muted";
export type Sensitivity = "pii" | "financial" | "payroll" | "confidential" | "credential";

export type FieldType =
  | "text" | "textarea" | "int" | "number" | "money" | "qty" | "rate" | "percent"
  | "bool" | "date" | "datetime" | "time" | "enum" | "multi" | "ref" | "user" | "dept" | "company"
  | "email" | "phone" | "url" | "rating" | "tags" | "geo" | "file" | "code" | "color" | "json";

export interface Option { value: string; label: string; tone?: Tone }

export interface FieldDef {
  key: string;
  label: string;
  type: FieldType;
  required?: boolean;
  options?: Option[];
  /** Target entity key for type "ref". */
  ref?: string;
  min?: number | string;
  max?: number | string;
  maxLength?: number;
  pattern?: string;
  patternMsg?: string;
  /** Unique within the owning company (master data codes, document numbers). */
  unique?: boolean;
  sensitive?: Sensitivity;
  /** System-managed (numbering, totals, state); never accepted from clients. */
  system?: boolean;
  /** Controlled formula (see expr.ts); field becomes read-only. */
  formula?: string;
  default?: unknown;
  defaultExpr?: string;
  showIf?: string;
  requiredIf?: string;
  /** Lifecycle states in which the field may be edited; default = editable states of the lifecycle. */
  editableIn?: string[];
  list?: boolean;
  filter?: boolean;
  span?: 1 | 2 | 3;
  group?: string;
  help?: string;
  placeholder?: string;
  /** Currency field used to format money. */
  currency?: string;
}

export interface LineDef {
  key: string;
  label: string;
  fields: FieldDef[];
  min?: number;
}

export interface StateDef {
  label: string;
  tone: Tone;
  /** No further transitions except explicit reversal/amendment. */
  terminal?: boolean;
  /** Approved/posted: data is protected; only amendment or reversal may change it. */
  locked?: boolean;
  /** Fields editable while in this state (overrides the default editable rule). */
  editable?: boolean;
}

export interface TransitionDef {
  action: string;
  label: string;
  from: string[];
  to: string;
  /** Permission code; defaults to `${entity}:${action}`. */
  permission?: string;
  /** Rule that must hold on the record (expression); message shown if not. */
  guard?: string;
  guardMsg?: string;
  /** Requires a reason/comment. */
  reason?: boolean;
  confirm?: string;
  /** Sensitive actions require explicit confirmation and are flagged in audit. */
  sensitive?: boolean;
  /** Separation of duties: actor must differ from creator/submitter. */
  sod?: "creator" | "submitter";
  /** Start this workflow definition; record waits in `to` until the instance ends. */
  workflow?: string;
  /** Domain effect executed atomically with the transition. */
  effect?: string;
  tone?: "primary" | "danger" | "default";
  /** Hidden from the generic action bar (driven by a dedicated screen). */
  internal?: boolean;
}

export interface LifecycleDef {
  initial: string;
  states: Record<string, StateDef>;
  transitions: TransitionDef[];
}

export interface RelationDef {
  entity: string;
  field: string;
  label: string;
}

export interface EntityDef {
  key: string;
  system: SystemKey;
  module: string;
  name: string;
  icon: string;
  /** REST collection path under /api/platform/v1. */
  path: string;
  master?: boolean;
  /** Default visibility of new records. */
  scope: Scope;
  /** Responsible departments (department codes). */
  owners: string[];
  titleField: string;
  codeField?: string;
  /** Numbering rule key for codeField. */
  numbering?: string;
  fields: FieldDef[];
  lines?: LineDef;
  lifecycle?: LifecycleDef;
  relations?: RelationDef[];
  /** Field groups used for duplicate detection (any group matching = duplicate). */
  dedupe?: string[][];
  views?: Array<"table" | "board" | "calendar" | "cards" | "map" | "gantt">;
  boardField?: string;
  dateField?: string;
  /** Feature matrix ids this entity implements. */
  features: string[];
  attachments?: boolean;
  importable?: boolean;
  /** Seed volume for the contract mock. */
  seed?: number;
  description?: string;
  /** "published" when an existing released endpoint backs it. */
  contract: "pending" | "published";
  publishedVia?: string;
}

export interface Rec {
  id: string;
  entity: string;
  tenant_id: string;
  company_id: string;
  dept_id: string;
  owner_id: string;
  scope: Scope;
  state: string;
  version: number;
  created_at: string;
  created_by: string;
  updated_at: string;
  updated_by: string;
  submitted_by?: string;
  /** Explicit, auditable sharing grants beyond the default scope. */
  shares?: ShareGrant[];
  /** Upstream/downstream documents in the business chain. */
  links?: DocLink[];
  workflow_instance_id?: string | null;
  lines?: Array<Record<string, unknown>>;
  [field: string]: unknown;
}

export interface ShareGrant {
  id: string;
  to: { type: "user" | "department" | "role" | "company"; id: string };
  access: "read" | "comment" | "edit";
  reason: string;
  granted_by: string;
  granted_at: string;
  expires_at?: string | null;
  revoked_at?: string | null;
}

export interface DocLink {
  entity: string;
  id: string;
  code?: string;
  relation: "source" | "derived" | "related";
}

export interface AuditEvent {
  id: string;
  at: string;
  tenant_id: string;
  company_id: string;
  actor_id: string;
  on_behalf_of?: string | null;
  via: "user" | "ai" | "system" | "delegation" | "integration";
  role_ids: string[];
  dept_id: string;
  action: string;
  entity?: string;
  record_id?: string;
  outcome: "success" | "denied" | "failed";
  changes?: Record<string, { from: unknown; to: unknown }>;
  detail?: string;
  idempotency_key?: string;
  request_id?: string;
}

export interface ApiErrorBody {
  error: {
    code: string;
    message: string;
    status: number;
    request_id: string;
    fields?: Array<{ field: string; code: string; message: string }>;
    retryable?: boolean;
    details?: Record<string, unknown>;
  };
}

export interface Page<T> {
  items: T[];
  total: number;
  offset: number;
  limit: number;
  next_cursor?: string | null;
}
