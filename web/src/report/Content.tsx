import type { ReactNode } from 'react';
import { fieldLabel, isRecord, safeUrl } from './model';

interface Context { citations: Record<string,string> }

function Inline({ text, context }: { text: string; context: Context }) {
  const pattern = /(\[[^\]\n]+\]\([^\s)]+\)|\*\*[^*\n]+\*\*|`[^`\n]+`|\[\d+\]|https?:\/\/[^\s<>]+)/g;
  const parts: ReactNode[] = [];
  let offset = 0;
  for (const match of text.matchAll(pattern)) {
    parts.push(text.slice(offset,match.index));
    const token = match[0];
    const link = /^\[([^\]]+)\]\(([^)]+)\)$/.exec(token);
    if (link) {
      const href = safeUrl(link[2]);
      parts.push(href ? <a key={match.index} href={href} target="_blank" rel="noopener noreferrer">{link[1]}</a> : token);
    } else if (token.startsWith('**')) parts.push(<strong key={match.index}>{token.slice(2,-2)}</strong>);
    else if (token.startsWith('`')) parts.push(<code key={match.index}>{token.slice(1,-1)}</code>);
    else if (context.citations[token]) parts.push(<a key={match.index} className="report-citation" href={`#${context.citations[token]}`}>{token}</a>);
    else if (safeUrl(token)) parts.push(<a key={match.index} href={safeUrl(token)!} target="_blank" rel="noopener noreferrer">{token}</a>);
    else parts.push(token);
    offset = match.index + token.length;
  }
  parts.push(text.slice(offset));
  return <>{parts}</>;
}

function cells(line: string) {
  return line.trim().replace(/^\||\|$/g,'').split('|').map(s => s.trim());
}

