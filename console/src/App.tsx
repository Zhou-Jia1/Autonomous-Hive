import { useEffect, useMemo, useSyncExternalStore, type CSSProperties } from 'react';
import { useHub } from './state/hub';
import { useAccount } from './state/account';
import { HiveAccess } from './ui/AuthGate';
import { useHive, useUi, type MobileTab } from './state/stores';
import { ColonyPanel } from './ui/ColonyPanel';
import { CommandPalette } from './ui/CommandPalette';
import { FeedPanel } from './ui/FeedPanel';
import { HelpOverlay, Toasts } from './ui/HelpOverlay';
import { HiveStage, Legend, StageControls } from './ui/HiveStage';
import { Icon, type IconName } from './ui/Icon';
import { Inspector } from './ui/Inspector';
import { Captions, IntroCard } from './ui/Narration';
import { HiveConversation } from './ui/chat/HiveConversation';
import { ObjectivesPanel } from './ui/ObjectivesPanel';
import { Deck } from './ui/Deck';
import { Setup } from './ui/Setup';
import { Studio } from './ui/Studio';
import { DataBadge, TopBar } from './ui/TopBar';
import { useHotkeys } from './ui/useHotkeys';

/** Geometry shared by CSS (via custom properties) and the renderer insets. */
const L = { gap: 14, top: 56, left: 272, right: 348, deck: 196, pulse: 88 };

function useMedia(query: string) {
  return useSyncExternalStore(
    (cb) => {
      const mq = matchMedia(query);
      mq.addEventListener('change', cb);
      return () => mq.removeEventListener('change', cb);
    },
    () => matchMedia(query).matches,
  );
}

export function App({ warning }: { warning?: string }) {
  const hub = useHub();
  const chrome = useUi((s) => s.chrome);
  const leftRail = useUi((s) => s.leftRail);
  const rightRail = useUi((s) => s.rightRail);
  const overlay = useUi((s) => s.overlay);
  const selected = useUi((s) => s.selected);
  const theme = useUi((s) => s.settings.theme);
  const simSpeed = useUi((s) => s.settings.simSpeed);
  const workload = useUi((s) => s.settings.workload);
  const simPaused = useUi((s) => s.simPaused);
  const deckOpen = useUi((s) => s.deckOpen);
  const narrow = useMedia('(max-width: 900px)');
  const api = useHive((s) => s.connection.info?.api);
  const revision = useAccount((s) => s.revision);
  const signedIn = useAccount((s) => s.status === 'signed-in');
  useHotkeys();

  useEffect(() => {
    document.documentElement.dataset.theme = theme;
    document.querySelector('meta[name="theme-color"]')?.setAttribute('content', theme === 'day' ? '#f4eee2' : '#0b0907');
  }, [theme]);
  useEffect(() => hub.transport.setSpeed?.(simSpeed), [hub, simSpeed]);
  useEffect(() => hub.transport.setWorkload?.(workload), [hub, workload]);
  useEffect(() => hub.transport.setPaused?.(simPaused), [hub, simPaused]);
  useEffect(() => {
    if (warning) useUi.getState().toast(warning, 'warn');
  }, [warning]);

  const showLeft = chrome && !narrow && leftRail;
  const showRight = chrome && !narrow && (rightRail || !!selected);
  const insets = useMemo(() => {
    if (!chrome) return { left: 0, right: 0, top: 0, bottom: 0 };
    if (narrow) return { left: 0, right: 0, top: 64, bottom: 72 };
    return {
      left: showLeft ? L.left + L.gap * 2 : 0,
      right: showRight ? L.right + L.gap * 2 : 0,
      top: L.top + L.gap * 2,
      bottom: (deckOpen ? L.deck : L.pulse) + L.gap * 2,
    };
  }, [chrome, narrow, showLeft, showRight, deckOpen]);

  const cls = ['app', chrome ? '' : 'clean', narrow ? 'narrow' : 'wide', showLeft ? 'has-left' : '', showRight ? 'has-right' : '']
    .filter(Boolean)
    .join(' ');

  return (
    <div className={cls} style={{ '--pulse': `${deckOpen ? L.deck : L.pulse}px` } as CSSProperties}>
      <HiveStage insets={insets} />
      {chrome ? (
        <>
          <TopBar />
          {showLeft && (
            <aside className="rail left">
              <ColonyPanel />
            </aside>
          )}
          {showRight && !selected && (
            <aside className="rail right">
              <FeedPanel />
              <ObjectivesPanel />
            </aside>
          )}
          {!narrow && <Deck />}
          <div className="stage-ui">
            <Legend />
            <StageControls />
          </div>
          {narrow && <MobileDock />}
        </>
      ) : (
        <div className="clean-badge">
          <DataBadge />
          <button className="ghost-hint" onClick={() => useUi.getState().setChrome(true)}>
            Press <kbd>H</kbd> to show the interface
          </button>
        </div>
      )}
      {import.meta.env.MODE !== 'offline' && <IntroCard />}
      <Captions />
      {(import.meta.env.MODE === 'offline' || (api !== undefined && signedIn)) &&
        <HiveConversation key={revision} base={api ?? ''} hidden={!chrome} />}
      {selected && <Inspector />}
      {overlay === 'studio' && <Studio />}
      {overlay === 'command' && <CommandPalette />}
      {overlay === 'help' && <HelpOverlay />}
      {overlay === 'setup' && api !== undefined && <Setup />}
      {api !== undefined && <HiveAccess base={api} />}
      <Toasts />
    </div>
  );
}

const TABS: [Exclude<MobileTab, null>, string, IconName][] = [
  ['colony', "Colony", 'layers'],
  ['feed', "Feed", 'bolt'],
  ['objectives', "Objectives", 'check'],
];

function MobileDock() {
  const tab = useUi((s) => s.mobileTab);
  const set = useUi((s) => s.setMobileTab);
  const open = useUi((s) => s.open);
  const hiveApi = useHive((s) => s.connection.info?.api);
  const signedIn = useAccount((s) => s.status === 'signed-in');
  return (
    <>
      {tab && (
        <div className="sheet" role="dialog" aria-label={TABS.find(([id]) => id === tab)?.[1]}>
          <button className="sheet-grip" onClick={() => set(null)} aria-label="Close panel">
            <i />
          </button>
          {tab === 'colony' && <ColonyPanel />}
          {tab === 'feed' && <FeedPanel />}
          {tab === 'objectives' && <ObjectivesPanel />}
        </div>
      )}
      <nav className="dock" aria-label="Panels">
        {TABS.map(([id, label, icon]) => (
          <button key={id} className={tab === id ? 'on' : ''} onClick={() => set(tab === id ? null : id)} aria-pressed={tab === id}>
            <Icon name={icon} size={18} />
            <span>{label}</span>
          </button>
        ))}
        {hiveApi !== undefined && signedIn ? (
          <button onClick={() => open('setup')}>
            <Icon name="power" size={18} />
            <span>Settings</span>
          </button>
        ) : (
          <button onClick={() => open('studio')}>
            <Icon name="sliders" size={18} />
            <span>View settings</span>
          </button>
        )}
      </nav>
    </>
  );
}
