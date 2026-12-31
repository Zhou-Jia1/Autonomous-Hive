import { afterEach, describe, expect, it, vi } from 'vitest';
import { ApiError } from '../src/api/hiveApi';
import { agentName, systemText } from '../src/i18n/en';
import { fmtMs, fmtNum } from '../src/ui/format';
import { HiveHub } from '../src/state/hub';
import { DEFAULTS, initialSettings } from '../src/state/settings';
import { useUi } from '../src/state/stores';
import type { HiveTransport } from '../src/transport/types';

afterEach(() => vi.unstubAllGlobals());

describe('English presentation boundaries', () => {
  it('explains a saved but disabled model without changing the protocol result', async () => {
    const raw = { requestId: 'model-disabled', ok: false, error: 'Connect a model first (Setup → Model)' };
    const transport: HiveTransport = {
      info: { kind: 'websocket', label: 'Hive backend', api: '', canPause: false, canSetSpeed: false, canSetWorkload: false },
      connect() {}, disconnect() {}, onEvent: () => () => {}, onStatus: () => () => {}, send: async () => raw,
    };
    useUi.setState({ overlay: null, toasts: [] });
    const hub = new HiveHub(transport);
    try {
      const result = await hub.command({ type: 'objective.submit', text: '用户任务', priority: 'normal' });
      expect(result).toBe(raw);
      expect(useUi.getState().overlay).toBe('setup');
      expect(useUi.getState().toasts.at(-1)?.text).toContain('enabled model');
      expect(useUi.getState().toasts.at(-1)?.text).toContain('try again');
    } finally { hub.stop(); }
  });

  it('keeps custom names and unknown diagnostic details intact', () => {
    expect(agentName('Scout 01')).toBe('Scout 01');
    for (const name of ['Scout API Research', '用户的工蜂', '<script>custom</script>']) expect(agentName(name)).toBe(name);
    const detail = 'Gateway diagnostic E72: gpt-6.1-sol /v1/chat/completions';
    const error = new ApiError(502, detail);
    expect(error.status).toBe(502);
    expect(error.message).toBe(detail);
    expect(systemText('Authorization grant is revoked or expired')).toContain('revoked or expired');
  });

  it('uses English magnitude thresholds and duration units', () => {
    expect([900, 1e3, 1e4, 1e6, -1e8, 1e9].map(fmtNum))
      .toEqual(['900', '1.0K', '10.0K', '1.0M', '-100.0M', '1.0B']);
    expect([0, 27, 1600, 64000].map(fmtMs)).toEqual(['—', '27 ms', '1.6s', '1m 04s']);
  });

  it('retains saved camera preferences and preset identifiers after localization', () => {
    const stored = { preset: 'ops', values: { ...DEFAULTS, director: false, orbit: 0.35, theme: 'day' } };
    const getItem = vi.fn((key: string) => key === 'alveary.settings.v1' ? JSON.stringify(stored) : null);
    const setItem = vi.fn();
    vi.stubGlobal('localStorage', { getItem, setItem });
    expect(initialSettings('')).toEqual(stored);
    expect(setItem).not.toHaveBeenCalled();
    expect(DEFAULTS.director).toBe(true);
    expect(DEFAULTS.orbit).toBe(0.5);
  });
});
