import { useRef, useState, type CSSProperties } from 'react';
import {
  GROUPS,
  PARAMS,
  PRESETS,
  sanitizeSettings,
  type Group,
  type ParamDef,
  type RangeDef,
  type VisualSettings,
} from '../state/settings';
import { modifiedKeys, presetValues, useHive, useUi } from '../state/stores';
import { Icon } from '../../ui/Icon';
import { toggleSound } from './TopBar';
import { GROUP_LABEL } from '../../i18n/zh';

const SIM_ONLY = new Set(['simSpeed', 'workload']);

/** Live tuning drawer: presets, grouped controls, import / export. */
export function Studio() {
  const settings = useUi((s) => s.settings);
  const preset = useUi((s) => s.preset);
  const mine = useUi((s) => s.mine);
  const ui = useUi.getState();
  const info = useHive((s) => s.connection.info);
  const [group, setGroup] = useState<Group>('Look');
  const [paste, setPaste] = useState<string | null>(null);
  const fileRef = useRef<HTMLInputElement>(null);
  const modified = modifiedKeys();

  const presets = [...PRESETS.map((p) => ({ id: p.id, name: p.name, blurb: p.blurb })), ...(mine ? [{ id: 'mine', name: "我的预设", blurb: "你保存的默认设置" }] : [])];

  const exportJson = () => JSON.stringify({ app: 'alveary', version: 1, preset, values: settings }, null, 2);

  const download = () => {
    const url = URL.createObjectURL(new Blob([exportJson()], { type: 'application/json' }));
    const a = document.createElement('a');
    a.href = url;
    a.download = `alveary-settings-${preset}.json`;
    a.click();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
    ui.toast("设置已导出", 'ok');
  };

  const copy = async () => {
    try {
      await navigator.clipboard.writeText(exportJson());
      ui.toast("设置已复制到剪贴板", 'ok');
    } catch {
      setPaste(exportJson());
      ui.toast("剪贴板不可用，请从文本框复制", 'warn');
    }
  };

  const importText = (text: string) => {
    try {
      const obj = JSON.parse(text) as { preset?: string; values?: unknown };
      const values = sanitizeSettings(obj && typeof obj === 'object' && 'values' in obj ? obj.values : obj, settings);
      ui.importSettings({ ...values, sound: settings.sound }, typeof obj.preset === 'string' ? obj.preset : undefined);
      setPaste(null);
      ui.toast("设置已导入", 'ok');
    } catch (err) {
      ui.toast(`导入失败： ${(err as Error).message}`, 'error');
    }
  };

  return (
    <aside className="drawer studio" aria-label="视觉设置">
      <header className="drawer-head">
        <div>
          <h2>视觉设置</h2>
          <p className="dim small">调整外观和动态效果，修改会立即生效并保存在当前浏览器中。</p>
        </div>
        <button className="icon-btn" onClick={() => ui.open(null)} aria-label="关闭视觉设置" title="关闭（Esc）">
          <Icon name="close" />
        </button>
      </header>

      <div className="presets" role="radiogroup" aria-label="视觉预设">
        {presets.map((p) => (
          <button
            key={p.id}
            role="radio"
            aria-checked={preset === p.id}
            className={`preset ${preset === p.id ? 'on' : ''}`}
            onClick={() => ui.applyPreset(p.id)}
          >
            <span className="preset-name">
              {p.name}
              {preset === p.id && modified.size > 0 && <i className="mod-dot" title="已修改" />}
            </span>
            <span className="preset-blurb">{p.blurb}</span>
          </button>
        ))}
      </div>

      <nav className="tabs" role="tablist" aria-label="设置分类">
        {GROUPS.map((g) => (
          <button key={g} role="tab" aria-selected={group === g} className={group === g ? 'on' : ''} onClick={() => setGroup(g)}>
            {GROUP_LABEL[g]}
          </button>
        ))}
      </nav>

      <div className="drawer-body scroll">
        {PARAMS.filter((p) => p.group === group).map((p) => (
          <Control
            key={p.key}
            def={p}
            value={settings[p.key]}
            modified={modified.has(p.key)}
            disabled={SIM_ONLY.has(p.key) && !info?.canSetSpeed}
            onReset={() => {
              const ref = presetValues(preset, mine);
              if (ref) ui.setSetting(p.key, ref[p.key]);
            }}
          />
        ))}
      </div>

      {paste !== null && (
        <div className="paste">
          <textarea
            value={paste}
            onChange={(e) => setPaste(e.target.value)}
            placeholder={'粘贴导出的 JSON，例如 {"values": {...}}'}
            aria-label="JSON 格式设置"
            spellCheck={false}
          />
          <div className="row">
            <button className="btn primary" onClick={() => importText(paste)}>
              
              应用
            </button>
            <button className="btn ghost" onClick={() => setPaste(null)}>
              
              关闭
            </button>
          </div>
        </div>
      )}

      <footer className="drawer-foot">
        <button className="btn" onClick={download} title="下载为 JSON 文件">
          <Icon name="download" size={15} />  导出
        </button>
        <button className="btn" onClick={() => void copy()}>
          <Icon name="copy" size={15} />  复制
        </button>
        <button className="btn" onClick={() => fileRef.current?.click()}>
          <Icon name="upload" size={15} />  导入
        </button>
        <button className="btn ghost" onClick={() => setPaste('')}>
          
          粘贴…
        </button>
        <span className="grow" />
        <button className="btn" onClick={() => (ui.saveAsMine(), ui.toast("已保存为默认设置", 'ok'))}>
          
          设为默认
        </button>
        <button
          className="btn ghost"
          title="恢复当前预设"
          onClick={() => ui.applyPreset(presetValues(preset, mine) ? preset : 'showcase')}
        >
          <Icon name="reset" size={15} />  重置
        </button>
        <button
          className="btn ghost"
          title="清除此页面保存在浏览器中的偏好设置"
          onClick={() => (ui.forgetSaved(), ui.toast("已清除保存的偏好设置", 'ok'))}
        >
          
          清除偏好
        </button>
        <input
          ref={fileRef}
          type="file"
          accept="application/json,.json"
          hidden
          onChange={async (e) => {
            const f = e.target.files?.[0];
            e.target.value = '';
            if (!f) return;
            if (f.size > 64 * 1024) return ui.toast("设置文件过大，无法导入", 'error');
            importText(await f.text());
          }}
        />
      </footer>
    </aside>
  );
}

