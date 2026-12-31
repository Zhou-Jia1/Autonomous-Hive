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
import { Icon } from './Icon';
import { toggleSound } from './TopBar';
import { GROUP_LABEL } from '../i18n/en';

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

  const presets = [...PRESETS.map((p) => ({ id: p.id, name: p.name, blurb: p.blurb })), ...(mine ? [{ id: 'mine', name: "Mine", blurb: "Your saved default" }] : [])];

  const exportJson = () => JSON.stringify({ app: 'alveary', version: 1, preset, values: settings }, null, 2);

  const download = () => {
    const url = URL.createObjectURL(new Blob([exportJson()], { type: 'application/json' }));
    const a = document.createElement('a');
    a.href = url;
    a.download = `alveary-settings-${preset}.json`;
    a.click();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
    ui.toast("Settings exported", 'ok');
  };

  const copy = async () => {
    try {
      await navigator.clipboard.writeText(exportJson());
      ui.toast("Settings copied to clipboard", 'ok');
    } catch {
      setPaste(exportJson());
      ui.toast("Clipboard blocked — copy from the text box", 'warn');
    }
  };

  const importText = (text: string) => {
    try {
      const obj = JSON.parse(text) as { preset?: string; values?: unknown };
      const values = sanitizeSettings(obj && typeof obj === 'object' && 'values' in obj ? obj.values : obj, settings);
      ui.importSettings({ ...values, sound: settings.sound }, typeof obj.preset === 'string' ? obj.preset : undefined);
      setPaste(null);
      ui.toast("Settings imported", 'ok');
    } catch (err) {
      ui.toast(`Could not import: ${(err as Error).message}`, 'error');
    }
  };

  return (
    <aside className="drawer studio" aria-label="View settings">
      <header className="drawer-head">
        <div>
          <h2>View settings</h2>
          <p className="dim small">Tune the look and motion. Changes apply live and are remembered in this browser.</p>
        </div>
        <button className="icon-btn" onClick={() => ui.open(null)} aria-label="Close studio" title="Close (Esc)">
          <Icon name="close" />
        </button>
      </header>

      <div className="presets" role="radiogroup" aria-label="Presets">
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
              {preset === p.id && modified.size > 0 && <i className="mod-dot" title="modified" />}
            </span>
            <span className="preset-blurb">{p.blurb}</span>
          </button>
        ))}
      </div>

      <nav className="tabs" role="tablist" aria-label="Setting groups">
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
            placeholder={'Paste exported JSON, e.g. {"values": {...}}'}
            aria-label="Settings JSON"
            spellCheck={false}
          />
          <div className="row">
            <button className="btn primary" onClick={() => importText(paste)}>
              
              Apply
            </button>
            <button className="btn ghost" onClick={() => setPaste(null)}>
              
              Close
            </button>
          </div>
        </div>
      )}

      <footer className="drawer-foot">
        <button className="btn" onClick={download} title="Download as .json">
          <Icon name="download" size={15} />  Export
        </button>
        <button className="btn" onClick={() => void copy()}>
          <Icon name="copy" size={15} />  Copy
        </button>
        <button className="btn" onClick={() => fileRef.current?.click()}>
          <Icon name="upload" size={15} />  Import
        </button>
        <button className="btn ghost" onClick={() => setPaste('')}>
          
          Paste…
        </button>
        <span className="grow" />
        <button className="btn" onClick={() => (ui.saveAsMine(), ui.toast("Saved as your default", 'ok'))}>
          
          Save as default
        </button>
        <button
          className="btn ghost"
          title="Restore the active preset"
          onClick={() => ui.applyPreset(presetValues(preset, mine) ? preset : 'showcase')}
        >
          <Icon name="reset" size={15} />  Reset
        </button>
        <button
          className="btn ghost"
          title="Remove everything this page stored in your browser"
          onClick={() => (ui.forgetSaved(), ui.toast("Stored preferences cleared", 'ok'))}
        >
          
          Forget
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
            if (f.size > 64 * 1024) return ui.toast("File is too large to be a settings export", 'error');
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
    <label htmlFor={id} onDoubleClick={onReset} title={def.hint ? `${def.hint} · double-click to reset` : "Double-click to reset"}>
      {def.label}
      {modified && <i className="mod-dot" aria-label="modified" />}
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
  const text = r.format ? r.format(v) : `${Number.isInteger(r.step) ? v : v.toFixed(r.step < 0.1 ? 2 : 1)}${r.unit === 's' ? 's' : r.unit ?? ''}`;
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
