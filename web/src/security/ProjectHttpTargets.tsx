import type { Dispatch, SetStateAction } from "react";
import { Plus } from "lucide-react";
import type { Row } from "./model";

export type TargetDraft = { url: string; pathOverride: string | null; include_subdomains: boolean };

function httpURL(value: string) {
  try {
    const url = new URL(value.trim());
    if (["http:", "https:"].includes(url.protocol) && !url.username && !url.password) return url;
  } catch { /* The user can still be typing an incomplete URL. */ }
  return null;
}

export function targetDraft(target?: Row): TargetDraft {
  const url = target?.url ?? "";
  const savedPath = target?.path_prefix;
  return {
    url, include_subdomains: target?.include_subdomains === true,
    pathOverride: savedPath && savedPath !== (httpURL(url)?.pathname || "/") ? savedPath : null,
  };
}

export function projectTarget(row: TargetDraft) {
  const input = row.url.trim();
  const withScheme = input && !input.includes("://") ? `https://${input}` : input;
  const normalized = httpURL(withScheme);
  return {
    url: normalized ? withScheme : input, include_subdomains: row.include_subdomains,
    path_prefix: row.pathOverride ?? normalized?.pathname ?? "/",
  };
}

// Only offer literal host entries. Wildcards stay visible in the grant summary.
function hostForChoice(domain: string) {
  if (!domain || /[\s*\\/@?#\[\]]/.test(domain)) return null;
  const host = domain.includes(":") ? `[${domain}]` : domain;
  const parsed = httpURL(`https://${host}/`);
  return parsed && parsed.hostname.toLowerCase() === host.toLowerCase() ? parsed.hostname : null;
}

export function urlWithDomain(previous: string, host: string) {
  const url = httpURL(previous);
  // A host change must not copy credentials, query values, or fragments to a different site.
  return `${url?.protocol || "https:"}//${host}${url?.port ? `:${url.port}` : ""}${url?.pathname || "/"}`;
}

export function ProjectHttpTargets({ rows, setRows, domains, draft = false, editing = false, disabled = false }: {
  rows: TargetDraft[]; setRows: Dispatch<SetStateAction<TargetDraft[]>>; domains: string[]; draft?: boolean; editing?: boolean; disabled?: boolean;
}) {
  const hosts = [...new Set(domains.map(hostForChoice).filter((host): host is string => host !== null))];
  function edit(index: number, fields: Partial<TargetDraft>) {
    setRows(current => current.map((row, i) => i === index ? { ...row, ...fields } : row));
  }
  return <fieldset disabled={disabled}>
    <legend>{draft ? "项目目标" : "授权 HTTP 目标"}</legend>
    {rows.map((row, index) => <div className="sc-target-form" key={index}>
      {editing && hosts.length > 0 && <label>从已有授权域名选入目标 {index + 1}
        <select aria-label={`从已有授权域名选入目标 ${index + 1}`} value="" onChange={event => {
          const host = event.target.value;
          if (hosts.includes(host)) edit(index, { url: urlWithDomain(row.url, host) });
        }}>
          <option value="">选择域名</option>
          {hosts.map(host => <option key={host} value={host}>{host}</option>)}
        </select>
      </label>}
      <label>目标 URL {index + 1}
        <input type="text" inputMode="url" required={!draft} value={row.url} placeholder="example.com/app"
          onChange={event => edit(index, { url: event.target.value })} />
      </label>
      {!draft && <details open={editing ? true : undefined}><summary>路径与子域范围</summary><div className="sc-form-grid">
        <label>允许的路径前缀
          <input required pattern="/.*" value={projectTarget(row).path_prefix}
            onChange={event => edit(index, { pathOverride: event.target.value })} />
        </label>
        <label className="sc-checkbox"><input type="checkbox" checked={row.include_subdomains}
          onChange={event => edit(index, { include_subdomains: event.target.checked })} />包含已授权子域名</label>
      </div></details>}
      {!draft && row.pathOverride !== null && <button type="button" className="sc-small" onClick={() => edit(index, { pathOverride: null })}>使用 URL 中的路径</button>}
      {rows.length > 1 && <button type="button" className="sc-small" onClick={() => setRows(current => current.filter((_, i) => i !== index))}>移除此目标</button>}
    </div>)}
    <button type="button" onClick={() => setRows(current => [...current, targetDraft()])}><Plus size={13} />添加目标</button>
  </fieldset>;
}
