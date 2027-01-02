import { useState } from "react";
import { ChevronDown, GitBranch } from "lucide-react";
import type { Row } from "./api";

const scenarios: Record<string, string> = { chat: "对话回复", task: "蜂巢任务", coding: "编码交付", routine: "例行任务", review: "成果评审" };
function order(values: FormDataEntryValue[], previous: string[] = []) {
  const chosen = values.map(String);
  return [...previous.filter(value => chosen.includes(value)), ...chosen.filter(value => !previous.includes(value))];
}
export function modelRoutingBody(data: FormData, item: Row): Row {
  const model_routes: Row = {};
  for (const scenario of Object.keys(scenarios)) {
    const provider = data.get(`route-provider-${scenario}`); if (!provider) continue;
    const effort = data.get(`route-effort-${scenario}`);
    model_routes[scenario] = { provider_id: provider, api_format: data.get(`route-format-${scenario}`) || "openai", fallback_provider_ids: scenario === "chat" ? order(data.getAll(`route-fallback-${scenario}`), item.model_routes?.[scenario]?.fallback_provider_ids) : [], ...(effort ? { reasoning_effort: effort } : {}) };
  }
  return { fallback_provider_ids: order(data.getAll("fallback_provider_ids"), item.fallback_provider_ids), model_routes };
}

function Fallbacks({ name, providers, selected }: { name: string; providers: Row[]; selected: string[] }) {
  const ordered = [...providers].sort((a, b) => { const left = selected.indexOf(a.id), right = selected.indexOf(b.id); return (left < 0 ? 10000 : left) - (right < 0 ? 10000 : right); });
  return <div className="as-provider-checks">{ordered.map(provider => <label className="as-check" key={provider.id}><input type="checkbox" name={name} value={provider.id} defaultChecked={selected.includes(provider.id)} /><span>{provider.name}<small>{provider.model}</small></span></label>)}</div>;
}

export function ModelRoutingFields({ item, providers }: { item: Row; providers: Row[] }) {
  const [routes, setRoutes] = useState<Row>(item.model_routes || {});
  const [reserved, setReserved] = useState(Object.keys(item.model_routes || {}).filter(key => !scenarios[key]));
  const visible = providers.filter(provider => provider.enabled !== false);
  return <details className="as-routing-settings"><summary><GitBranch size={15} /><span>场景模型与备用连接</span><ChevronDown size={14} /></summary><div>
    <p className="as-muted">默认使用助理的模型连接。备用连接目前仅用于流式对话，按列表顺序安全切换；后台任务、例行任务、编码和评审使用各自选择的连接。</p>
    {reserved.length > 0 && <div className="as-notice">旧记录中的以下场景没有模型调用入口，保存时会移除预留配置。上下文压缩和记忆整理由确定性规则处理。{reserved.map(key => <div className="as-row" key={key}><span>{({ suggestions: "后续建议", compaction: "上下文压缩", memory: "记忆整理" } as Record<string, string>)[key] || key}</span><button type="button" onClick={() => setReserved(previous => previous.filter(value => value !== key))}>移除预留配置</button></div>)}</div>}
    <fieldset><legend>对话的备用模型</legend><Fallbacks name="fallback_provider_ids" providers={visible} selected={item.fallback_provider_ids || []} /></fieldset>
    {Object.entries(scenarios).map(([scenario, title]) => <section key={scenario} className="as-route-config"><label>{title}<select name={`route-provider-${scenario}`} value={routes[scenario]?.provider_id || ""} onChange={event => setRoutes(previous => ({ ...previous, [scenario]: { ...previous[scenario], provider_id: event.target.value } }))}><option value="">沿用助理默认连接</option>{visible.map(provider => <option key={provider.id} value={provider.id}>{provider.name} · {provider.model}</option>)}</select></label>{routes[scenario]?.provider_id && <><div className="as-form-grid"><label>调用协议<select name={`route-format-${scenario}`} defaultValue={item.model_routes?.[scenario]?.api_format || "openai"}><option value="openai">OpenAI Chat</option><option value="openai-responses">OpenAI Responses</option><option value="anthropic">Anthropic Messages</option></select></label><label>思考强度<select name={`route-effort-${scenario}`} defaultValue={item.model_routes?.[scenario]?.reasoning_effort || ""}><option value="">由模型决定</option><option value="minimal">最少</option><option value="low">较低</option><option value="medium">中等</option><option value="high">较高</option><option value="xhigh">最高</option></select></label></div>{scenario === "chat" && <fieldset><legend>此场景的备用模型</legend><Fallbacks name={`route-fallback-${scenario}`} providers={visible.filter(provider => provider.id !== routes[scenario]?.provider_id)} selected={item.model_routes?.[scenario]?.fallback_provider_ids || []} /></fieldset>}</>}</section>)}
  </div></details>;
}