/** Common Markdown blocks rendered as React elements; raw HTML is always plain text. */
export function ReportText({ text, context }: { text: string; context: Context }) {
  const lines = text.replace(/\r\n?/g,'\n').split('\n');
  const blocks: ReactNode[] = [];
  const isBlock = (i: number) => /^\s*(?:#{1,6}\s|[-*+]\s|\d+[.)]\s|```|~~~)/.test(lines[i] ?? '');
  for (let i=0;i<lines.length;) {
    const line = lines[i];
    if (!line.trim()) { i++; continue; }
    const fence = /^\s*(```|~~~)(.*)$/.exec(line);
    if (fence) {
      const code: string[] = []; i++;
      while (i<lines.length && !lines[i].trim().startsWith(fence[1])) code.push(lines[i++]);
      if (i<lines.length) i++;
      blocks.push(<pre key={i}><code>{code.join('\n')}</code></pre>); continue;
    }
    const heading = /^(#{1,6})\s+(.+)$/.exec(line);
    if (heading) {
      blocks.push(<h3 key={i++}><Inline text={heading[2]} context={context}/></h3>); continue;
    }
    if (line.includes('|') && i+1<lines.length && /^\s*\|?\s*:?-{3,}:?\s*(\|\s*:?-{3,}:?\s*)+\|?\s*$/.test(lines[i+1])) {
      const headers = cells(line); const rows: string[][] = []; i+=2;
      while (i<lines.length && lines[i].includes('|') && lines[i].trim()) rows.push(cells(lines[i++]));
      blocks.push(<div className="report-table-wrap" key={i}><table><thead><tr>{headers.map((h,k)=><th key={k}><Inline text={h} context={context}/></th>)}</tr></thead>
        <tbody>{rows.map((r,j)=><tr key={j}>{r.map((c,k)=><td key={k}><Inline text={c} context={context}/></td>)}</tr>)}</tbody></table></div>); continue;
    }
    const list = /^\s*(?:([-*+])|(\d+)[.)])\s+(.+)$/.exec(line);
    if (list) {
      const items: string[] = []; const ordered = !!list[2];
      while (i<lines.length) {
        const item = /^\s*(?:([-*+])|(\d+)[.)])\s+(.+)$/.exec(lines[i]);
        if (!item || !!item[2] !== ordered) break;
        items.push(item[3]); i++;
      }
      const children = items.map((item,k)=><li key={k}><Inline text={item} context={context}/></li>);
      blocks.push(ordered ? <ol key={i} start={Number(list[2])}>{children}</ol> : <ul key={i}>{children}</ul>); continue;
    }
    const paragraph = [line]; i++;
    while (i<lines.length && lines[i].trim() && !isBlock(i) && !(lines[i].includes('|') && /^\s*\|?\s*:?-{3,}/.test(lines[i+1] ?? ''))) paragraph.push(lines[i++]);
    blocks.push(<p key={i}><Inline text={paragraph.join('\n')} context={context}/></p>);
  }
  return <>{blocks}</>;
}

function Value({ value, context, depth=0, schema, sources=false, sourcePrefix='' }: {
  value: unknown; context: Context; depth?: number; schema?: Record<string,unknown>; sources?: boolean; sourcePrefix?: string;
}) {
  if (value === null || value === undefined) return <p className="report-muted">Not provided</p>;
  if (depth>24) return <pre>{JSON.stringify(value,null,2)}</pre>;
  if (typeof value === 'string') return <ReportText text={value} context={context}/>;
  if (typeof value === 'boolean') return <span>{value ? 'Yes' : 'No'}</span>;
  if (Array.isArray(value)) {
    if (!value.length) return <p className="report-muted">None</p>;
    const keys = Array.from(new Set(value.flatMap(v=>isRecord(v) ? Object.keys(v) : [])));
    const tabular = !sources && keys.length>0 && keys.length<=8 && value.every(v=>isRecord(v) && Object.values(v).every(w=>w === null || typeof w !== 'object'));
    if (tabular) return <div className="report-table-wrap"><table><thead><tr>{keys.map(key=><th key={key}>{fieldLabel(key)}</th>)}</tr></thead>
      <tbody>{value.map((v,i)=><tr key={i}>{keys.map(key=><td key={key}><Value value={(v as Record<string,unknown>)[key]} context={context} depth={depth+1}/></td>)}</tr>)}</tbody></table></div>;
    return <ol className="report-items">{value.map((item,i)=><li key={i} id={sources ? `${sourcePrefix}-${i+1}` : undefined}>
      <Value value={item} context={context} depth={depth+1}/>
    </li>)}</ol>;
  }
  if (isRecord(value)) return <div className="report-fields">{Object.entries(value).map(([key,item])=>{
    const properties = schema?.properties;
    const childSchema = isRecord(properties) && isRecord(properties[key]) ? properties[key] as Record<string,unknown> : undefined;
    if (['evidence','evidence_ids'].includes(key) && Array.isArray(item) && item.length>0 && item.every(v=>typeof v==='string' && /^[a-f0-9]{32,64}$/i.test(v))) {
      return <details key={key} className="report-evidence"><summary>{fieldLabel(key,schema)} ({item.length} verification records)</summary><Value value={item} context={context} depth={depth+1}/></details>;
    }
    return <section key={key} className="report-field"><h3>{fieldLabel(key,schema)}</h3>
      <Value value={item} context={context} depth={depth+1} schema={childSchema}/></section>;
  })}</div>;
  return <span>{String(value)}</span>;
}

export function ReportContent({ output, schema, artifactId }: { output: unknown; schema?: Record<string,unknown>; artifactId: string }) {
  const prefix = `source-${artifactId}`;
  const citations: Record<string,string> = {};
  if (isRecord(output)) for (const key of ['sources','references','citations']) {
    const sources = output[key];
    if (!Array.isArray(sources)) continue;
    sources.forEach((source,i)=>{
      const explicit = isRecord(source) ? source.id : undefined;
      const number = typeof explicit === 'number' ? String(explicit) : typeof explicit === 'string' ? explicit.replace(/^\[|\]$/g,'') : String(i+1);
      if (/^\d+$/.test(number)) citations[`[${number}]`] = `${prefix}-${key}-${i+1}`;
    });
  }
  const context = { citations };
  if (!isRecord(output)) return <Value value={output} context={context}/>;
  return <>{Object.entries(output).filter(([key,value])=>key!=='title' || typeof value !== 'string').map(([key,value])=>
    <section key={key} className="report-section">
      <h2>{fieldLabel(key,schema)}</h2>
      <Value value={value} context={context} schema={isRecord(schema?.properties) && isRecord(schema.properties[key]) ? schema.properties[key] as Record<string,unknown> : undefined}
        sources={['sources','references','citations'].includes(key)} sourcePrefix={`${prefix}-${key}`}/>
    </section>
  )}</>;
}
