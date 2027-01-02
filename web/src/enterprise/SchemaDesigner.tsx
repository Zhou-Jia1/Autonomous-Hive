import { useState } from "react";
import type { FormEvent } from "react";
import { ArrowDown, ArrowUp, Plus, Trash2 } from "lucide-react";
import { create, patch } from "./api";
import type { FieldDefinition, Schema } from "./api";
import { publishedFields } from "./schema-model";

type EditableField = FieldDefinition & { localId: string };
const kinds: Array<[FieldDefinition["type"], string]> = [
  ["string", "短文本"], ["text", "长文本"], ["number", "数字"], ["integer", "整数"], ["decimal", "精确数值"],
  ["boolean", "是/否"], ["date", "日期"], ["enum", "枚举选项"],
];

function draft(field?: FieldDefinition): EditableField {
  return { key: "", label: "", type: "string", required: false, ...field, localId: crypto.randomUUID() };
}

export function SchemaDesigner({ schemas, onClose, onSaved }: {
  schemas: Schema[]; onClose: () => void; onSaved: () => void;
}) {
  const [selected, setSelected] = useState("");
  const [key, setKey] = useState("");
  const [name, setName] = useState("");
  const [description, setDescription] = useState("");
  const [fields, setFields] = useState<EditableField[]>([draft()]);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const schema = schemas.find(item => item.key === selected);

  function choose(value: string) {
    const item = schemas.find(candidate => candidate.key === value);
    setSelected(value); setKey(item?.key || ""); setName(item?.name || "");
    setDescription(item?.description || ""); setFields(item ? item.fields.map(draft) : [draft()]); setError("");
  }
  function edit(id: string, changes: Partial<EditableField>) {
    setFields(current => current.map(field => field.localId === id ? { ...field, ...changes } : field));
  }
  function move(index: number, delta: number) {
    setFields(current => { const result = [...current]; const target = index + delta;
      if (target >= 0 && target < result.length) [result[index], result[target]] = [result[target], result[index]];
      return result; });
  }
  async function submit(event: FormEvent) {
    event.preventDefault(); setError("");
    if (!/^[a-z][a-z0-9_]{0,63}$/.test(key)) { setError("对象标识需以小写字母开头，仅含小写字母、数字和下划线。"); return; }
    const keys = fields.map(field => field.key);
    if (new Set(keys).size !== keys.length) { setError("字段标识不能重复。"); return; }
    if (!fields.length) { setError("至少需要一个业务字段。"); return; }
    try {
      const published = publishedFields(fields.map(({ localId: _localId, ...field }) => field));
      setBusy(true);
      if (schema) await patch(`/schemas/${encodeURIComponent(schema.key)}`, {
        version: schema.version, name, description, fields: published,
      });
      else await create("/schemas", { key, name, description, fields: published });
      onSaved();
    } catch (cause) { setError((cause as Error).message); }
    finally { setBusy(false); }
  }

  return <form onSubmit={submit}>
    <fieldset disabled={busy}>
      <label>对象设计模式<select aria-label="对象设计模式" value={selected} onChange={event => choose(event.target.value)}>
        <option value="">创建自定义业务对象</option>
        {schemas.map(item => <option key={item.key} value={item.key}>{item.name} · 版本 {item.revision}</option>)}
      </select></label>
      <div className="ent-note">新版本用于新建记录。旧记录保留原字段与数据，只有明确选择迁移并通过校验后才升级。切换对象会替换当前编辑内容。</div>
      <div className="ent-form-grid">
        <label>对象标识<input aria-label="对象标识" required disabled={!!schema} maxLength={64} value={key} onChange={event => setKey(event.target.value)} placeholder="例如 equipment_request"/></label>
        <label>对象名称<input aria-label="对象名称" required maxLength={100} value={name} onChange={event => setName(event.target.value)}/></label>
      </div>
      <label>业务说明<textarea aria-label="业务说明" maxLength={2000} value={description} onChange={event => setDescription(event.target.value)}/></label>
      {fields.map((field, index) => <section className="ent-panel" key={field.localId} style={{ padding: 16, marginTop: 16 }}>
        <header className="ent-toolbar"><strong>字段 {index + 1}</strong><div className="ent-actions">
          <button type="button" className="ent-icon" disabled={index === 0} aria-label={`上移字段${index + 1}`} onClick={() => move(index, -1)}><ArrowUp size={16}/></button>
          <button type="button" className="ent-icon" disabled={index === fields.length - 1} aria-label={`下移字段${index + 1}`} onClick={() => move(index, 1)}><ArrowDown size={16}/></button>
          <button type="button" className="ent-icon" disabled={fields.length === 1} aria-label={`删除字段${index + 1}`} onClick={() => setFields(current => current.filter(item => item.localId !== field.localId))}><Trash2 size={16}/></button>
        </div></header>
        <div className="ent-form-grid">
          <label>字段标识<input required pattern="[a-z][a-z0-9_]{0,63}" maxLength={64} value={field.key} onChange={event => edit(field.localId, { key: event.target.value })}/></label>
          <label>字段名称<input required maxLength={100} value={field.label} onChange={event => edit(field.localId, { label: event.target.value })}/></label>
          <label>字段类型<select value={field.type} onChange={event => edit(field.localId, { type: event.target.value as FieldDefinition["type"], minimum: undefined, maximum: undefined, decimal_places: undefined, reference_key: null })}>{kinds.map(([value, label]) => <option value={value} key={value}>{label}</option>)}</select></label>
          {field.type === "enum" && <label>选项（每行一个）<textarea required value={(field.options || []).map(option => typeof option === "string" ? option : option.value).join("\n")} onChange={event => edit(field.localId, { options: event.target.value.split("\n") })}/></label>}
          {["number", "integer"].includes(field.type) && <>
            <label>最小值<input type="number" step="any" value={field.minimum ?? ""} onChange={event => edit(field.localId, { minimum: event.target.value === "" ? undefined : Number(event.target.value) })}/></label>
            <label>最大值<input type="number" step="any" value={field.maximum ?? ""} onChange={event => edit(field.localId, { maximum: event.target.value === "" ? undefined : Number(event.target.value) })}/></label>
          </>}
          {field.type === "decimal" && <>
            <label>最小值<input type="text" inputMode="decimal" maxLength={80} value={field.minimum ?? ""} onChange={event => edit(field.localId, { minimum: event.target.value === "" ? undefined : event.target.value })}/></label>
            <label>最大值<input type="text" inputMode="decimal" maxLength={80} value={field.maximum ?? ""} onChange={event => edit(field.localId, { maximum: event.target.value === "" ? undefined : event.target.value })}/></label>
            <label>小数位数上限<input type="number" min={0} max={78} step={1} value={field.decimal_places ?? ""} placeholder="不限制" onChange={event => edit(field.localId, { decimal_places: event.target.value === "" ? undefined : Number(event.target.value) })}/><small>留空不限制；填写0表示只允许整数。</small></label>
          </>}
          {["string", "text"].includes(field.type) && <label>长度上限<input type="number" min={1} max={100000} value={field.max_length ?? 20000} onChange={event => edit(field.localId, { max_length: Number(event.target.value) })}/></label>}
          {field.type === "string" && <label>关联业务对象<select value={field.reference_key || ""} onChange={event => edit(field.localId, { reference_key: event.target.value || null })}><option value="">普通文本，不关联</option>{schemas.map(item => <option key={item.key} value={item.key}>{item.name}</option>)}</select></label>}
        </div>
        <label className="ent-checkbox"><input type="checkbox" checked={!!field.required} onChange={event => edit(field.localId, { required: event.target.checked })}/>必填字段</label>
        <label className="ent-checkbox"><input type="checkbox" checked={!!field.unique} onChange={event => edit(field.localId, { unique: event.target.checked })}/>有效业务记录中保持唯一</label>
      </section>)}
      <button type="button" className="ent-button" disabled={fields.length >= 100} onClick={() => setFields(current => [...current, draft()])}><Plus size={16}/>添加字段</button>
      {error && <div className="ent-error" role="alert">{error}</div>}
      <div className="ent-form-actions"><button type="button" className="ent-button" onClick={onClose}>取消</button><button className="ent-button primary" disabled={busy}>{busy ? "正在发布…" : schema ? `发布版本 ${schema.revision + 1}` : "创建业务对象"}</button></div>
    </fieldset>
  </form>;
}
