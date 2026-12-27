import { useEffect } from 'react';
import { useAccount } from '../state/account';
import { useHive, useUi } from '../state/stores';
import { stage, toggleFullscreen } from './stageApi';
import { toggleSound } from './TopBar';

/** Global keyboard shortcuts. Ignored while typing in form fields. */
export function useHotkeys() {
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      const ui = useUi.getState();
      const target = e.target as HTMLElement | null;
      // The sign-in gate owns the keyboard until a session exists.
      if (useAccount.getState().status === 'signed-out') return;
      if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === 'k') {
        e.preventDefault();
        ui.toggle('command');
        return;
      }
      if (e.metaKey || e.ctrlKey || e.altKey) return;
      if (target?.closest('input, textarea, select, [contenteditable="true"]')) return;

      if (e.key === 'Escape') {
        if (ui.overlay) ui.open(null);
        else if (ui.selected) ui.select(null);
        else if (ui.mobileTab) ui.setMobileTab(null);
        else if (!ui.chrome) ui.setChrome(true);
        return;
      }
      if (ui.overlay === 'command') return;

      switch (e.key) {
        case 'k':
        case 'K':
        case '/':
          e.preventDefault();
          ui.open('command');
          break;
        case 't':
        case 'T':
          ui.toggle('studio');
          break;
        case '?':
          ui.toggle('help');
          break;
        case 's':
        case 'S':
          if (useHive.getState().connection.info?.api !== undefined) ui.toggle('setup');
          break;
        case 'f':
        case 'F':
          toggleFullscreen();
          break;
        case 'd':
        case 'D':
          ui.setSetting('director', !ui.settings.director);
          ui.toast(ui.settings.director ? '自动运镜已关闭' : '自动运镜已开启');
          break;
        case '0':
          stage.renderer?.fit();
          break;
        case '+':
        case '=':
          stage.renderer?.zoomBy(1.3);
          break;
        case '-':
        case '_':
          stage.renderer?.zoomBy(1 / 1.3);
          break;
        case '[':
          ui.setRails(!ui.leftRail, undefined);
          break;
        case ']':
          ui.setRails(undefined, !ui.rightRail);
          break;
        case 'b':
        case 'B':
          ui.toggleDeck();
          break;
        case 'h':
        case 'H':
          ui.setChrome(!ui.chrome);
          break;
        case 'm':
        case 'M':
          void toggleSound();
          break;
        case ' ': {
          if (target?.closest('button, a, [role="switch"]')) return;
          e.preventDefault();
          if (useHive.getState().connection.info?.canPause) {
            ui.setSimPaused(!ui.simPaused);
            ui.toast(ui.simPaused ? '模拟已恢复' : '模拟已暂停');
          } else ui.toast('请在任务管理中暂停实际任务，模拟暂停键仅适用于模拟数据。', 'warn');
          break;
        }
      }
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, []);
}
