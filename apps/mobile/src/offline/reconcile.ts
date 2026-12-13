/**
 * What to do with offline copies after the app has heard from the server (ADR 0003, WP-OFFLINE mobile half).
 *
 * The one rule: a copy (and the bookings saved with it) is removed automatically ONLY when the server positively
 * answers `state: "deleted"` for that exact trip, and that server is the one the copy was downloaded from: same API
 * base URL, same owner, same server instance id. A missing stored identity is unknown and never matches. Every other
 * outcome (not in the list, empty or partial list, 404, 401/403, 5xx, timeout, network error, malformed answer,
 * different or unknown server) keeps the copy and asks the user, unless they already chose to keep it.
 *
 * `planReconcile` is pure apart from calling the injected `statusOf`; `applyReconcile` performs the actions.
 */
import type { TripStatusResult } from '../api/client';
import type { CopySummary, ServerIdentity } from './package';
import type { KeepDecision } from './types';

export type AskReason =
  | 'not_found' // 404 TRIP_NOT_FOUND from the server the copy came from
  | 'unreachable' // network error or timeout
  | 'unauthorized' // 401 / 403
  | 'server_error' // 5xx, unexpected status, malformed or mismatched answer
  | 'different_server' // the copy came from another URL, owner or server database
  | 'unknown_server'; // the copy does not record which server it came from

export type CopyForPlan = Pick<
  CopySummary,
  'tripId' | 'title' | 'startDate' | 'endDate' | 'apiBaseUrl' | 'ownerId' | 'serverInstanceId'
>;

export type Ask = {
  tripId: string;
  serverKey: string;
  reason: AskReason;
  title: string | null;
  startDate: string | null;
  endDate: string | null;
  /** Host of the server the app is connected to now. */
  host: string;
  /** Host the copy was downloaded from, when recorded. */
  copyHost: string | null;
  /** Instance id seen in this check (only a 200 status answer carries one); stored with a "keep" decision. */
  observedInstance: string | null;
};

export type ReconcileAction =
  /**
   * Nothing to delete. `on_server`: listed or answered active. `kept_by_user`: a standing keep decision applies;
   * `adoptInstance` means that decision had no instance id and this answer's id should be remembered with it.
   */
  | { type: 'keep'; tripId: string; why: 'on_server' | 'kept_by_user'; adoptInstance?: { serverKey: string; instanceId: string } }
  /** The trip is on this server again (listed or active): forget "keep" so the user can be asked in future. */
  | { type: 'clear_decision'; tripId: string; serverKey: string }
  | { type: 'remove_confirmed'; tripId: string; title: string | null; deletedAt: string }
  /** `clearDecision`: an earlier keep was made against a different server database, so it no longer applies. */
  | { type: 'ask'; ask: Ask; clearDecision: boolean };

export type StatusOf = (tripId: string) => Promise<TripStatusResult>;

export const serverKeyOf = (s: ServerIdentity) => JSON.stringify([s.apiBaseUrl, s.ownerId]);

