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
  title: string;
  mode?: string;
  status: string;
  goal_version?: number;
  verified_artifact?: string | null;
  pending_artifact?: string | null;
  artifacts?: ReportArtifact[];
}

export const FIELD_LABELS: Record<string, string> = {
  title: '标题', summary: '摘要', abstract: '摘要', executive_summary: '执行摘要',
  scope: '研究范围与边界', analysis: '分析', assessment: '综合判断', comparison: '对比分析',
  conclusion: '结论', conclusions: '结论', findings: '主要发现', recommendations: '建议',
  recommendation: '建议', risks: '风险', risk: '风险', limitations: '局限与不确定性',
  uncertainty: '不确定性', uncertainties: '不确定性', methodology: '研究方法', methods: '方法',
  sources: '参考来源', references: '参考资料', citations: '引用', evidence: '证据',
  evidence_ids: '证据编号', context: '背景与说明', content: '正文', body: '正文', report: '报告正文',
  markdown: '报告正文', text: '内容', result: '结果', results: '结果', output: '交付内容',
  report_markdown: '报告正文', report_text: '报告正文', full_report: '完整报告', report_content: '报告正文',
  steps: '步骤', plan: '方案', verification: '验证', verification_plan: '验证方案',
  validation: '核验', feasibility: '可行性', next_steps: '后续步骤', action_items: '行动事项',
  details: '详细说明', detail: '详细说明', description: '描述', rationale: '依据', reason: '原因',
  date: '日期', published_at: '发布日期', publication_date: '发布日期', accessed_at: '访问时间',
  status: '状态', confidence: '置信度', value: '数值', unit: '单位', year: '年份', period: '期间',
  dimension: '维度', interpretation: '解读', democratic_direction: '民主党政策方向',
  republican_direction: '共和党政策方向', name: '名称', url: '来源链接', id: '编号',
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
  if (typeof value === 'boolean') return value ? '是' : '否';
  return String(value);
}

function markdownValue(value: unknown, level: number, schema?: Record<string, unknown>): string {
  if (Array.isArray(value)) {
    if (!value.length) return '（无）';
    if (value.every(v => !isRecord(v) && !Array.isArray(v))) return value.map(v => `- ${scalar(v)}`).join('\n');
    return value.map((item,i) => `### ${i+1}\n\n${markdownValue(item,level+1)}`).join('\n\n');
  }
  if (isRecord(value)) return Object.entries(value).map(([key,v]) => {
    const heading = '#'.repeat(Math.min(6,level));
    return `${heading} ${fieldLabel(key,schema)}\n\n${markdownValue(v,level+1)}`;
  }).join('\n\n') || '（无）';
  return scalar(value);
}

export function reportMarkdown(task: ReportTask, artifact: ReportArtifact): string {
  const output = isRecord(artifact.output)
    ? Object.fromEntries(Object.entries(artifact.output).filter(([key,value]) => key !== 'title' || typeof value !== 'string')) : artifact.output;
  return `# ${reportTitle(task,artifact)}\n\n`
    + `任务：${task.title}\n\n成果状态：${artifact.status === 'verified' ? '已验证成果' : '待验证草稿'}\n\n`
    + (artifact.summary ? `## 成果摘要\n\n${artifact.summary}\n\n` : '')
    + markdownValue(output,2,artifact.schema)
    + `\n\n---\n\n任务 ID：${task.id}\n\n成果 ID：${artifact.id}\n\n`
    + (artifact.evidence?.length ? `证据编号：\n${artifact.evidence.map(id => `- ${id}`).join('\n')}\n` : '');
}

export function downloadName(title: string, extension: string): string {
  return `${title.replace(/[<>:"/\\|?*\u0000-\u001f]/g,'_').slice(0,100).trim() || '任务报告'}.${extension}`;
}
