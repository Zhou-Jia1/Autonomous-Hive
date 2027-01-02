import type { ProcessInstance } from "./api";

const object = (value: unknown): value is Record<string, unknown> => !!value && typeof value === "object" && !Array.isArray(value);
const identifier = (value: unknown): value is string => typeof value === "string" && !!value.trim();
export function ProcessDeliveries({ process }: { process: ProcessInstance }) {
  if (process.restricted || !object(process.results)) return null;
  const nodes = Array.isArray(process.definition_snapshot?.nodes) ? process.definition_snapshot.nodes : [];
  const deliveries = Object.entries(process.results).filter((entry): entry is [string, Record<string, unknown> & { task_id: string }] => object(entry[1]) && identifier(entry[1].task_id));
  if (!deliveries.length) return null;
  return <section aria-label="各AI节点的交付成果" style={{ overflowWrap: "anywhere" }}><h4>AI 节点成果</h4>{deliveries.map(([id, result], index) => {
    const node = nodes.find((value: unknown) => object(value) && value.id === id);
    const title = object(node) && typeof node.title === "string" && node.title.trim() ? node.title : `AI 节点 ${index + 1}`;
    const outcome = object(result.business_outcome) ? result.business_outcome : null;
    const applied = outcome?.status === "applied" && identifier(outcome.result_id) && identifier(outcome.result_kind);
    const accepted = outcome?.status === "accepted_handover" && outcome.domain_application_proven === false && identifier(outcome.acceptance_id);
    return <article className="ent-note" key={id}><strong>{title}</strong>
      {applied ? <p>本节点的业务结果已实际应用。</p> : accepted ? <p>已验收批准提案的交接。此交接记录不证明领域事实已应用。</p> : <p>查看该节点的实际成果与证据。</p>}
      <div className="ent-links"><a href={`/legacy/report.html?task=${encodeURIComponent(result.task_id)}`} target="_blank" rel="noreferrer">查看节点报告 ↗</a><a href={`/legacy/?task=${encodeURIComponent(result.task_id)}`} target="_blank" rel="noreferrer">查看工蜂执行记录 ↗</a></div>
    </article>;
  })}</section>;
}