export const hostOf = (url: string | null): string | null => (url ? url.replace(/^[a-z][a-z0-9+.-]*:\/\//i, '').split('/')[0] || url : null);

/** All three stored identity parts must be known and equal; the instance must equal the one in the answer. */
function sameServer(copy: CopyForPlan, current: ServerIdentity, answeredInstance: string): boolean {
  return (
    copy.apiBaseUrl !== null &&
    copy.ownerId !== null &&
    copy.serverInstanceId !== null &&
    copy.apiBaseUrl === current.apiBaseUrl &&
    copy.ownerId === current.ownerId &&
    copy.serverInstanceId === answeredInstance
  );
}

function identityReason(copy: CopyForPlan, current: ServerIdentity, answeredInstance: string | null): AskReason | null {
  if (copy.apiBaseUrl === null || copy.ownerId === null) return 'unknown_server';
  if (copy.apiBaseUrl !== current.apiBaseUrl || copy.ownerId !== current.ownerId) return 'different_server';
  if (answeredInstance !== null) {
    if (copy.serverInstanceId === null) return 'unknown_server';
    if (copy.serverInstanceId !== answeredInstance) return 'different_server';
  }
  return null;
}

function reasonFor(copy: CopyForPlan, current: ServerIdentity, status: TripStatusResult): AskReason {
  switch (status.kind) {
    case 'deleted':
      // Reached only when the identity did not match.
      return identityReason(copy, current, status.serverInstanceId) ?? 'unknown_server';
    case 'not_found':
      return identityReason(copy, current, null) === 'different_server' ? 'different_server' : 'not_found';
    case 'unreachable':
      return 'unreachable';
    case 'unauthorized':
      return 'unauthorized';
    default:
      return 'server_error';
  }
}

async function safeStatus(statusOf: StatusOf, tripId: string): Promise<TripStatusResult> {
  try {
    return await statusOf(tripId);
  } catch {
    return { kind: 'error' }; // any throw is "could not find out", never "deleted"
  }
}

export type PlanInput = {
  copies: CopyForPlan[];
  /** Trip ids in a fresh, successful trip list from the current server. Absence proves nothing. */
  listedIds: ReadonlySet<string> | readonly string[];
  current: ServerIdentity;
  statusOf: StatusOf;
  decisions: readonly KeepDecision[];
};

export async function planReconcile({ copies, listedIds, current, statusOf, decisions }: PlanInput): Promise<ReconcileAction[]> {
  const listed = listedIds instanceof Set ? listedIds : new Set(listedIds as readonly string[]);
  const serverKey = serverKeyOf(current);
  const host = hostOf(current.apiBaseUrl) ?? current.apiBaseUrl;
  return Promise.all(
    copies.map(async (copy): Promise<ReconcileAction> => {
      const decision = decisions.find((d) => d.trip_id === copy.tripId && d.server_key === serverKey);
      const seenActive = (): ReconcileAction =>
        decision ? { type: 'clear_decision', tripId: copy.tripId, serverKey } : { type: 'keep', tripId: copy.tripId, why: 'on_server' };
      if (listed.has(copy.tripId)) return seenActive();

      const status = await safeStatus(statusOf, copy.tripId);
      if (status.kind === 'active') return seenActive(); // partial list: keep silently, do not ask
      if (status.kind === 'deleted' && sameServer(copy, current, status.serverInstanceId)) {
        return { type: 'remove_confirmed', tripId: copy.tripId, title: copy.title, deletedAt: status.deletedAt };
      }
      const observed = status.kind === 'deleted' ? status.serverInstanceId : null;
      const ask: Ask = {
        tripId: copy.tripId,
        serverKey,
        reason: reasonFor(copy, current, status),
        title: copy.title,
        startDate: copy.startDate,
        endDate: copy.endDate,
        host,
        copyHost: hostOf(copy.apiBaseUrl),
        observedInstance: observed,
      };
      if (!decision) return { type: 'ask', ask, clearDecision: false };
      // The user chose to keep it on this server. A different failure reason (404 <-> network) is not a change of
      // server state; only a different, known server database is.
      if (decision.server_instance_id !== null && observed !== null && decision.server_instance_id !== observed) {
        return { type: 'ask', ask, clearDecision: true };
      }
      if (decision.server_instance_id === null && observed !== null) {
        return { type: 'keep', tripId: copy.tripId, why: 'kept_by_user', adoptInstance: { serverKey, instanceId: observed } };
      }
      return { type: 'keep', tripId: copy.tripId, why: 'kept_by_user' };
    }),
  );
}

export type ApplyDeps = {
  /**
   * Removes the copy, its saved bookings, its key and its keep decisions (package.removeTrip). Resolves false when
   * there was nothing left to remove (e.g. an overlapping run already removed it).
   */
  removeCopy: (tripId: string) => Promise<boolean>;
  /** Removes the retired legacy snapshot for the trip. */
  clearLegacy: (tripId: string) => Promise<void>;
  clearDecision: (tripId: string, serverKey: string) => Promise<void>;
  saveDecision: (decision: KeepDecision) => Promise<void>;
  now: () => Date;
};

export type ApplyResult = {
  removed: { tripId: string; title: string | null }[];
  asks: Ask[];
  /** Trips the server confirmed or listed in this run (their session "decide later" can be forgotten). */
  resolved: string[];
  /** Copies whose removal could not run (e.g. a download of that trip in progress); kept and retried next time. */
  failed: string[];
};

/**
 * Performs planned actions. `only` restricts which action types are applied (the trip screen applies only
 * `remove_confirmed`); asks are always returned, never stored.
 */
export async function applyReconcile(
  actions: readonly ReconcileAction[],
  deps: ApplyDeps,
  only?: readonly ReconcileAction['type'][],
): Promise<ApplyResult> {
  const out: ApplyResult = { removed: [], asks: [], resolved: [], failed: [] };
  const allowed = (t: ReconcileAction['type']) => !only || only.includes(t);
  for (const a of actions) {
    try {
      if (a.type === 'ask') {
        if (a.clearDecision && allowed('clear_decision')) await deps.clearDecision(a.ask.tripId, a.ask.serverKey);
        out.asks.push(a.ask);
      } else if (a.type === 'clear_decision') {
        out.resolved.push(a.tripId);
        if (allowed('clear_decision')) await deps.clearDecision(a.tripId, a.serverKey);
      } else if (a.type === 'keep') {
        if (a.adoptInstance && allowed('keep')) {
          await deps.saveDecision({
            trip_id: a.tripId,
            server_key: a.adoptInstance.serverKey,
            server_instance_id: a.adoptInstance.instanceId,
            decided_at: deps.now().toISOString(),
          });
        }
        if (a.why === 'on_server') out.resolved.push(a.tripId);
      } else if (a.type === 'remove_confirmed' && allowed('remove_confirmed')) {
        let removed: boolean;
        try {
          removed = await deps.removeCopy(a.tripId);
        } finally {
          await deps.clearLegacy(a.tripId); // independent of the copy removal succeeding
        }
        if (removed) out.removed.push({ tripId: a.tripId, title: a.title });
        out.resolved.push(a.tripId);
      }
    } catch {
      out.failed.push(a.type === 'ask' ? a.ask.tripId : a.tripId);
    }
  }
  return out;
}
