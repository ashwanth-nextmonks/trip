// Test identity helpers. The binding stands in for a GET /v1/session answer; it is synthetic, and tests that check
// authorization set their own owners explicitly rather than relying on the X-Dev-User value.
import { API_URL, DEV_USER } from '../api/client';
import { normalizeBaseUrl, session, type Binding, type SessionState } from '../auth/session';
import { downloadPackage, type Progress } from '../offline/package';
import type { PackageStore } from '../offline/types';
import { INSTANCE, type Fake } from './offline';

export const testBinding = (over: Partial<Binding> = {}): Binding => ({
  v: 1,
  api_base_url: normalizeBaseUrl(API_URL),
  owner_id: DEV_USER,
  server_instance_id: INSTANCE,
  auth_mode: 'dev',
  verified_at: '2026-10-22T07:00:00.000Z',
  status: 'active',
  ...over,
});

/** Puts the app-wide session into `state` with `binding` (generation always changes). */
export function setTestAccess(state: SessionState, binding: Binding | null = state === 'none' || state === 'signed_out' ? null : testBinding(), apiBaseUrl?: string) {
  session.forceForTests(state, binding, apiBaseUrl ?? normalizeBaseUrl(API_URL));
}

/**
 * Seeds a copy as recorded by another identity. downloadPackage only records the session's own verified binding
 * (review LOW: repository trust), so when `io` was built with an explicit `server` the live test session is verified
 * as exactly that identity for the download and restored afterwards (a new generation, as for any reset). Without
 * an explicit `server` this is plain downloadPackage.
 */
export async function downloadAs(store: PackageStore, io: Fake, tripId: string, onProgress?: (p: Progress) => void) {
  const as = io.asServer;
  if (!as) return downloadPackage(store, io, tripId, onProgress);
  const prev = session.getAccessContext();
  const url = normalizeBaseUrl(as.apiBaseUrl);
  setTestAccess('verified', testBinding({ api_base_url: url, owner_id: as.ownerId, server_instance_id: as.serverInstanceId ?? INSTANCE }), url);
  try {
    return await downloadPackage(store, io, tripId, onProgress);
  } finally {
    session.forceForTests(prev.state, prev.binding, prev.apiBaseUrl);
  }
}

/** Default for every test (jest.afterEnv.js): verified as the synthetic development identity. */
export function resetTestAccess() {
  setTestAccess('verified', testBinding());
}
