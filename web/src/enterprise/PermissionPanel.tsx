import { useEffect, useRef, useState } from "react";
import { enterprise } from "./api";
import type { ObjectPermission, Organization, PermissionSubject, Schema, SubjectRule } from "./api";
import { actionNames, blankPolicy, ruleMode } from "./permission-model";
import "./access.css";

const subjectNames: Record<PermissionSubject["type"], string> = {
  owner: "记录所有者", admin: "当前管理员", member: "团队有效成员",
  user: "指定成员", unit: "部门任职成员", position: "岗位任职成员",
};

function SubjectRuleEditor({ label, rule, organization, onChange }: {
  label: string; rule: SubjectRule; organization: Organization; onChange: (rule: SubjectRule) => void;
}) {
  const mode = ruleMode(rule);
  const [type, setType] = useState<PermissionSubject["type"]>("owner");
  const [identifier, setIdentifier] = useState("");
  const options = type === "user" ? organization.members.filter((member) => member.enabled !== false).map((member) =>
    ({ id: member.user_id || member.id || "", name: `${member.name}${member.email ? ` · ${member.email}` : ""}` })) :
    type === "unit" ? organization.units.filter((unit) => unit.active !== false) :
      type === "position" ? organization.positions.filter((position) => position.active !== false) : [];
  const needsId = ["user", "unit", "position"].includes(type);
  const display = (subject: PermissionSubject) => {
    const subjects = subject.type === "user" ? organization.members.map((member) =>
      ({ id: member.user_id || member.id || "", name: member.name })) : subject.type === "unit" ?
      organization.units : subject.type === "position" ? organization.positions : [];
    return subject.id ? `${subjectNames[subject.type]}：${subjects.find((item) => item.id === subject.id)?.name || subject.id}` : subjectNames[subject.type];
  };
  function add() {
    if (needsId && !options.some((item) => item.id === identifier)) return;
    const subject: PermissionSubject = needsId ? { type, id: identifier } : { type };
    if (rule?.some((existing) => existing.type === subject.type && existing.id === subject.id)) return;
    onChange([...(rule || []), subject]);
  }
  return <div className="ent-permission-rule">
    <label>{label}<select aria-label={label} value={mode} onChange={(event) => onChange(event.target.value === "inherit" ? undefined :
      event.target.value === "deny" ? [] : [{ type: "owner" }, { type: "admin" }])}>
      <option value="inherit">沿用现有权限</option><option value="deny">禁止所有人</option><option value="custom">指定可操作范围</option>
    </select></label>
    {mode === "custom" && <>
      <ul className="ent-subjects">{rule?.map((subject, index) => <li key={`${subject.type}-${subject.id || index}`}>
        <span>{display(subject)}</span><button type="button" aria-label={`移除${display(subject)}`}
          onClick={() => onChange(rule.filter((_, i) => i !== index))}>×</button>
      </li>)}</ul>
      <div className="ent-subject-add"><select aria-label={`${label}授权类型`} value={type}
        onChange={(event) => { setType(event.target.value as PermissionSubject["type"]); setIdentifier(""); }}>
        {Object.entries(subjectNames).map(([key, name]) => <option value={key} key={key}>{name}</option>)}
      </select>{needsId && <select aria-label={`${label}指定对象`} value={identifier} onChange={(event) => setIdentifier(event.target.value)}>
        <option value="">请选择</option>{options.map((item) => <option key={item.id} value={item.id}>{item.name}</option>)}
      </select>}<button type="button" className="ent-button" disabled={needsId && !identifier} onClick={add}>加入范围</button></div>
    </>}
  </div>;
}

