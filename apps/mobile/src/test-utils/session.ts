// Test identity helpers. The binding stands in for a GET /v1/session answer; it is synthetic, and tests that check
// authorization set their own owners explicitly rather than relying on the X-Dev-User value.
import { API_URL, DEV_USER } from '../api/client';
import { normalizeBaseUrl, session, type Binding, type SessionState } from '../auth/session';
import { INSTANCE } from './offline';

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

/** Default for every test (jest.afterEnv.js): verified as the synthetic development identity. */
export function resetTestAccess() {
  setTestAccess('verified', testBinding());
}
