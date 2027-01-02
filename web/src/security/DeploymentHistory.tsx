import { CheckCircle2, ChevronDown, CircleHelp, CircleX, History, ListChecks } from "lucide-react";
import { Panel } from "./components";
import { items, stamp } from "./model";
import type { Row } from "./model";
import type { DeploymentFields } from "./DeploymentFormFields";

const resultTypes = [
  { key: "failed", label: "未通过", Icon: CircleX },
  { key: "unknown", label: "待核验", Icon: CircleHelp },
  { key: "passed", label: "通过", Icon: CheckCircle2 },
] as const;
type Status = typeof resultTypes[number]["key"];
const statusOf = (value: unknown): Status => value === "passed" || value === "failed" ? value : "unknown";

function countResults(statuses: Status[]) {
  const counts = { failed: 0, unknown: 0, passed: 0 };
  for (const status of statuses) counts[status]++;
  return counts;
}

function Counts({ statuses, unit }: { statuses: Status[]; unit: "条" | "项" }) {
  const counts = countResults(statuses);
  return <span className="dr-counts">{resultTypes.map(({ key, Icon, label }) =>
    <span className={`dr-indicator dr-${key}`} key={key}><Icon size={15} aria-hidden="true" />
      <span>{label} <b>{counts[key]}</b> {unit}</span>
    </span>)}</span>;
}

function Badge({ value }: { value: unknown }) {
  const { key, label, Icon } = resultTypes.find(item => item.key === statusOf(value))!;
  return <span className={`dr-badge dr-${key}`}><Icon size={15} aria-hidden="true" />{label}</span>;
}

function SavedAssessment({ row, latest, fields, locked, resume }: {
  row: Row; latest: boolean; fields: DeploymentFields | null; locked: boolean; resume: () => void;
}) {
  const stages = items(row.assessment?.stages);
  return <details className="dr-record">
    <summary>
      <span className="dr-record-intro"><strong>{latest ? "最近验收" : "历史验收"} · {stamp(row.created_at)}</strong><Badge value={row.assessment?.status} /></span>
      {stages.length > 0 && <Counts statuses={stages.map(stage => statusOf(stage.status))} unit="项" />}
      <ChevronDown className="dr-chevron" size={18} aria-hidden="true" />
    </summary>
    <div className="dr-record-body">
      <p>{row.assessment?.summary}</p>
      <p className="dr-provenance">结论根据已保存的观测得出。记录编号 <code>{row.id}</code></p>
      {stages.length > 0 && <ol className="dr-stages" aria-label="验收阶段结论">{resultTypes.flatMap(({ key }) =>
        stages.filter(stage => statusOf(stage.status) === key).map(stage =>
          <li key={stage.key} className={`dr-stage dr-stage-${key}`}>
            <div><strong>{stage.label}</strong>{" · "}<Badge value={stage.status} /></div>
            <p>{stage.guidance}</p>
          </li>))}</ol>}
      {fields && <details className="dr-raw"><summary><ListChecks size={17} aria-hidden="true" />查看原始观测<ChevronDown className="dr-chevron" size={17} aria-hidden="true" /></summary>
        <dl>{Array.from(fields.values(), field => {
          const value = row.observations?.[field.key];
          const fallback = field.key === "server_profile" && field.default === "linux_distribution" ? "采用默认 Linux 发行件" : "尚未核对";
          return <div key={field.key}><dt>{field.label}</dt><dd>{field.options?.find(option => option.value === value)?.label || value || fallback}</dd></div>;
        })}</dl>
      </details>}
      <button type="button" disabled={locked || !fields} onClick={resume}>以此记录继续填写</button>
    </div>
  </details>;
}

export function DeploymentHistory({ history, fields, locked, start, nextOffset, older }: {
  history: Row[]; fields: DeploymentFields | null; locked: boolean; start: (row: Row) => void;
  nextOffset: number | null; older: () => void;
}) {
  return <Panel title="验收记录">
    {history.length === 0 ? <p className="dr-history-empty"><History size={21} aria-hidden="true" />当前项目尚无部署验收记录。</p> : <>
      <div className="dr-history-summary" aria-label="已载入记录的结果分布">
        <span>已载入 <strong>{history.length}</strong> 条记录</span>
        <Counts statuses={history.map(row => statusOf(row.assessment?.status))} unit="条" />
      </div>
      <div className="dr-records">{history.map((row, index) => <SavedAssessment key={row.id} row={row} latest={index === 0}
        fields={fields} locked={locked} resume={() => start(row)} />)}</div>
    </>}
    {nextOffset !== null && <div className="dr-pagination"><button disabled={locked} onClick={older}>加载更早的验收记录</button></div>}
  </Panel>;
}
