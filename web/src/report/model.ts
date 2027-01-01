export interface ReportArtifact {
  id: string;
  task_id?: string | null;
  status: string;
  summary?: string;
  output: unknown;
  schema?: Record<string, unknown>;
  evidence?: string[];
  goal_version?: number;
  created_at?: string;
  updated_at?: string;
}

export interface ReportTask {
  id: string;
  parent_id?: string | null;
  chat_phase?: string;
  execution_engine?: string;
  title: string;
  mode?: string;
  status: string;
  goal_version?: number;
  verified_artifact?: string | null;
  pending_artifact?: string | null;
  artifacts?: ReportArtifact[];
}

export const FIELD_LABELS: Record<string, string> = {
  answer: 'Answer', title: 'Title', summary: 'Summary', abstract: 'Summary', executive_summary: 'Executive summary',
  scope: 'Scope and constraints', analysis: 'Analysis', assessment: 'Assessment', comparison: 'Comparison',
  conclusion: 'Conclusion', conclusions: 'Conclusion', findings: 'Key findings', recommendations: 'Recommendations',
  recommendation: 'Recommendations', risks: 'Risks', risk: 'Risks', limitations: 'Limitations and uncertainties',
  uncertainty: 'Uncertainty', uncertainties: 'Uncertainty', methodology: 'Research methods', methods: 'Method',
  sources: 'Sources', references: 'References', citations: 'References', evidence: 'Evidence',
  evidence_ids: 'Evidence IDs', context: 'Background', content: 'Body', body: 'Body', report: 'Report body',
  markdown: 'Report body', text: 'Content', result: 'Result', results: 'Result', output: 'Deliverables',
  report_markdown: 'Report body', report_text: 'Report body', full_report: 'Full report', report_content: 'Report body',
  steps: 'Steps', plan: 'Plan', verification: 'Verification', verification_plan: 'Validation plan',
  validation: 'Verification', feasibility: 'Feasibility', next_steps: 'Next steps', action_items: 'Action items',
  details: 'Details', detail: 'Details', description: 'Description', rationale: 'Rationale', reason: 'Reason',
  date: 'Date', published_at: 'Published', publication_date: 'Published', accessed_at: 'Accessed',
  status: 'Status', confidence: 'Confidence', value: 'Value', unit: 'Unit', year: 'Year', period: 'Period',
  dimension: 'Dimension', interpretation: 'Interpretation', democratic_direction: 'Democratic policy priorities',
  republican_direction: 'Republican policy priorities', name: 'Name', url: 'Source URL', id: 'ID',
};

export function isRecord(value: unknown): value is Record<string, unknown> {
  return value !== null && typeof value === 'object' && !Array.isArray(value);
}

export function fieldLabel(key: string, schema?: Record<string, unknown>): string {
  const properties = schema?.properties;
  const property = isRecord(properties) ? properties[key] : null;
  if (isRecord(property) && typeof property.title === 'string' && property.title.trim()) return property.title;
  return Object.hasOwn(FIELD_LABELS, key) ? FIELD_LABELS[key] : key.replaceAll('_', ' ');
}

/** Keep drafts and historical revisions from silently replacing the accepted report. */
export function currentReports(task: ReportTask): ReportArtifact[] {
  return (task.artifacts ?? [])
    .filter(a => (!a.task_id || a.task_id === task.id) && (a.goal_version ?? 1) === (task.goal_version ?? 1))
    .filter(a => a.status === 'verified' || a.status === 'schema_validated')
    .slice().sort((a,b) => (b.created_at ?? '').localeCompare(a.created_at ?? '') || b.id.localeCompare(a.id));
}

export function preferredReport(task: ReportTask): ReportArtifact | null {
  const reports = currentReports(task);
  return reports.find(a => a.id === task.verified_artifact && a.status === 'verified')
    ?? reports.find(a => a.status === 'verified')
    ?? reports.find(a => a.id === task.pending_artifact)
    ?? reports[0] ?? null;
}

export function reportTitle(task: ReportTask, artifact: ReportArtifact): string {
  return isRecord(artifact.output) && typeof artifact.output.title === 'string' && artifact.output.title.trim()
    ? artifact.output.title : task.title;
}

export function safeUrl(value: string): string | null {
  try {
    const url = new URL(value);
    return ['https:', 'http:'].includes(url.protocol) ? url.href : null;
  } catch { return null; }
}

function scalar(value: unknown): string {
  if (value === null || value === undefined) return '—';
  if (typeof value === 'boolean') return value ? 'Yes' : 'No';
  return String(value);
}

function markdownValue(value: unknown, level: number, schema?: Record<string, unknown>): string {
  if (Array.isArray(value)) {
    if (!value.length) return '(none)';
    if (value.every(v => !isRecord(v) && !Array.isArray(v))) return value.map(v => `- ${scalar(v)}`).join('\n');
    return value.map((item,i) => `### ${i+1}\n\n${markdownValue(item,level+1)}`).join('\n\n');
  }
  if (isRecord(value)) return Object.entries(value).map(([key,v]) => {
    const heading = '#'.repeat(Math.min(6,level));
    return `${heading} ${fieldLabel(key,schema)}\n\n${markdownValue(v,level+1)}`;
  }).join('\n\n') || '(none)';
  return scalar(value);
}

export function reportMarkdown(task: ReportTask, artifact: ReportArtifact): string {
  const output = isRecord(artifact.output)
    ? Object.fromEntries(Object.entries(artifact.output).filter(([key,value]) => key !== 'title' || typeof value !== 'string')) : artifact.output;
  return `# ${reportTitle(task,artifact)}\n\n`
    + `Task: ${task.title}\n\nArtifact status: ${artifact.status === 'verified' ? 'Verified result' : 'Unverified draft'}\n\n`
    + (artifact.summary ? `## Artifact summary\n\n${artifact.summary}\n\n` : '')
    + markdownValue(output,2,artifact.schema)
    + `\n\n---\n\nTask ID: ${task.id}\n\nArtifact ID: ${artifact.id}\n\n`
    + (artifact.evidence?.length ? `Evidence IDs:\n${artifact.evidence.map(id => `- ${id}`).join('\n')}\n` : '');
}

export function downloadName(title: string, extension: string): string {
  return `${title.replace(/[<>:"/\\|?*\u0000-\u001f]/g,'_').slice(0,100).trim() || 'Task report'}.${extension}`;
}
