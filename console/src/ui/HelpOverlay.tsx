import { BRAND } from '../config/brand';
import { useHive, useUi } from '../state/stores';
import { CasteGlyph } from './CasteGlyph';
import { CASTE_META, CASTE_ORDER } from './format';
import { Icon } from './Icon';

const KEYS: [string, string][] = [
  ["K 或 /", "新建目标或打开命令面板"],
  ['T', "视觉设置"],
  ['S', "系统设置，仅用于真实后端"],
  ['D', "开启或关闭自动运镜"],
  ['0', "显示完整蜂群"],
  ['+  −', "缩放"],
  ["拖拽 · 右键拖拽 · 滚轮", "旋转 · 平移 · 缩放（3D）"],
  ["单击 · 双击", "查看或定位工蜂"],
  ['[  ]', "显示或隐藏左右面板"],
  ['B', "展开或收起运行监测面板"],
  ['H', "隐藏界面，进入纯净视图"],
  ['空格', "暂停模拟"],
  ['M', "开启或关闭提示音"],
  ['F', "全屏"],
  ['Esc', "关闭或取消选择"],
];

export function HelpOverlay() {
  const close = () => useUi.getState().open(null);
  const info = useHive((s) => s.connection.info);
  return (
    <div className="modal-backdrop" onMouseDown={(e) => e.target === e.currentTarget && close()}>
      <div className="help" role="dialog" aria-modal="true" aria-label="帮助">
        <header className="drawer-head">
          <div>
            <h2>{BRAND.name}</h2>
            <p className="dim small">{BRAND.tagline}</p>
          </div>
          <button className="icon-btn" onClick={close} aria-label="关闭帮助" autoFocus>
            <Icon name="close" />
          </button>
        </header>
        <div className="help-grid">
          <section>
            <h3>快捷键</h3>
            <dl className="keys">
              {KEYS.map(([k, d]) => (
                <div key={k}>
                  <dt>
                    {k.split('  ').map((p) => (
                      <kbd key={p}>{p}</kbd>
                    ))}
                  </dt>
                  <dd>{d}</dd>
                </div>
              ))}
            </dl>
          </section>
          <section>
            <h3>如何查看蜂巢</h3>
            <p className="small">
              
              每个六边形代表一只工蜂。协调蜂位于中心，其他工蜂按分工分布。工蜂工作时蜂房会发光，并随任务进度 <b>从底部逐渐填满</b>  。蜂房之间的光迹表示通信，底部的热力痕迹表示最近发生工作的区域。
            </p>
            <ul className="castes">
              {CASTE_ORDER.map((c) => (
                <li key={c} className={`c-${c}`}>
                  <CasteGlyph caste={c} size={16} />
                  <b>{CASTE_META[c].one}</b>
                  <span className="dim">{CASTE_META[c].role}</span>
                </li>
              ))}
            </ul>
            <h3>数据来源</h3>
            <p className="small">
              
              已连接： <b>{info?.label ?? '—'}</b>。顶部标记始终说明当前是模拟数据还是真实数据。可使用 <code>?source=ws&amp;url=wss://host/hive</code>  连接支持 Hive Protocol v1 的集群。
            </p>
            <h3>关于</h3>
            <p className="small dim">
              
              采用原创设计与代码，Space Grotesk 和 IBM Plex Mono 字体按 SIL 开放字体许可随本地资源提供，不请求第三方字体服务。提示音由浏览器合成，默认关闭。
            </p>
          </section>
        </div>
      </div>
    </div>
  );
}

export function Toasts() {
  const toasts = useUi((s) => s.toasts);
  const dismiss = useUi((s) => s.dismiss);
  return (
    <div className="toasts" role="status" aria-live="polite">
      {toasts.map((t) => (
        <button key={t.id} className={`toast t-${t.tone}`} onClick={() => dismiss(t.id)}>
          <Icon name={t.tone === 'error' || t.tone === 'warn' ? 'alert' : 'check'} size={15} />
          {t.text}
        </button>
      ))}
    </div>
  );
}