function Control({
  def,
  value,
  modified,
  disabled,
  onReset,
}: {
  def: ParamDef;
  value: VisualSettings[keyof VisualSettings];
  modified: boolean;
  disabled?: boolean;
  onReset: () => void;
}) {
  const set = useUi((s) => s.setSetting);
  const id = `ctl-${def.key}`;
  const label = (
    <label htmlFor={id} onDoubleClick={onReset} title={def.hint ? `${def.hint} · 双击可重置` : "双击可重置"}>
      {def.label}
      {modified && <i className="mod-dot" aria-label="已修改" />}
    </label>
  );

  if (def.kind === 'toggle') {
    const on = value as boolean;
    return (
      <div className={`control toggle ${disabled ? 'disabled' : ''}`}>
        {label}
        <button
          id={id}
          role="switch"
          aria-checked={on}
          disabled={disabled}
          className={`switch ${on ? 'on' : ''}`}
          onClick={() => (def.key === 'sound' ? void toggleSound() : set(def.key, !on as never))}
        >
          <i />
        </button>
        {def.hint && <small className="hint">{def.hint}</small>}
      </div>
    );
  }
  if (def.kind === 'choice') {
    return (
      <div className={`control choice ${disabled ? 'disabled' : ''}`}>
        {label}
        <div className="seg" role="radiogroup" id={id}>
          {def.options.map((o) => (
            <button
              key={o.value}
              role="radio"
              aria-checked={value === o.value}
              className={value === o.value ? 'on' : ''}
              onClick={() => set(def.key, o.value as never)}
              disabled={disabled}
            >
              {o.label}
            </button>
          ))}
        </div>
        {def.hint && <small className="hint">{def.hint}</small>}
      </div>
    );
  }
  const r = def as RangeDef;
  const v = value as number;
  const pct = ((v - r.min) / (r.max - r.min)) * 100;
  const text = r.format ? r.format(v) : `${Number.isInteger(r.step) ? v : v.toFixed(r.step < 0.1 ? 2 : 1)}${r.unit === 's' ? '秒' : r.unit ?? ''}`;
  return (
    <div className={`control range ${disabled ? 'disabled' : ''}`}>
      {label}
      <output className="mono" htmlFor={id}>
        {text}
      </output>
      <input
        id={id}
        type="range"
        min={r.min}
        max={r.max}
        step={r.step}
        value={v}
        disabled={disabled}
        style={{ '--pct': `${pct}%` } as CSSProperties}
        onChange={(e) => set(def.key, Number(e.target.value) as never)}
      />
      {def.hint && <small className="hint">{def.hint}</small>}
    </div>
  );
}