export function PermissionPanel({ schemas, organization, onChanged }: {
  schemas: Schema[]; organization: Organization; onChanged: () => void;
}) {
  const [key, setKey] = useState(schemas[0]?.key || "");
  const [policies, setPolicies] = useState<ObjectPermission[]>([]);
  const [draft, setDraft] = useState<ObjectPermission>(() => blankPolicy(key));
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState(false);
  const inFlight = useRef(false);
  const [revision, setRevision] = useState(0);
  useEffect(() => {
    const controller = new AbortController();
    setLoading(true); setError("");
    enterprise<ObjectPermission[]>("/permissions", { signal: controller.signal }).then((items) => {
      if (!controller.signal.aborted) setPolicies(items);
    }).catch((cause) => { if (!controller.signal.aborted) setError(cause.message); })
      .finally(() => { if (!controller.signal.aborted) setLoading(false); });
    return () => controller.abort();
  }, [revision]);
  useEffect(() => { setDraft(policies.find((policy) => policy.object_key === key) || blankPolicy(key)); }, [key, policies]);
  useEffect(() => { setNotice(""); }, [key]);
  const schema = schemas.find((item) => item.key === key);
  async function save() {
    if (inFlight.current || !schema || loading || error) return;
    inFlight.current = true; setBusy(true); setError(""); setNotice("");
    try {
      const saved = await enterprise<ObjectPermission>(`/permissions/${encodeURIComponent(key)}`, {
        method: "PUT", body: JSON.stringify({ version: draft.version, enabled: draft.enabled, actions: draft.actions, fields: draft.fields }),
      });
      setPolicies((items) => [...items.filter((policy) => policy.object_key !== key), saved]);
      setNotice("权限规则已保存。记录与流程读取将按新规则核对。");
      onChanged();
    } catch (cause) { setError((cause as Error).message); }
    finally { inFlight.current = false; setBusy(false); }
  }
  function setAction(action: string, rule: SubjectRule) {
    setDraft((current) => {
      const actions = { ...current.actions };
      if (rule === undefined) delete actions[action]; else actions[action] = rule;
      return { ...current, actions };
    });
  }
  function setField(field: string, action: "read" | "write", rule: SubjectRule) {
    setDraft((current) => {
      const item = { ...current.fields[field] };
      if (rule === undefined) delete item[action]; else item[action] = rule;
      const fields = { ...current.fields };
      if (!Object.keys(item).length) delete fields[field]; else fields[field] = item;
      return { ...current, fields };
    });
  }
  return <section className="ent-panel">
    <div className="ent-panel-title"><h2>业务对象与字段权限</h2><button className="ent-button" disabled={busy}
      onClick={() => setRevision((value) => value + 1)}>重新读取规则</button></div>
    <p className="ent-note">规则用于进一步收紧现有权限。未配置的规则沿用记录的本人／团队边界；部门与岗位按当前有效任职匹配。同一规则中任一范围命中即可，写入仍须具备原有编辑权限。新规则约束企业记录读取及后续流转；独立AI成果继续使用原有授权，已导出的文件由持有人管理。</p>
    <fieldset disabled={loading || busy}>
      <label>业务对象<select aria-label="权限业务对象" value={key} onChange={(event) => setKey(event.target.value)}>
        <option value="">请选择业务对象</option>{schemas.map((item) => <option key={item.key} value={item.key}>{item.name}</option>)}
      </select></label>
      {schema && <>
        <label className="ent-checkbox"><input type="checkbox" checked={draft.enabled} onChange={(event) => setDraft({ ...draft, enabled: event.target.checked })} />启用此对象的附加权限规则</label>
        <div className="ent-permission-grid">{Object.entries(actionNames).map(([action, name]) => <SubjectRuleEditor
          key={action} label={name} rule={draft.actions[action]} organization={organization} onChange={(rule) => setAction(action, rule)} />)}</div>
        <h3>字段读取与写入</h3><p className="ent-muted">隐藏字段不进入搜索与历史结果。无法读取完整业务数据时，流程审批和领域操作会被拒绝。</p>
        {schema.fields.map((field) => <details key={field.key} className="ent-field-rule">
          <summary>{field.label} <code>{field.key}</code> · {draft.fields[field.key] ? "已配置" : "沿用现有权限"}</summary>
          <div className="ent-permission-grid"><SubjectRuleEditor label={`${field.label}读取`} rule={draft.fields[field.key]?.read}
            organization={organization} onChange={(rule) => setField(field.key, "read", rule)} />
            <SubjectRuleEditor label={`${field.label}写入`} rule={draft.fields[field.key]?.write}
              organization={organization} onChange={(rule) => setField(field.key, "write", rule)} /></div>
        </details>)}
        <p className="ent-muted">规则版本：{draft.version || "尚未发布"}。空范围会拒绝所有人；如需恢复，请将该规则改为“沿用现有权限”。</p>
        <div className="ent-form-actions"><button type="button" className="ent-button primary" disabled={!!error} onClick={save}>
          {busy ? "正在保存…" : "保存权限规则"}</button></div>
      </>}
    </fieldset>
    {loading && <p className="ent-muted">正在读取权限规则…</p>}
    {error && <div className="ent-error" role="alert">{error} 请重新读取规则后重试。</div>}
    {notice && <p role="status" className="ent-note">{notice}</p>}
  </section>;
}
