import { useEffect, useMemo, useRef, useState } from 'react';
import { Sonifier } from '../audio/sonifier';
import { HiveRenderer } from '../render/HiveRenderer';
import { webgl2Available, type Insets, type StageRenderer } from '../render/types';
import { useHub } from '../state/hub';
import { useHive, useUi } from '../state/stores';
import { CasteGlyph } from './CasteGlyph';
import { CASTE_META, STATE_LABEL } from './format';
import { Icon } from './Icon';
import { stage } from './stageApi';
import { agentName, systemText } from '../i18n/en';

/**
 * Hosts the visual engine. The 3D engine (three.js) is code-split and only
 * downloaded when used; without WebGL2 the 2D engine takes over.
 */
export function HiveStage({ insets }: { insets: Insets }) {
  const ref = useRef<HTMLCanvasElement>(null);
  const hub = useHub();
  const [hover, setHover] = useState<{ id: string; x: number; y: number } | null>(null);
  const wanted = useUi((s) => s.settings.renderer);
  const can3d = useMemo(() => webgl2Available(), []);
  const mode = wanted === '3d' && can3d ? '3d' : '2d';
  const insetsRef = useRef(insets);
  insetsRef.current = insets;

  useEffect(() => {
    const canvas = ref.current!;
    let renderer: StageRenderer | null = null;
    let disposed = false;
    const sonifier = new Sonifier(() => useHive.getState().hive);
    sonifier.setVolume(useUi.getState().settings.volume);
    stage.sonifier = sonifier;
    const hooks = {
      onHover: (id: string | null, x: number, y: number) => setHover(id ? { id, x, y } : null),
      onSelect: (id: string | null) => useUi.getState().select(id),
    };
    const getHive = () => useHive.getState().hive;

    const offHub = hub.subscribe((e) => {
      renderer?.ingest(e);
      sonifier.ingest(e);
    });
    const offUi = useUi.subscribe((s, p) => {
      if (s.settings !== p.settings) {
        renderer?.setSettings(s.settings);
        if (s.settings.volume !== p.settings.volume) sonifier.setVolume(s.settings.volume);
      }
      if (s.selected !== p.selected) renderer?.setSelected(s.selected);
      if (s.highlighted !== p.highlighted) renderer?.setHighlight(s.highlighted);
    });

    const attach = (r: StageRenderer) => {
      renderer = r;
      stage.renderer = r;
      r.setInsets(insetsRef.current);
      r.setSelected(useUi.getState().selected);
      r.start();
    };

    if (mode === '3d') {
      import('../render3d/Hive3D')
        .then(({ Hive3D }) => {
          if (disposed) return;
          try {
            attach(new Hive3D(canvas, getHive, useUi.getState().settings, hooks));
          } catch (err) {
            console.error('[alveary] 3D renderer failed, switching to 2D', err);
            useUi.getState().toast("3D view unavailable here, using the 2D map", 'warn');
            useUi.getState().setSetting('renderer', '2d');
          }
        })
        .catch(() => useUi.getState().setSetting('renderer', '2d'));
    } else {
      attach(new HiveRenderer(canvas, getHive, useUi.getState().settings, hooks));
    }

    return () => {
      disposed = true;
      offHub();
      offUi();
      (renderer as StageRenderer | null)?.dispose();
      sonifier.dispose();
      stage.renderer = null;
      stage.sonifier = null;
      setHover(null);
    };
  }, [hub, mode]);

  useEffect(() => {
    stage.renderer?.setInsets(insets);
  }, [insets]);

  return (
    <div className="stage">
      <canvas
        key={mode}
        ref={ref}
        className={`stage-canvas mode-${mode}`}
        role="img"
        aria-label="Honeycomb view of the agent colony. Each hexagon is an agent; use the Colony list for a text view."
      />
      {hover && <AgentTooltip {...hover} />}
    </div>
  );
}

function AgentTooltip({ id, x, y }: { id: string; x: number; y: number }) {
  const agent = useHive((s) => s.hive.agents[id]);
  const task = useHive((s) => (agent?.taskId ? s.hive.tasks[agent.taskId] : undefined));
  if (!agent) return null;
  const flipX = x > window.innerWidth - 300;
  const flipY = y > window.innerHeight - 160;
  return (
    <div
      className="tooltip"
      style={{
        left: x,
        top: y,
        transform: `translate(${flipX ? 'calc(-100% - 14px)' : '14px'}, ${flipY ? 'calc(-100% - 14px)' : '14px'})`,
      }}
    >
      <div className="tooltip-head">
        <span className={`c-${agent.caste}`}>
          <CasteGlyph caste={agent.caste} size={13} />
        </span>
        <strong>{agentName(agent.name)}</strong>
        <span className={`pill s-${agent.state}`}>{STATE_LABEL[agent.state]}</span>
      </div>
      <div className="tooltip-sub">
        {CASTE_META[agent.caste].role} · {agent.model ?? "model n/a"}
      </div>
      {task ? (
        <div className="tooltip-task">
          <span>{task.title}</span>
          <span className="mono">{Math.round(task.progress * 100)}%</span>
        </div>
      ) : (
        agent.detail && <div className="tooltip-task dim">{systemText(agent.detail)}</div>
      )}
    </div>
  );
}

export function StageControls() {
  const director = useUi((s) => s.settings.director);
  const setSetting = useUi((s) => s.setSetting);
  return (
    <div className="stage-controls" role="toolbar" aria-label="View controls">
      <button className="icon-btn" onClick={() => stage.renderer?.zoomBy(1.3)} title="Zoom in (+)" aria-label="Zoom in">
        <Icon name="plus" />
      </button>
      <button className="icon-btn" onClick={() => stage.renderer?.zoomBy(1 / 1.3)} title="Zoom out (−)" aria-label="Zoom out">
        <Icon name="minus" />
      </button>
      <button className="icon-btn" onClick={() => stage.renderer?.fit()} title="Fit colony (0)" aria-label="Fit colony in view">
        <Icon name="fit" />
      </button>
      <span className="divider" />
      <button
        className={`icon-btn wide ${director ? 'on' : ''}`}
        onClick={() => setSetting('director', !director)}
        aria-pressed={director}
        title="Auto director: camera follows activity (D)"
      >
        <Icon name="director" />
        <span>Auto</span>
      </button>
    </div>
  );
}

export function Legend() {
  const [open, setOpen] = useState(false);
  return (
    <div className={`legend ${open ? 'open' : ''}`}>
      <button className="legend-toggle" onClick={() => setOpen(!open)} aria-expanded={open}>
        <Icon name="layers" size={15} />
        <span>Legend</span>
      </button>
      {open && (
        <div className="legend-body">
          <div className="legend-col">
            <h4>Agent state</h4>
            {(['idle', 'thinking', 'acting', 'waiting', 'blocked', 'paused'] as const).map((s) => (
              <div key={s} className="legend-row">
                <i className={`swatch s-${s}`} />
                {STATE_LABEL[s]}
              </div>
            ))}
            <div className="legend-row">
              <i className="swatch fill" />
              
              Fill level = task progress
            </div>
          </div>
          <div className="legend-col">
            <h4>Messages</h4>
            {[
              ['delegate', "Delegation"],
              ['report', "Result"],
              ['query', "Query"],
              ['vote', "Vote / consensus"],
            ].map(([k, l]) => (
              <div key={k} className="legend-row">
                <i className={`line m-${k}`} />
                {l}
              </div>
            ))}
            <div className="legend-row">
              <i className="swatch trace" />
              
              Glow = recent activity
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
