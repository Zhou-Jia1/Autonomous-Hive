import { create } from 'zustand';
import type { HiveUser } from '../api/hiveApi';
import { useHive, useUi } from './stores';
import { initialHiveState } from './reducer';
import { telemetry } from '../../state/telemetry';

/**
 * Who is signed in to the hive backend. Only used when the console is connected
 * to that backend (transport info has an `api` base); the simulator has no accounts.
 *   unknown    not checked yet, or the backend is unreachable
 *   signed-out the backend requires a sign-in
 *   signed-in  `user` is set
 */
export type AccountStatus = 'unknown' | 'signed-out' | 'signed-in';

interface AccountStore {
  status: AccountStatus;
  user: HiveUser | null;
  revision: number;
  setUser(user: HiveUser | null): void;
}

export const accountScope = (state: { status: AccountStatus; user: HiveUser | null }) =>
  JSON.stringify([state.status, state.user?.tenant_id, state.user?.user_id, state.user?.role]);

export const useAccount = create<AccountStore>((set, get) => ({
  status: 'unknown',
  user: null,
  revision: 0,
  setUser: (user) => {
    const status: AccountStatus = user ? 'signed-in' : 'signed-out';
    const previous = get(), changed = accountScope(previous) !== accountScope({ user, status });
    if (changed) {
      // Revoke the prior view synchronously, including same-tenant account swaps.
      useHive.setState(s => ({ hive: initialHiveState(), connection: { ...s.connection,
        status: user ? 'connecting' : 'closed', detail: undefined } }));
      useUi.setState({ selected: null, highlighted: null, overlay: null, toasts: [] });
      telemetry.messages.length = 0;
    }
    set({ user, status, revision: previous.revision + Number(changed) });
  },
}));
