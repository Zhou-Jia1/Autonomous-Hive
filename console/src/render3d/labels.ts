import type { AgentView } from '../state/reducer';
import type { Task } from '../protocol/schema';
import { shortCode } from '../render/HiveRenderer';

export interface LabelSpec {
  id: string;
  x: number;
  y: number;
  /** 0..1, used for depth fading */
  depth: number;
  agent: AgentView;
  task?: Task;
  /** Show the task line and progress bar. */
  rich: boolean;
  emphasis: 'selected' | 'hover' | 'normal';
}

const STATE_WORD: Record<AgentView['state'], string> = {
  idle: "Idle",
  thinking: "Thinking",
  acting: "Running",
  waiting: "Waiting",
  blocked: "Blocked",
  paused: "Paused",
  offline: "Offline",
};

/**
 * Floating HTML tags anchored to cells. Plain DOM (not React) so positions can
 * be updated every frame without re-rendering the app.
 */
export class LabelLayer {
  readonly root: HTMLDivElement;
  private pool: { el: HTMLDivElement; key: string; html: string }[] = [];

  constructor(parent: HTMLElement) {
    this.root = document.createElement('div');
    this.root.className = 'tag-layer';
    this.root.setAttribute('aria-hidden', 'true');
    parent.appendChild(this.root);
  }

  update(specs: LabelSpec[]) {
    while (this.pool.length < specs.length) {
      const el = document.createElement('div');
      el.className = 'tag';
      this.root.appendChild(el);
      this.pool.push({ el, key: '', html: '' });
    }
    for (let i = 0; i < this.pool.length; i++) {
      const slot = this.pool[i];
      const s = specs[i];
      if (!s) {
        if (slot.el.style.display !== 'none') slot.el.style.display = 'none';
        continue;
      }
      const a = s.agent;
      const pct = s.task ? Math.round(s.task.progress * 100) : 0;
      const html =
        `<span class="tag-head"><i class="tag-hex"></i><b>${a.caste === 'orchestrator' ? "Orchestrator" : shortCode(a.id)}</b>` +
        `<span class="tag-state">${a.projection_restricted ? 'Limited view' : STATE_WORD[a.state]}</span></span>` +
        (s.rich && s.task
          ? `<span class="tag-task">${escapeHtml(s.task.title)}</span><span class="tag-bar"><i style="width:${pct}%"></i></span>`
          : s.task && a.state === 'acting'
            ? `<span class="tag-bar"><i style="width:${pct}%"></i></span>`
            : '');
      if (html !== slot.html) {
        slot.el.innerHTML = html;
        slot.html = html;
      }
      const cls = `tag c-${a.caste} s-${a.state} e-${s.emphasis}`;
      if (slot.el.className !== cls) slot.el.className = cls;
      slot.el.style.display = '';
      slot.el.style.transform = `translate3d(${s.x.toFixed(1)}px, ${s.y.toFixed(1)}px, 0) translate(-50%, -100%)`;
      slot.el.style.opacity = String(s.emphasis === 'normal' ? Math.max(0.35, 1 - s.depth * 0.9) : 1);
      slot.el.style.zIndex = s.emphasis === 'selected' ? '3' : s.emphasis === 'hover' ? '2' : '1';
    }
  }

  dispose() {
    this.root.remove();
  }
}

function escapeHtml(s: string) {
  return s.replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' })[c]!);
}
