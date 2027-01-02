import { useAccount } from './account';
import type { HiveHub } from './hub';
import { useHive } from './stores';

/** Invalidate copied business text and local view caches at authorization boundaries. */
export function watchPrivateViewReset(hub: Pick<HiveHub, 'subscribe'>, reset: () => void) {
  const offs = [
    useAccount.subscribe((state, previous) => { if (state.revision !== previous.revision) reset(); }),
    useHive.subscribe((state, previous) => { if (!state.hive.cluster && previous.hive.cluster) reset(); }),
    hub.subscribe(event => {
      if (event.type === 'cluster.snapshot' || event.type === 'agent.left' ||
          (event.type === 'agent.state' && event.data.projection_restricted)) reset();
    }),
  ];
  return () => offs.forEach(off => off());
}
