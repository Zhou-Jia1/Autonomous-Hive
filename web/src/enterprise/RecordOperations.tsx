import type { BusinessRecord, Catalog, Grant, Member, Provider, User } from "./api";
import { RevenuePanel } from "./RevenuePanel";
import { FulfillmentPanel } from "./FulfillmentPanel";
import { ReconciliationPanel } from "./ReconciliationPanel";
import { ProjectCostPanel } from "./ProjectCostPanel";
import { ProjectExecutionPanel } from "./ProjectExecutionPanel";
import { ProjectReviewPanel } from "./ProjectReviewPanel";
import { ProcurementOperationsPanel } from "./ProcurementOperationsPanel";
import { ProcurementSourcingPanel } from "./ProcurementSourcingPanel";
import { ProcurementPlanningPanel } from "./ProcurementPlanningPanel";
import { ProcurementFinancePanel } from "./ProcurementFinancePanel";
import { SupplierSourcePanel } from "./SupplierSourcePanel";
import { ProcurementPanel } from "./ProcurementPanel";

interface Props {
  record: BusinessRecord;
  user: User;
  catalog: Catalog;
  members: Member[];
  grants: Grant[];
  providers: Provider[];
  onOpen: (id: string) => Promise<void>;
  onChanged: (record: BusinessRecord) => void;
  onAccessLost: () => void;
}

/** Panels share a single read of the selected record and the current user's catalog. */
export function RecordOperations({ record, user, members, grants, providers, catalog, onOpen, onChanged, onAccessLost }: Props) {
  const installed = (key: string) => catalog.apps.some(app => app.key === key && app.installed);
  const base = { record, user, onRecordChanged: onChanged };
  const link = { ...base, onOpenRecord: (target: BusinessRecord) => void onOpen(target.id) };
  const guarded = { ...link, onAccessLost };
  return <>
    <RevenuePanel {...base} />
    <FulfillmentPanel {...base} members={members} grants={grants} providers={providers} />
    <ReconciliationPanel {...base} members={members} onOpenRecord={onOpen} />
    <ProjectCostPanel {...guarded} members={members} installed={installed("project_finance")} />
    <ProjectExecutionPanel {...link} members={members} installed={installed("project_execution")} />
    <ProjectReviewPanel {...guarded} members={members} installed={installed("project_review")} />
    <ProcurementOperationsPanel {...guarded} members={members} installed={installed("procurement_operations")} />
    <ProcurementSourcingPanel {...guarded} installed={installed("procurement_sourcing")} />
    <ProcurementPlanningPanel {...guarded} members={members} installed={installed("procurement_planning")}
      receiptFields={catalog.schemas.find(schema => schema.key === "purchase_receipt")?.fields ?? []} />
    <ProcurementFinancePanel {...guarded} members={members} schemas={catalog.schemas} installed={installed("procurement_settlement")} />
    <SupplierSourcePanel {...base} members={members} installed={installed("supplier_governance")}
      onOpen={onOpen} onAccessLost={onAccessLost} onRecheck={() => onOpen(record.id)} />
    <ProcurementPanel {...base} onAccessLost={onAccessLost} />
  </>;
}

