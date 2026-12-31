import { describe, expect, it } from 'vitest';
import { renderToStaticMarkup } from 'react-dom/server';
import { ReportContent } from '../src/report/Content';
import { TaskReport } from '../src/report/TaskReport';
import { currentReports, downloadName, fieldLabel, preferredReport, reportMarkdown, safeUrl } from '../src/report/model';
import type { ReportArtifact, ReportTask } from '../src/report/model';

const artifact = (id: string, status='verified', extra: Partial<ReportArtifact>={}): ReportArtifact => ({
  id, status, task_id:'task-1', summary:'Research conclusions and limits', output:{title:'Delivery report',analysis:'Full text'}, goal_version:1, ...extra,
});
const task = (artifacts: ReportArtifact[], extra: Partial<ReportTask>={}): ReportTask => ({
  id:'task-1', title:'用户任务', status:'completed', goal_version:1, artifacts, ...extra,
});

describe('report selection',()=>{
  it('opens the accepted artifact even if a newer draft exists',()=>{
    const final = artifact('accepted');
    const t=task([final,artifact('draft','schema_validated',{created_at:'2099-01-01'})],{verified_artifact:final.id});
    expect(preferredReport(t)?.id).toBe('accepted');
  });
  it('does not select rejected artifacts, historical revisions or another task output',()=>{
    const t=task([artifact('old','verified',{goal_version:1}),artifact('other','verified',{goal_version:2,task_id:'another'}),artifact('bad','rejected',{goal_version:2})],{goal_version:2,verified_artifact:'old'});
    expect(currentReports(t)).toEqual([]);
    expect(preferredReport(t)).toBeNull();
  });
  it('shows unverified output explicitly as a draft',()=>{
    const html=renderToStaticMarkup(<TaskReport task={task([artifact('draft','schema_validated')])} fullPage/>);
    expect(html).toContain('Unverified draft');
    expect(html).toContain('awaiting independent verification');
    expect(html).not.toContain('Verified result');
  });
  it('keeps missing reports distinct from a finished report',()=>{
    const html=renderToStaticMarkup(<TaskReport task={task([])} fullPage/>);
    expect(html).toContain('No report yet');
    expect(html).not.toContain('Download Markdown');
  });
});

describe('readable report content',()=>{
  it('renders sections, comparison tables and source citations',()=>{
    const html=renderToStaticMarkup(<ReportContent artifactId="accepted" output={{
      title:'Report title', analysis:'A clear conclusion. [1]', comparison:[{dimension:'Service',value:0},{dimension:'Cost',value:20}],
      sources:[{id:'[1]',title:'Primary source',url:'https://example.org/source',evidence:['receipt-1']}],
    }}/>);
    expect(html).toContain('<table>');
    expect(html).toContain('<th>Dimension</th>');
    expect(html).toContain('href="#source-accepted-sources-1"');
    expect(html).toContain('id="source-accepted-sources-1"');
    expect(html).toContain('href="https://example.org/source"');
    expect(html).toContain('receipt-1');
    expect(html).not.toContain('&quot;analysis&quot;');
  });
  it('renders Markdown blocks safely without executing supplied HTML',()=>{
    const html=renderToStaticMarkup(<ReportContent artifactId="safe" output={{markdown:'# 结论\n\n**重点**与 `code`\n\n- 要点一\n- 要点二\n\n<img src=x onerror=alert(1)>\n\n[危险链接](javascript:alert(1))\n\n```html\n<script>alert(1)</script>\n```'}}/>);
    expect(html).toContain('<strong>重点</strong>');
    expect(html).toContain('<ul>');
    expect(html).toContain('&lt;img');
    expect(html).not.toContain('<img');
    expect(html).not.toContain('<script>');
    expect(html).not.toContain('href="javascript:');
  });
  it('preserves unknown fields, false and zero in nested data',()=>{
    const html=renderToStaticMarkup(<ReportContent artifactId="generic" output={{custom_domain:{available:false,count:0},observations:[['Preserved nested value'],null]}}/>);
    expect(html).toContain('custom domain');
    expect(html).toContain('Preserved nested value');
    expect(html).toContain('No');
    expect(html).toContain('>0<');
  });
  it('prefers field titles from the output contract',()=>{
    expect(fieldLabel('custom_key',{properties:{custom_key:{title:'Domain findings'}}})).toBe('Domain findings');
  });
});

describe('report exports and links',()=>{
  it('exports the complete output and provenance without a context-size truncation',()=>{
    const a=artifact('accepted','verified',{output:{title:'Long report',analysis:'Body'.repeat(12000),sources:[{url:'https://example.org/source'}]},evidence:['receipt-1']});
    const md=reportMarkdown(task([a]),a);
    expect(md).toContain('Body'.repeat(12000));
    expect(md).toContain('https://example.org/source');
    expect(md).toContain('receipt-1');
    expect(md).toContain('Artifact status: Verified result');
  });
  it('permits only HTTP source links and creates usable filenames',()=>{
    for(const url of ['javascript:alert(1)','data:text/html,<script>','file:///secret','/private']) expect(safeUrl(url)).toBeNull();
    expect(safeUrl('https://example.org/a?q=1')).toBe('https://example.org/a?q=1');
    expect(downloadName('研究/报告:2026','md')).toBe('研究_报告_2026.md');
  });
});
