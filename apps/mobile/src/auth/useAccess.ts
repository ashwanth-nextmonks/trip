import { useSyncExternalStore } from 'react';

import { getAccessContext, session, type AccessContext, type SessionState } from './session';

/** The current access context; re-renders on every session change. */
export function useAccessContext(): AccessContext {
  return useSyncExternalStore(session.subscribe, getAccessContext, getAccessContext);
}

/**
 * Generic explanation for a locked offline copy. Never names the owner, server, trip or dates: only the session
 * state decides which sentence is shown.
 */
export function lockedCopyMessage(state: SessionState): string {
  if (state === 'rejected') return 'Your session ended. Sign in again to open your offline copies.';
  if (state === 'none' || state === 'signed_out') return 'Sign in to open offline copies saved on this device.';
  return 'This copy was saved by a different sign-in or server.';
}
