import { describe, expect, it } from 'vitest';
import { renderToStaticMarkup } from 'react-dom/server';
import { ReportContent } from '../../src/zh/report/Content';
import { TaskReport } from '../../src/zh/report/TaskReport';
import { currentReports, downloadName, fieldLabel, preferredReport, reportMarkdown, safeUrl } from '../../src/zh/report/model';
import type { ReportArtifact, ReportTask } from '../../src/zh/report/model';

const artifact = (id: string, status='verified', extra: Partial<ReportArtifact>={}): ReportArtifact => ({
  id, status, task_id:'task-1', summary:'研究结论与适用边界', output:{title:'交付报告',analysis:'完整正文'}, goal_version:1, ...extra,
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
    expect(html).toContain('待验证草稿');
    expect(html).toContain('尚未通过独立验证');
    expect(html).not.toContain('已验证成果');
  });
  it('keeps missing reports distinct from a finished report',()=>{
    const html=renderToStaticMarkup(<TaskReport task={task([])} fullPage/>);
    expect(html).toContain('尚无可阅读的报告');
    expect(html).not.toContain('下载 Markdown');
  });
});

describe('readable report content',()=>{
  it('renders sections, comparison tables and source citations',()=>{
    const html=renderToStaticMarkup(<ReportContent artifactId="accepted" output={{
      title:'报告标题', analysis:'明确的结论。[1]', comparison:[{dimension:'服务',value:0},{dimension:'成本',value:20}],
      sources:[{id:'[1]',title:'官方原文',url:'https://example.org/source',evidence:['receipt-1']}],
    }}/>);
    expect(html).toContain('<table>');
    expect(html).toContain('<th>维度</th>');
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
    const html=renderToStaticMarkup(<ReportContent artifactId="generic" output={{custom_domain:{available:false,count:0},observations:[['保留的嵌套值'],null]}}/>);
    expect(html).toContain('custom domain');
    expect(html).toContain('保留的嵌套值');
    expect(html).toContain('否');
    expect(html).toContain('>0<');
  });
  it('prefers field titles from the output contract',()=>{
    expect(fieldLabel('custom_key',{properties:{custom_key:{title:'专业领域结论'}}})).toBe('专业领域结论');
  });
});

describe('report exports and links',()=>{
  it('exports the complete output and provenance without a context-size truncation',()=>{
    const a=artifact('accepted','verified',{output:{title:'长报告',analysis:'正文'.repeat(12000),sources:[{url:'https://example.org/source'}]},evidence:['receipt-1']});
    const md=reportMarkdown(task([a]),a);
    expect(md).toContain('正文'.repeat(12000));
    expect(md).toContain('https://example.org/source');
    expect(md).toContain('receipt-1');
    expect(md).toContain('成果状态：已验证成果');
  });
  it('permits only HTTP source links and creates usable filenames',()=>{
    for(const url of ['javascript:alert(1)','data:text/html,<script>','file:///secret','/private']) expect(safeUrl(url)).toBeNull();
    expect(safeUrl('https://example.org/a?q=1')).toBe('https://example.org/a?q=1');
    expect(downloadName('研究/报告:2026','md')).toBe('研究_报告_2026.md');
  });
});
