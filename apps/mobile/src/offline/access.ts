/**
 * Who may read an offline copy (WP-OFFLINE-GAPS approved access policy). Pure: no I/O, no decryption.
 *
 * A copy's namespace is (API base URL, owner id from the server, server instance id, trip id). It is readable only
 * while the session is `verified` or `offline_trusted`, the binding is for the API URL this build talks to, and all
 * three identity fields stored on the copy are known and equal the binding's. Anything else is locked; a copy with
 * any unknown (NULL) identity field is never adopted by the current account.
 */
import { accessAllowedState, type AccessContext } from '../auth/session';
import type { CopyIdentity } from './types';

export type LockReason = 'no_identity' | 'signed_out' | 'rejected' | 'other_owner' | 'other_server' | 'unknown_origin';
export type AccessDecision = { allowed: true } | { allowed: false; reason: LockReason };

/** `reason` is for tests and logs only; the UI never shows which owner or server a copy belongs to. */
export function decideAccess(copy: CopyIdentity, ctx: Pick<AccessContext, 'state' | 'binding' | 'apiBaseUrl'>): AccessDecision {
  if (ctx.state === 'signed_out') return { allowed: false, reason: 'signed_out' };
  if (ctx.state === 'rejected') return { allowed: false, reason: 'rejected' };
  const b = ctx.binding;
  if (!accessAllowedState(ctx.state) || !b || b.api_base_url !== ctx.apiBaseUrl) return { allowed: false, reason: 'no_identity' };
  if (copy.api_base_url === null || copy.owner_id === null || copy.server_instance_id === null) {
    return { allowed: false, reason: 'unknown_origin' };
  }
  if (copy.api_base_url !== b.api_base_url || copy.server_instance_id !== b.server_instance_id) return { allowed: false, reason: 'other_server' };
  if (copy.owner_id !== b.owner_id) return { allowed: false, reason: 'other_owner' };
  return { allowed: true };
}

/** The identity a copy downloaded under `ctx` is recorded with (null when there is no verified binding). */
export function bindingIdentity(ctx: Pick<AccessContext, 'binding'>): CopyIdentity | null {
  const b = ctx.binding;
  return b ? { api_base_url: b.api_base_url, owner_id: b.owner_id, server_instance_id: b.server_instance_id } : null;
}
