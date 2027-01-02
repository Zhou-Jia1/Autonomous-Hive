import { afterEach, describe, expect, it, vi } from 'vitest';
import { HiveApi, type RoutingSettings } from '../../src/zh/api/hiveApi';
import { useAccount } from '../../src/zh/state/account';

const api = new HiveApi('');
const saved: RoutingSettings = {
  version: 2,
  policy: {
    strategy: 'economy', review_strategy: 'priority', currency: 'CNY', max_estimated_cost: '0.0000008',
    max_output_tokens: 512, review_max_output_tokens: 1024, latency_target_ms: null,
  },
};
const user = (id: string) => ({ user_id: id, tenant_id: 'team', name: id, role: 'member', email: '' });

afterEach(() => {
  vi.unstubAllGlobals();
  useAccount.getState().setUser(null);
});

describe('model settings use authenticated same-origin model endpoints', () => {
  it('sends pricing without a secret, includes actor and revisions, and uses the preview endpoint', async () => {
    useAccount.getState().setUser(user('current'));
    const fetcher = vi.fn().mockImplementation(() => Response.json(saved));
    vi.stubGlobal('fetch', fetcher);
    await api.routing();
    await api.saveRouting(saved);
    await api.updateProvider('model/id', {
      expected_version: 7, priority: 3, routing: {
        api_format: 'openai-responses', reasoning_effort: 'medium',
        pricing: { currency: 'CNY', input_per_million: '0.0012', output_per_million: '0.123456789' },
      },
    });
    await api.routePreview(2000, true, 'colony');
    await api.routingUsage();
    expect(fetcher.mock.calls.map(([url, options]) => [url, options.method])).toEqual([
      ['/api/providers/routing', 'GET'], ['/api/providers/routing', 'PUT'],
      ['/api/providers/model%2Fid', 'PATCH'], ['/api/providers/route-preview', 'POST'],
      ['/api/providers/routing/usage?limit=5', 'GET'],
    ]);
    for (const [, opts] of fetcher.mock.calls) {
      expect(opts.credentials).toBe('same-origin');
      expect(opts.cache).toBe('no-store');
      expect(opts.headers['X-Expected-User-Id']).toBe('current');
    }
    expect(JSON.parse(fetcher.mock.calls[1][1].body)).toEqual(saved);
    const profile = JSON.parse(fetcher.mock.calls[2][1].body);
    expect(profile).not.toHaveProperty('api_key');
    expect(profile.expected_version).toBe(7);
    expect(profile.routing.pricing.output_per_million).toBe('0.123456789');
    expect(JSON.parse(fetcher.mock.calls[3][1].body)).toEqual({ input_tokens: 2000, is_verifier: true, mode: 'colony' });
  });

  it('does not render stale account usage and explains an unverifiable budget', async () => {
    useAccount.getState().setUser(user('a'));
    const fetcher = vi.fn().mockImplementation(() =>
      Response.json({ detail: { code: 'model_cost_budget' } }, { status: 409 }));
    vi.stubGlobal('fetch', fetcher);
    const pending = api.routingUsage();
    useAccount.getState().setUser(user('b'));
    await expect(pending).rejects.toMatchObject({ name: 'AbortError' });
    await expect(api.routePreview(3000, false, 'hive')).rejects.toThrow(/单价、币种/);
    expect(useAccount.getState().user?.user_id).toBe('b');
  });
});
